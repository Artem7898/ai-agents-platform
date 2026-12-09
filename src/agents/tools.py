"""Built-in adapters. Registration happens once from AppConfig.ready()."""

from typing import Annotated, Any

from pydantic import Field

from .tool_context import ToolExecutionContext
from .tool_registry import ToolRegistry


@ToolRegistry.register(description="Searches the configured internal knowledge base.")
async def search_knowledge_base(
    query: Annotated[str, Field(min_length=1, max_length=10_000)],
    limit: Annotated[int, Field(ge=1, le=50)] = 5,
    *,
    context: ToolExecutionContext,
) -> list[dict[str, Any]]:
    from .knowledge import search

    spec = next(spec for spec in ToolRegistry.get_specs() if spec.name == "search_knowledge_base")
    return await search(query, limit, context=context, tool_id=spec.id)
