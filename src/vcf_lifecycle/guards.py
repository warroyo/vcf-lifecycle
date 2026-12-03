"""Safety checks run before any write call. Each returns a refusal message or None."""

from __future__ import annotations

import re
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
        return f"Refused: {component_id!r} is not a component id known to Fleet Lifecycle."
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
        # The plan does not list Fleet Lifecycle itself; fall back to the plan's release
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

# Statuses that mean a task or upgrade finished well. /v1/upgrades reports a finished
# upgrade as COMPLETED_WITH_SUCCESS while its task says SUCCESSFUL.
SDDC_SUCCESS = {"SUCCESSFUL", "SUCCESS", "COMPLETED_WITH_SUCCESS"}
SDDC_TERMINAL = {
    *SDDC_SUCCESS,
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
NSX_BUNDLE, VCENTER_BUNDLE, ESX_BUNDLE = "NSX_T_MANAGER", "VCENTER", "HOST"
# The tool that upgrades each kind of bundle.
SDDC_UPGRADE_TOOL = {
    SDDC_MANAGER: "sddc_upgrade",
    NSX_BUNDLE: "sddc_upgrade_nsx",
    VCENTER_BUNDLE: "sddc_upgrade_vcenter",
    ESX_BUNDLE: "sddc_upgrade_esx",
}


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


def sddc_has_custom_patches(release: dict[str, Any]) -> bool:
    """True when the plan's patches hold anything SDDC Manager did not add on its own.

    Planning a plain target release makes SDDC Manager add one SDDC_MANAGER entry at
    targetSddcManagerVersion to `patches`. That entry is not a custom patch.
    """
    sddc_target = release.get("targetSddcManagerVersion")
    return any(
        not (
            p.get("productType") == "SDDC_MANAGER"
            and sddc_target
            and p.get("version") == sddc_target
        )
        for p in release.get("patches") or []
    )


def sddc_no_custom_bom(release: dict[str, Any]) -> str | None:
    if release.get("isCustomizedBom") or sddc_has_custom_patches(release):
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


def avi_image_tag(catalog: dict[str, Any], version: str | None) -> str | None:
    """The controller's own version string (32.1.5-9065) for an Avi BOM version.

    The BOM uses another build number (32.1.5.25903502); the catalog's OVA file name,
    controller-32.1.5-9065.ova, is what links the two.
    """
    for entry in (catalog.get("patches") or {}).get("NSX_ALB", []) or []:
        if not version or entry.get("productVersion") != version:
            continue
        for bundle in (entry.get("artifacts") or {}).get("bundles", []) or []:
            for binary in bundle.get("binaries", []) or []:
                m = re.fullmatch(r"controller-(.+)\.ova", str(binary.get("fileName")))
                if m:
                    return m.group(1)
    return None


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
    component: str = SDDC_MANAGER,
    cluster_id: str | None = None,
) -> tuple[dict[str, Any] | None, str | None]:
    """The bundle must be next for the domain, of this component and downloaded.
    Returns (bundle, None) or (None, refusal)."""
    ups = [u for u in upgradables if u.get("bundleId") == bundle_id]
    per_cluster = [u for u in ups if (u.get("resource") or {}).get("type") == "CLUSTER"]
    if cluster_id and per_cluster:
        ups = [u for u in per_cluster if u["resource"].get("resourceId") == cluster_id]
        if not ups:
            return None, f"Refused: SDDC Manager does not offer this bundle to cluster {cluster_id}."
    up = ups[0] if ups else None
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
    ctype = sddc_bundle_type(bundle)
    if ctype != component:
        tool = SDDC_UPGRADE_TOOL.get(ctype)
        return None, (
            f"Refused: bundle {bundle_id} is for {ctype}, not {component}. "
            + (f"Use {tool}." if tool else "No tool here upgrades it.")
        )
    if sddc_status(bundle.get("downloadStatus")) != "SUCCESSFUL":
        return None, (
            f"Refused: bundle {bundle_id} is not downloaded (downloadStatus "
            f"{bundle.get('downloadStatus')}). Run sddc_download and sddc_wait first."
        )
    return bundle, None


def sddc_sequence_turn(sequences: Any, step: str) -> str | None:
    """Refuse a step whose earlier steps in SDDC Manager's sequential order are not done."""
    rows = sequences if isinstance(sequences, list) else (sequences or {}).get("elements") or []
    seq = next((s for s in rows if s.get("sequenceType") == "SEQUENTIAL"), None)
    steps = {str(c.get("type")): c for c in (seq or {}).get("components") or []}
    if step not in steps:
        return f"Refused: {step} is not in SDDC Manager's sequential upgrade order for this domain."
    mine = steps[step].get("applicabilityOrder")
    if not isinstance(mine, int):
        return f"Refused: SDDC Manager gives no order for {step}."
    if sddc_status(steps[step].get("applicabilityStatus")) == "SUCCESS":
        return f"Refused: SDDC Manager reports {step} is already done."
    for name, c in steps.items():
        order, status = c.get("applicabilityOrder"), sddc_status(c.get("applicabilityStatus"))
        if name != step and (not isinstance(order, int) or order < mine) and status != "SUCCESS":
            return f"Refused: {name} comes before {step} and is {status or 'unknown'}, not SUCCESS."
    return None


def sddc_in_domain(items: list[dict[str, Any]], domain_id: str) -> list[dict[str, Any]]:
    """vCenters carry `domain`, NSX clusters carry `domains`."""
    return [
        x
        for x in items
        if domain_id in {d.get("id") for d in [x.get("domain") or {}, *(x.get("domains") or [])]}
    ]


def sddc_cluster(
    clusters: list[dict[str, Any]], cluster_id: str, domain_id: str
) -> tuple[dict[str, Any] | None, str | None]:
    cluster = next(
        (x for x in sddc_in_domain(clusters, domain_id) if x.get("id") == cluster_id), None
    )
    if cluster is None:
        return None, f"Refused: {cluster_id!r} is not a cluster id of domain {domain_id}."
    return cluster, None


def sddc_image(
    images: list[dict[str, Any]], image_id: str, version: str
) -> tuple[dict[str, Any] | None, str | None]:
    image = next((p for p in images if p.get("personalityId") == image_id), None)
    if image is None:
        return None, f"Refused: {image_id!r} is not a cluster image id in SDDC Manager."
    base = ((image.get("softwareInfo") or {}).get("baseImage") or {}).get("version")
    if base != version:
        return None, (
            f"Refused: image {image.get('personalityName')} has ESX {base}, not {version}. "
            "Import a cluster image with that ESX version first."
        )
    return image, None


# ---- Avi Load Balancer -----------------------------------------------------------------

AVI_DONE = "UPGRADE_FSM_COMPLETED"
# Ended or needs a person. PAUSED and SUSPENDED do not move on by themselves.
AVI_BAD = {
    "UPGRADE_FSM_ERROR",
    "UPGRADE_FSM_SUSPENDED",
    "UPGRADE_FSM_PAUSED",
    "UPGRADE_FSM_ENQUEUE_FAILED",
    "UPGRADE_FSM_ABORTED",
}
AVI_PRECHECK_VERDICT = {
    "UPGRADE_PRE_CHECK_SUCCESS": "SUCCEEDED",
    "UPGRADE_PRE_CHECK_WARNING": "WARNING",
    "UPGRADE_PRE_CHECK_ERROR": "FAILED",
}
AVI_CONTROLLER = "NODE_CONTROLLER_CLUSTER"
AVI_SE_GROUP = "NODE_SE_GROUP"


def avi_tag(version: str | None) -> str:
    """32.1.5-9065-20261120.010203 -> 32.1.5-9065."""
    return "-".join((version or "").split("-")[:2])


def avi_controller(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    return next((r for r in rows if r.get("node_type") == AVI_CONTROLLER), None)


def _avi_state(row: dict[str, Any]) -> str:
    return str((row.get("state") or {}).get("state") or "")


def _avi_untouched(row: dict[str, Any]) -> bool:
    """True for UPGRADE_FSM_INIT on a node that has never had an upgrade operation.

    A fresh controller rests in this state. INIT with an operation recorded is one starting.
    """
    return _avi_state(row) == "UPGRADE_FSM_INIT" and not (
        row.get("upgrade_ops") or row.get("start_time") or row.get("progress")
    )


def _avi_precheck_node(ctrl: dict[str, Any] | None) -> dict[str, Any]:
    """The state object of the last precheck: in upgrade_readiness, or the row's own state."""
    ready = ((ctrl or {}).get("upgrade_readiness") or {}).get("state")
    if ready:
        return ready
    own = (ctrl or {}).get("state") or {}
    return own if str(own.get("state")).startswith("UPGRADE_PRE_CHECK_") else {}


def avi_precheck_state(ctrl: dict[str, Any] | None) -> str | None:
    return _avi_precheck_node(ctrl).get("state")


def avi_label(row: dict[str, Any]) -> str:
    """Name and uuid. Groups in different tenants and clouds often share a name."""
    return f"{row.get('name')} ({row.get('uuid')})"


def avi_scope(
    rows: list[dict[str, Any]], scope: str, se_group_uuids: list[str] | None
) -> list[dict[str, Any]]:
    """The rows that start and end an operation: the controller, or the chosen groups."""
    if scope == "service_engines":
        return [r for u in se_group_uuids or [] for r in rows if r.get("uuid") == u]
    ctrl = avi_controller(rows)
    return [ctrl] if ctrl else []


def avi_changed(
    rows: list[dict[str, Any]], scope: str, se_group_uuids: list[str] | None, operation: str
) -> str:
    """When the operation's state last changed, as an opaque string, one part per row in scope
    ("" when never)."""
    out = []
    for r in avi_scope(rows, scope, se_group_uuids):
        node = _avi_precheck_node(r) if operation == "precheck" else r.get("state") or {}
        t = node.get("last_changed_time") or {}
        out.append(f"{t.get('secs', 0)}.{t.get('usecs', 0)}" if t else "")
    return "|".join(out)


def avi_unhealthy(runtime: dict[str, Any]) -> str | None:
    nodes = runtime.get("node_states") or []
    state = str((runtime.get("cluster_state") or {}).get("state") or "unknown")
    healthy = {"CLUSTER_UP_HA_ACTIVE"} if len(nodes) > 1 else {"CLUSTER_UP_NO_HA"}
    down = [str(n.get("name")) for n in nodes if n.get("state") != "CLUSTER_ACTIVE"]
    if not nodes or down or state not in healthy:
        return f"the Avi cluster is {state}; nodes not active: {', '.join(down) or 'none'}."
    return None


def avi_nothing_running(rows: list[dict[str, Any]]) -> str | None:
    idle = {"", AVI_DONE} | AVI_BAD | set(AVI_PRECHECK_VERDICT)
    for r in rows:
        ready = str(((r.get("upgrade_readiness") or {}).get("state") or {}).get("state") or "")
        for state in ("" if _avi_untouched(r) else _avi_state(r), ready):
            if state not in idle:
                return f"Refused: {avi_label(r)} is {state}. Wait for it to finish (avi_wait)."
    return None


def avi_image(
    images: list[dict[str, Any]], image_uuid: str, tag: str | None, target_version: str
) -> tuple[dict[str, Any] | None, str | None]:
    if not tag:
        return None, f"Refused: SDDC Manager lists no Avi image for VCF {target_version}."
    image = next((i for i in images if i.get("uuid") == image_uuid), None)
    if image is None:
        return None, f"Refused: {image_uuid!r} is not an image uuid on the Avi controller."
    if image.get("type") != "IMAGE_TYPE_SYSTEM":
        return None, f"Refused: image {image.get('name')} is {image.get('type')}, not a system image."
    if avi_tag(image.get("name")) != tag:
        return None, (
            f"Refused: image {image.get('name')} is not {tag}, the Avi version of VCF "
            f"{target_version}."
        )
    upload = (image.get("img_state") or {}).get("state")
    if upload and upload != "IMAGE_FSM_COMPLETED":
        return None, f"Refused: image {image.get('name')} upload is {upload}."
    return image, None


def avi_targets(
    rows: list[dict[str, Any]], scope: str, se_group_uuids: list[str] | None, tag: str | None
) -> tuple[list[str], str | None]:
    """The Service Engine group uuids of a service_engines operation, or a refusal.

    Never returns an empty list without a refusal: Avi reads a request with no groups and no
    "system" as a controller upgrade.
    """
    if scope != "service_engines":
        if se_group_uuids is not None:
            return [], "Refused: se_group_uuids is only for scope service_engines."
        return [], None
    ctrl = avi_controller(rows) or {}
    if avi_tag(ctrl.get("version")) != tag:
        return [], (
            f"Refused: the Avi controller is at {ctrl.get('version')}, not {tag}. Upgrade the "
            "controller before its Service Engine groups."
        )
    groups = {str(r.get("uuid")): r for r in rows if r.get("node_type") == AVI_SE_GROUP}
    behind = [u for u, r in groups.items() if avi_tag(r.get("version")) != tag]
    if se_group_uuids is None:
        if not behind:
            return [], f"Refused: every Service Engine group is already at {tag}."
        return behind, None
    chosen = list(dict.fromkeys(se_group_uuids))
    if not chosen:
        return [], "Refused: se_group_uuids is empty. Leave it out to select every group."
    if unknown := [u for u in chosen if u not in groups]:
        return [], f"Refused: not a Service Engine group: {', '.join(unknown)}."
    if done := [u for u in chosen if u not in behind]:
        return [], f"Refused: already at {tag}: {', '.join(done)}."
    return chosen, None


def avi_checked_rows(
    rows: list[dict[str, Any]], scope: str, se_group_uuids: list[str] | None
) -> list[dict[str, Any]]:
    """Rows whose precheck results decide the operation. Each row has its own checks."""
    if scope != "system":
        return avi_scope(rows, scope, se_group_uuids)
    return [
        r
        for r in rows
        if r.get("node_type") in {AVI_CONTROLLER, AVI_SE_GROUP} or r.get("upgrade_readiness")
    ]


def _readiness(row: dict[str, Any]) -> dict[str, Any]:
    return row.get("upgrade_readiness") or {}


def avi_precheck_stale(rows: list[dict[str, Any]], scope: str, checked: list[dict[str, Any]]) -> list[str]:
    """Rows whose result is from before this operation's precheck could have run.

    system: groups checked before the controller's precheck started. service_engines: groups
    last checked before the controller upgrade ended.
    """
    ctrl = avi_controller(rows) or {}
    if scope == "controller":
        return []
    if scope == "system":
        limit, field = str(_readiness(ctrl).get("start_time") or ""), "end_time"
    else:
        limit, field = str(ctrl.get("end_time") or ""), "start_time"
    return [
        avi_label(r)
        for r in checked
        if r.get("node_type") == AVI_SE_GROUP
        and str(_readiness(r).get(field) or limit) < limit
    ]


def avi_not_passed(rows: list[dict[str, Any]]) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """(row, check) for every check of these rows that did not succeed."""
    return [
        (r, c)
        for r in rows
        for c in _readiness(r).get("checks") or []
        if c.get("state") not in {"UPGRADE_PRE_CHECK_SUCCESS", "UPGRADE_FSM_COMPLETED"}
    ]


def avi_precheck_passed(
    rows: list[dict[str, Any]],
    scope: str,
    se_group_uuids: list[str] | None,
    image_uuid: str,
    accept_warnings: list[str],
) -> str | None:
    """Refuse unless the last precheck of every row in scope was for this image and succeeded,
    or ended in warnings whose codes are all in accept_warnings. Errors cannot be accepted."""
    checked = avi_checked_rows(rows, scope, se_group_uuids)
    for r in checked:
        if image_uuid not in str(_readiness(r).get("image_ref") or ""):
            return (
                f"Refused: the last Avi precheck of {avi_label(r)} was not for this image. "
                f"Run avi_precheck with scope {scope} first."
            )
    if stale := avi_precheck_stale(rows, scope, checked):
        return (
            f"Refused: the precheck result of {', '.join(stale)} is old. "
            f"Run avi_precheck with scope {scope} first."
        )
    failing = avi_not_passed(checked)
    for r, c in failing:
        if c.get("state") != "UPGRADE_PRE_CHECK_WARNING":
            return f"Refused: {avi_label(r)} check {c.get('check_code')} is {c.get('state')}."
    for r in checked:
        state = (_readiness(r).get("state") or {}).get("state")
        warned = any(row is r for row, _ in failing)
        if state != "UPGRADE_PRE_CHECK_SUCCESS" and not (
            state == "UPGRADE_PRE_CHECK_WARNING" and warned
        ):
            return f"Refused: the last Avi precheck of {avi_label(r)} is {state}, not successful."
    missing = sorted({str(c.get("check_code")) for _, c in failing} - set(accept_warnings))
    if missing:
        return (
            f"Refused: the precheck ended in warnings: {', '.join(missing)}. Show them to the user. "
            "Only if the user accepts each one, pass those codes in accept_warnings."
        )
    return None


def _precheck_verdict(
    rows: list[dict[str, Any]], scope: str, se_group_uuids: list[str] | None, since: str
) -> str | None:
    now = avi_changed(rows, scope, se_group_uuids, "precheck").split("|")
    if any(a == b for a, b in zip(now, since.split("|"), strict=False)):
        return None
    checked = avi_checked_rows(rows, scope, se_group_uuids)
    verdicts = [AVI_PRECHECK_VERDICT.get(str(_avi_precheck_node(r).get("state"))) for r in checked]
    # A row without a result is still being checked.
    if not verdicts or None in verdicts or avi_precheck_stale(rows, scope, checked):
        return None
    return next((v for v in ("FAILED", "WARNING") if v in verdicts), "SUCCEEDED")


def _se_failed(row: dict[str, Any], tag: str) -> bool:
    return _avi_state(row) in AVI_BAD and avi_tag(row.get("version")) != tag


def _se_done(row: dict[str, Any], tag: str) -> bool:
    return avi_tag(row.get("version")) == tag and (
        _avi_state(row) == AVI_DONE or _avi_untouched(row)
    )


def avi_verdict(
    rows: list[dict[str, Any]],
    operation: str,
    tag: str,
    since: str,
    scope: str = "system",
    se_group_uuids: list[str] | None = None,
) -> str | None:
    """SUCCEEDED, WARNING or FAILED once the operation started after `since` has ended."""
    primary = avi_scope(rows, scope, se_group_uuids)
    if not primary or len(primary) < len(se_group_uuids or []):
        return None
    if operation == "precheck":
        return _precheck_verdict(rows, scope, se_group_uuids, since)
    if scope == "service_engines":
        before = since.split("|")
        now = avi_changed(rows, scope, se_group_uuids, operation).split("|")
        for row, a, b in zip(primary, now, before, strict=False):
            ended_wrong = _avi_state(row) == AVI_DONE and avi_tag(row.get("version")) != tag
            if a != b and (_se_failed(row, tag) or ended_wrong):
                return "FAILED"
        return "SUCCEEDED" if all(_se_done(r, tag) for r in primary) else None
    ctrl = primary[0]
    if avi_changed(rows, scope, se_group_uuids, operation) == since:
        return None
    if _avi_state(ctrl) in AVI_BAD:
        return "FAILED"
    if _avi_state(ctrl) != AVI_DONE:
        return None
    if avi_tag(ctrl.get("version")) != tag:
        return "FAILED"  # finished, but on another version: rolled back
    if scope == "controller":
        return "SUCCEEDED"
    groups = [r for r in rows if r.get("node_type") == AVI_SE_GROUP]
    if any(_se_failed(g, tag) for g in groups):
        return "FAILED"
    return "SUCCEEDED" if all(_se_done(g, tag) for g in groups) else None
