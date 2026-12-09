"""Live source revocation is checked immediately before a local tool call."""

from .models import HelpdeskEvent, HelpdeskSource


def authorize_local_tool(context, tool_name: str) -> None:
    receipt = HelpdeskEvent.objects.select_related("source").filter(run_id=context.run_id).first()
    if receipt is None:
        return
    source = receipt.source
    if (
        not source.enabled
        or source.owner_id != context.owner_id
        or source.workflow_id != context.workflow_id
    ):
        raise ValueError("The source's execution access has been revoked")
    if tool_name == "search_knowledge_base":
        return
    if (
        tool_name not in {"save_ticket_classification", "save_ticket_classification_v2"}
        or receipt.mode != HelpdeskSource.Mode.CONFIRMED
        or source.mode != HelpdeskSource.Mode.CONFIRMED
        or not source.writes_enabled
    ):
        raise ValueError("The source does not authorize a confirmed local write")
