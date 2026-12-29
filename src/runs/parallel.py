"""One bounded set of ready nodes within a single run lease."""

import asyncio
import inspect
from collections.abc import Awaitable, Callable
from typing import Any

from src.runs.exceptions import RetryableExecutionError
from src.workflows.schemas import WorkflowNodeSpec


class NodeBatch:
    """Give each branch exclusive checkpoint access except during external I/O.

    The lease, budgets, context and event log belong to the run. Only provider
    and tool calls may overlap. In particular, refreshing usage and committing
    the corresponding node event must not expose a halfway-updated checkpoint.
    """

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._writer: asyncio.Task[Any] | None = None
        self._failing: asyncio.Task[Any] | None = None
        self.held_tokens = 0

    async def _acquire(self) -> None:
        await self._lock.acquire()
        task = asyncio.current_task()
        # A tool can catch CancelledError during cleanup and return normally.
        # Never let that response authorize a new call after a peer failed.
        if (self._failing is not None and self._failing is not task) or (
            task is not None and task.cancelling()
        ):
            self._lock.release()
            raise asyncio.CancelledError
        self._writer = task

    def _release(self) -> None:
        self._writer = None
        self._lock.release()

    async def dispatch[T](
        self,
        request: Awaitable[T],
        tokens: int,
        *,
        recoverable: Callable[[Exception], bool] | None = None,
    ) -> T:
        # A peer can fail during the writer's checkpoint or authorization.
        # Finish that write, but never start its subsequent external call.
        if self._failing is not None:
            if inspect.iscoroutine(request):
                request.close()
            raise asyncio.CancelledError
        self.held_tokens += tokens
        self._release()
        try:
            return await request
        except Exception as error:
            # Publish the failure before joining the FIFO writer queue. The
            # failing branch still waits for any active writer to finish.
            if self._failing is None and not (
                recoverable(error) if recoverable else isinstance(error, RetryableExecutionError)
            ):
                self._failing = asyncio.current_task()
            raise
        finally:
            await self._acquire()
            self.held_tokens -= tokens

    async def run(
        self,
        nodes: list[WorkflowNodeSpec],
        execute: Callable[[WorkflowNodeSpec], Awaitable[None]],
    ) -> None:
        async def branch(node: WorkflowNodeSpec) -> None:
            await self._acquire()
            try:
                await execute(node)
            except RetryableExecutionError:
                # A sibling can finish and become durable before redelivery.
                raise
            except BaseException:
                # Fence further dispatches before releasing the writer. A task
                # cancelled while reacquiring must not unlock another writer.
                if self._failing is not None and self._failing is not asyncio.current_task():
                    # A queued peer must not cancel the original failure or
                    # replace it with a later budget or cancellation error.
                    raise asyncio.CancelledError from None
                self._failing = asyncio.current_task()
                for task in tasks:
                    # A second cancellation can interrupt provider settlement.
                    if (
                        task is not asyncio.current_task()
                        and not task.done()
                        and not task.cancelling()
                    ):
                        task.cancel()
                raise
            finally:
                if self._writer is asyncio.current_task():
                    self._release()

        tasks: list[asyncio.Task[None]] = []
        for node in nodes:
            tasks.append(asyncio.create_task(branch(node)))
        # With return_exceptions, gather waits for all cleanup, including on
        # cancellation of the parent by the worker heartbeat or run deadline.
        outcomes = await asyncio.gather(*tasks, return_exceptions=True)

        # Keep the exact exception types that the worker understands. A
        # terminal error always wins over a sibling's transient failure.
        for outcome in outcomes:
            if isinstance(outcome, BaseException) and not isinstance(
                outcome, (asyncio.CancelledError, RetryableExecutionError)
            ):
                raise outcome
        for outcome in outcomes:
            if isinstance(outcome, asyncio.CancelledError):
                raise outcome
        # An LLM retry also needs the final token budget check. Don't hide it
        # behind a concurrent knowledge lookup retry.
        for category in ("llm", "knowledge"):
            for outcome in outcomes:
                if isinstance(outcome, RetryableExecutionError) and outcome.category == category:
                    raise outcome
