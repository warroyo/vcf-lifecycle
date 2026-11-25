"""Safety checks run before any write call. Each returns a refusal message or None."""

from __future__ import annotations

from typing import Any

TERMINAL_STATUSES = {"SUCCEEDED", "FAILED", "CANCELLED", "CANCELED", "ABORTED", "TIMED_OUT"}
FLEET_LCM = "VCF_FLEET_LCM"


def is_terminal(status: str | None) -> bool:
    return (status or "").upper() in TERMINAL_STATUSES


def no_active_task(tasks: list[dict[str, Any]]) -> str | None:
    active = [t for t in tasks if not is_terminal(t.get("status"))]
    if active:
        t = active[0]
        return (
            f"Refused: Fleet task {t.get('id')} ({t.get('name')}) is {t.get('status')}. "
            "Wait for it to finish (fleet_wait) before starting another step."
        )
    return None


def find_component(components: list[dict[str, Any]], component_id: str) -> dict[str, Any] | None:
    for c in components:
        if c.get("id") == component_id:
            return c
    return None


def single_real_component(components: list[dict[str, Any]], component_id: str) -> str | None:
    if not component_id or component_id.strip().upper() == "ALL" or "," in component_id:
        return "Refused: component_id must be one component id from fleet_components, not ALL."
    if find_component(components, component_id) is None:
        return f"Refused: {component_id!r} is not a component id known to Fleet LCM."
    return None


def plan_target_version(plan: dict[str, Any], component_type: str) -> str | None:
    desired = plan.get("spec", {}).get("desiredSoftware", {}).get("components", [])
    for c in desired:
        if c.get("type") == component_type:
            return c.get("version")
    return None


def fleet_lcm_first(
    components: list[dict[str, Any]], plan: dict[str, Any], component: dict[str, Any]
) -> str | None:
    if component.get("componentType") == FLEET_LCM:
        return None
    lcm = next((c for c in components if c.get("componentType") == FLEET_LCM), None)
    if lcm is None:
        return "Refused: no VCF_FLEET_LCM component found; cannot confirm it is at the target."
    current = lcm.get("version") or ""
    target = plan_target_version(plan, FLEET_LCM)
    if target is not None:
        if current == target:
            return None
        wanted = target
    else:
        # The plan does not list Fleet LCM itself; fall back to the plan's release
        # version (for example 9.1.2.0), which component builds extend (9.1.2.0.<build>).
        release = plan.get("spec", {}).get("desiredSoftware", {}).get("version")
        if not release:
            return "Refused: the plan has no target version to compare VCF_FLEET_LCM against."
        if current == release or current.startswith(release + "."):
            return None
        wanted = release
    return (
        f"Refused: VCF_FLEET_LCM is at {current}, plan target is {wanted}. "
        "Upgrade VCF_FLEET_LCM first."
    )
