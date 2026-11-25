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


# ---- SDDC Manager ----------------------------------------------------------------------

SDDC_TERMINAL = {
    "SUCCESSFUL",
    "SUCCESS",
    "FAILED",
    "CANCELLED",
    "CANCELED",
    "COMPLETED_WITH_WARNING",
    "COMPLETED_WITH_FAILURE",
    "SKIPPED",
    "TIMED_OUT",
}
SDDC_DOWNLOAD_BUSY = {"IN_PROGRESS", "SCHEDULED"}
SDDC_MANAGER = "SDDC_MANAGER"
UNSUPPORTED_COMPONENT = "NSX, vCenter and ESX upgrades are not supported yet"


def sddc_status(status: str | None) -> str:
    """Normalise SDDC Manager statuses: it mixes 'Successful' and 'SUCCESSFUL'."""
    return (status or "").strip().upper().replace(" ", "_")


def sddc_is_terminal(status: str | None) -> bool:
    return sddc_status(status) in SDDC_TERMINAL


def sddc_nothing_running(tasks: list[dict[str, Any]], upgrades: list[dict[str, Any]]) -> str | None:
    for u in upgrades:
        if not sddc_is_terminal(u.get("status")):
            return (
                f"Refused: SDDC Manager upgrade {u.get('id')} is {u.get('status')}. "
                "Wait for it to finish (sddc_wait) before starting another step."
            )
    for t in tasks:
        if not sddc_is_terminal(t.get("status")):
            return (
                f"Refused: SDDC Manager task {t.get('id')} ({t.get('name')}) is "
                f"{t.get('status')}. Wait for it to finish (sddc_wait) before starting "
                "another step."
            )
    return None


def sddc_find_domain(domains: list[dict[str, Any]], domain_id: str) -> dict[str, Any] | None:
    return next((d for d in domains if d.get("id") == domain_id), None)


def sddc_planned_target(release: dict[str, Any]) -> str | None:
    """The planned target release, or a refusal-free None when nothing is planned."""
    return release.get("targetVersion") or None


def sddc_no_custom_bom(release: dict[str, Any]) -> str | None:
    if release.get("isCustomizedBom") or release.get("patches"):
        return (
            "Refused: this domain's plan has a customized BOM or custom patches. "
            "Those are not supported here; change it in the SDDC Manager UI."
        )
    return None


def sddc_target_offered(future: list[dict[str, Any]], target_version: str) -> str | None:
    match = next((r for r in future if r.get("version") == target_version), None)
    offered = ", ".join(str(r.get("version")) for r in future) or "none"
    if match is None:
        return (
            f"Refused: {target_version!r} is not offered for this domain. "
            f"Offered releases: {offered}."
        )
    if match.get("isApplicable") is False:
        return f"Refused: SDDC Manager reports {target_version} is not applicable to this domain."
    return None


def sddc_bundle_type(bundle: dict[str, Any]) -> str:
    comps = bundle.get("components") or []
    return str((comps[0].get("type") if comps else None) or bundle.get("type") or "unknown")


def sddc_bundle_to_version(bundle: dict[str, Any]) -> str:
    comps = bundle.get("components") or []
    return str((comps[0].get("toVersion") if comps else None) or bundle.get("version") or "unknown")


def sddc_download_allowed(bundle: dict[str, Any]) -> str | None:
    status = sddc_status(bundle.get("downloadStatus"))
    if status == "SUCCESSFUL":
        return f"Refused: bundle {bundle.get('id')} is already downloaded."
    if status in SDDC_DOWNLOAD_BUSY:
        return f"Refused: bundle {bundle.get('id')} download is already {status}."
    return None


def sddc_upgrade_bundle(
    upgradables: list[dict[str, Any]],
    bundles: list[dict[str, Any]],
    bundle_id: str,
    domain_id: str,
    target: str,
) -> tuple[dict[str, Any] | None, str | None]:
    """Checks 3-5 of sddc_upgrade. Returns (bundle, None) or (None, refusal)."""
    up = next((u for u in upgradables if u.get("bundleId") == bundle_id), None)
    if up is None:
        listed = ", ".join(str(u.get("bundleId")) for u in upgradables) or "none"
        return None, (
            f"Refused: bundle {bundle_id} is not an upgradable for domain {domain_id} at "
            f"{target}. SDDC Manager offers the next applicable bundle(s): {listed}."
        )
    if sddc_status(up.get("status")) != "AVAILABLE":
        return None, (
            f"Refused: bundle {bundle_id} is {up.get('status')} for this domain, not AVAILABLE."
        )
    bundle = next((b for b in bundles if b.get("id") == bundle_id), None)
    if bundle is None:
        return None, f"Refused: bundle {bundle_id} was not found in /v1/bundles."
    if sddc_bundle_type(bundle) != SDDC_MANAGER:
        return None, (
            f"Refused: bundle {bundle_id} is for {sddc_bundle_type(bundle)}. "
            f"{UNSUPPORTED_COMPONENT}."
        )
    if sddc_status(bundle.get("downloadStatus")) != "SUCCESSFUL":
        return None, (
            f"Refused: bundle {bundle_id} is not downloaded (downloadStatus "
            f"{bundle.get('downloadStatus')}). Run sddc_download and sddc_wait first."
        )
    return bundle, None
