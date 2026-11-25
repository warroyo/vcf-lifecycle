"""The user-approval prompt shared by every write tool."""

from __future__ import annotations

from fastmcp import Context
from mcp.types import ElicitRequest, ElicitRequestFormParams, InputRequiredResult


async def approval(ctx: Context, message: str) -> str | InputRequiredResult:
    """Ask the user for approval. Returns "accept", "decline", "cancel" or a modern-era
    InputRequiredResult that the framework turns into a client round trip."""
    if ctx._is_modern_protocol():
        responses = ctx.input_responses
        if responses is None:
            req = ElicitRequest(
                method="elicitation/create",
                params=ElicitRequestFormParams(
                    message=message,
                    # No fields: the client shows only Accept / Decline.
                    requested_schema={"type": "object", "properties": {}},
                ),
            )
            return InputRequiredResult(
                result_type="input_required", input_requests={"approve": req}
            )
        return responses["approve"].action
    result = await ctx.elicit(
        message,
        response_type=bool,
        response_title="Approve",
        response_description="Tick to approve.",
    )
    if result.action != "accept":
        return result.action
    return "accept" if result.data is True else "decline"
