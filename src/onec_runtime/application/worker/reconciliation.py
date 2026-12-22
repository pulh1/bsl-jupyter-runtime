"""Correlate a stage result with the exact operation still awaiting it."""
from .ports import Evidence, PreparedRoot, TargetPlan


def matches_action(
    result: Evidence, plan: TargetPlan, action: str, index: int | None,
    prepared: PreparedRoot | None,
) -> bool:
    if not result.matches(plan, action, index):
        return False
    if result.outcome == "rejected":
        return True
    if result.outcome != "confirmed":
        return False
    if action == "prepare_root":
        return isinstance(result.facts, PreparedRoot) and result.facts.plan == plan
    if action in ("swap_root", "discard_root"):
        return result.facts == prepared
    return True
