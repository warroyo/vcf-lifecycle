"""SDDC Manager tools: reads, approval-gated plan, download, precheck and SDDC Manager upgrade,
and a wait task. The NSX, vCenter and ESX upgrades are in sddc_components."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import Any, Literal

import httpx
from fastmcp import Context, FastMCP
from fastmcp.dependencies import Progress
from fastmcp.utilities.tasks import TaskConfig
from mcp.types import InputRequiredResult

from . import guards
from .approval import approval
from .client import SddcClient, SddcError


def _brief_task(t: dict[str, Any]) -> dict[str, Any]:
    return {
        k: t.get(k)
        for k in ("id", "name", "type", "status", "creationTimestamp", "completionTimestamp")
    }


def _flat_subtasks(task: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for s in task.get("subTasks", []) or []:
        out.append(s)
        out.extend(_flat_subtasks(s))
    return out


def _recent(task: dict[str, Any], limit: int = 5) -> dict[str, Any]:
    subs = _flat_subtasks(task)
    errors: list[str] = []
    for owner in [task, *subs]:
        for e in owner.get("errors", []) or []:
            msg = str(e.get("message") or e.get("errorCode") or "")[:300]
            if msg:
                errors.append(msg)
    return {
        "recent_subtasks": [
            {"name": str(s.get("name"))[:150], "status": s.get("status")} for s in subs[-limit:]
        ],
        "recent_errors": errors[-limit:],
    }


def _current_step(task: dict[str, Any]) -> str:
    subs = _flat_subtasks(task)
    for s in subs:
        if not guards.sddc_is_terminal(s.get("status")) and guards.sddc_status(
            s.get("status")
        ) not in {"PENDING", "NOT_APPLICABLE"}:
            return str(s.get("description") or s.get("name"))
    if subs:
        return str(subs[-1].get("description") or subs[-1].get("name"))
    return "no sub-tasks yet"


def _findings(node: Any, out: list[dict[str, Any]]) -> None:
    """Collect precheck findings. A ValidationNotification has severity + message; an Error
    (validationResult, nestedErrors) carries them in `notifications`, or is itself an ERROR."""
    if isinstance(node, list):
        for n in node:
            _findings(n, out)
    elif isinstance(node, dict):
        if node.get("severity") and node.get("message"):
            rems = node.get("remediations") or []
            out.append(
                {
                    "severity": str(node["severity"]).upper(),
                    "message": str(node["message"])[:300],
                    "remediation": "; ".join(str(r.get("message")) for r in rems)[:300],
                }
            )
            return
        for key in ("notifications", "nestedErrors", "causes"):
            _findings(node.get(key), out)
        bare = not node.get("notifications") and not node.get("nestedErrors")
        if node.get("message") and bare and ("errorCode" in node or "errorType" in node):
            out.append(
                {
                    "severity": "ERROR",
                    "message": str(node["message"])[:300],
                    "remediation": str(node.get("remediationMessage") or "")[:300],
                }
            )
        for key in ("presentedArtifactsMap", "childEntities", "properties"):
            _findings(node.get(key), out)


# Bundle type that carries each precheck component's target build.
_PRECHECK_BUNDLE = {
    guards.SDDC_MANAGER: guards.SDDC_MANAGER,
    "NSX": guards.NSX_BUNDLE,
    "VCENTER": guards.VCENTER_BUNDLE,
    "ESX": guards.ESX_BUNDLE,
}


def _precheck_result(run_id: str, data: dict[str, Any], severity: str | None) -> dict[str, Any]:
    """Findings of a check-set run. The run's status says nothing about the findings:
    COMPLETED_WITH_SUCCESS has been seen with an ERROR in validationResult."""
    found: list[dict[str, Any]] = []
    _findings(data.get("validationResult"), found)
    _findings(data.get("inputValidationErrors"), found)
    _findings(data.get("presentedArtifactsMap"), found)
    counts: dict[str, int] = {}
    for f in found:
        counts[f["severity"]] = counts.get(f["severity"], 0) + 1
    summary = (data.get("presentedArtifactsMap") or {}).get("validation-domain-summary") or []
    reported = sum(
        int(d.get("errorValidationsCount") or 0) + int(d.get("internalErrorValidationsCount") or 0)
        for d in summary
        if isinstance(d, dict)
    )
    failed = guards.sddc_status(data.get("status")) == "COMPLETED_WITH_FAILURE"
    if (failed or reported) and counts.get("ERROR", 0) < max(reported, 1 if failed else 0):
        # Never report a failed run as clean because its findings sit somewhere unparsed.
        found.insert(
            0,
            {
                "severity": "ERROR",
                "message": f"SDDC Manager reports {reported or 'a'} failed validation(s) that "
                "were not all parsed. Open this precheck run in the VCF Operations UI.",
                "remediation": "",
            },
        )
        counts["ERROR"] = counts.get("ERROR", 0) + 1
    wanted = {severity.upper()} if severity else {"ERROR", "WARNING"}
    return {
        "run_id": run_id,
        "status": data.get("status"),
        "completed": data.get("completionTimestamp"),
        "counts": counts,
        "errors": counts.get("ERROR", 0),
        "warnings": counts.get("WARNING", 0),
        "items": [f for f in found if f["severity"] in wanted][:20],
    }


async def _lookup(c: SddcClient, domain_id: str) -> tuple[dict[str, Any] | None, str | None]:
    domain = guards.sddc_find_domain(await c.domains(), domain_id)
    if domain is None:
        return None, f"Refused: {domain_id!r} is not a domain id known to SDDC Manager."
    return domain, None


async def _confirm(ctx: Context, what: str, message: str) -> str | InputRequiredResult | None:
    """None when approved; otherwise the tool's return value."""
    decision = await approval(ctx, message)
    if isinstance(decision, InputRequiredResult):
        return decision
    if decision != "accept":
        return f"{what} not started: approval was not given ({decision}). Nothing was sent."
    return None


def _umds_task(t: dict[str, Any]) -> bool:
    return "UMDS" in f"{t.get('name')} {t.get('type')}".upper()


UMDS_PARTIAL = (
    "A failed UMDS sync can still have updated SDDC Manager's patch store: a VVS "
    "(compatibility data) download error such as an HTTP 404 alone does not stop the ESX "
    "metadata download. Run esx_vlcm_sync, then check target_in_depot in esx_image_status, "
    "before deciding the target is missing."
)


def _started(what: str, resp: Any) -> str:
    task_id = resp.get("id") if isinstance(resp, dict) else None
    if not isinstance(task_id, str):
        return f"{what} submitted, but no task id was found in the response: {resp}"
    return f"{what} started. SDDC task id: {task_id}. Use sddc_wait to follow it."


async def _component_ids(
    c: SddcClient, domain_id: str, component: str, cluster_id: str | None
) -> tuple[set[str], str | None]:
    """Inventory ids of a component in a domain."""
    if component == "ESX":
        if not cluster_id:
            return set(), "Refused: ESX is checked per cluster; give cluster_id."
        cluster, refusal = guards.sddc_cluster(await c.elements("/clusters"), cluster_id, domain_id)
        return ({cluster_id} if cluster else set()), refusal
    if component == "VCENTER":
        found = guards.sddc_in_domain(await c.elements("/vcenters"), domain_id)
    else:
        found = guards.sddc_in_domain(await c.elements("/nsxt-clusters"), domain_id)
    if not found:
        return set(), f"Refused: SDDC Manager lists no {component} in domain {domain_id}."
    return {str(x.get("id")) for x in found}, None


def register_sddc(
    mcp: FastMCP,
    get_client: Callable[[], SddcClient],
    poll_interval: float = 30.0,
    max_poll_failures: int = 240,
    max_rejected: int = 60,
    max_pending_polls: int = 10,
) -> None:
    # ---- read tools -------------------------------------------------------------------

    @mcp.tool
    async def sddc_domains() -> list[dict[str, Any]]:
        """List SDDC Manager domains: id, name, type, status."""
        return [
            {k: d.get(k) for k in ("id", "name", "type", "status")}
            for d in await get_client().domains()
        ]

    @mcp.tool
    async def sddc_release(domain_id: str) -> dict[str, Any]:
        """The target release planned for a domain (empty strings mean nothing is planned)."""
        r = await get_client().release(domain_id)
        return {
            "domain_id": r.get("domainId", domain_id),
            "target_version": r.get("targetVersion"),
            "target_sddc_manager_version": r.get("targetSddcManagerVersion"),
            "has_patches": guards.sddc_has_custom_patches(r),
            "is_customized_bom": r.get("isCustomizedBom"),
        }

    @mcp.tool
    async def sddc_upgrade_sequence(domain_id: str, target_version: str) -> list[dict[str, Any]]:
        """Upgrade sequences SDDC Manager computes for a domain and target release."""
        data = await get_client().get(
            f"/upgradables/domains/{domain_id}/upgrade-sequences", targetVersion=target_version
        )
        sequences = data if isinstance(data, list) else data.get("elements", [])
        return [
            {
                "sequence_type": s.get("sequenceType"),
                "components": [
                    {
                        "type": c.get("type"),
                        "version": c.get("version"),
                        "order": c.get("applicabilityOrder"),
                        "status": c.get("applicabilityStatus"),
                    }
                    for c in s.get("components", [])
                ],
            }
            for s in sequences
        ]

    async def _upgradable_rows(c: SddcClient, domain_id: str, target: str) -> list[dict[str, Any]]:
        bundles = {b.get("id"): b for b in await c.bundles()}
        current = await c.current_versions()
        rows = []
        for u in await c.upgradables(domain_id, target):
            b = bundles.get(u.get("bundleId"), {})
            ctype = guards.sddc_bundle_type(b) if b else str(u.get("bundleType"))
            comps = b.get("components") or [{}]
            rows.append(
                {
                    "bundle_id": u.get("bundleId"),
                    "component": ctype,
                    # The bundle's own fromVersion is a placeholder; prefer the live version.
                    "from_version": current.get(ctype, comps[0].get("fromVersion")),
                    "to_version": guards.sddc_bundle_to_version(b) if b else None,
                    "status": u.get("status"),
                    "download_status": b.get("downloadStatus"),
                }
            )
        return rows

    @mcp.tool
    async def sddc_upgradables(domain_id: str, target_version: str) -> list[dict[str, Any]]:
        """Bundles SDDC Manager says can be applied next to a domain for a target release.

        Joined with /bundles for the component type, versions and download status.
        """
        return await _upgradable_rows(get_client(), domain_id, target_version)

    @mcp.tool
    async def sddc_bundles(target_version: str | None = None) -> list[dict[str, Any]]:
        """Bundles known to SDDC Manager: id, type, to version, downloadStatus.

        With target_version (for example 9.1.2.0), only bundles that end at that release.
        """
        out = []
        for b in await get_client().bundles():
            to = guards.sddc_bundle_to_version(b)
            if target_version and to != target_version and not to.startswith(target_version + "."):
                continue
            out.append(
                {
                    "id": b.get("id"),
                    "type": guards.sddc_bundle_type(b),
                    "to_version": to,
                    "download_status": b.get("downloadStatus"),
                }
            )
        return out

    @mcp.tool
    async def sddc_upgrades(limit: int = 10) -> list[dict[str, Any]]:
        """SDDC Manager upgrades (id, status, bundleId, taskId), as the API lists them."""
        return [
            {k: u.get(k) for k in ("id", "status", "bundleId", "taskId", "resourceType")}
            for u in (await get_client().upgrades())[:limit]
        ]

    @mcp.tool
    async def sddc_task(task_id: str) -> dict[str, Any]:
        """Top-level status of an SDDC Manager task plus its last few sub-tasks and errors.

        Only the top-level status decides success or failure.
        """
        t = await get_client().task(task_id)
        return {**_brief_task(t), "current_step": _current_step(t), **_recent(t)}

    @mcp.tool
    async def sddc_precheck_result(run_id: str, severity: str | None = None) -> dict[str, Any]:
        """Result of a precheck run (the run id sddc_precheck returned): status, counts per
        severity, and the first 20 ERROR and WARNING items with remediation.

        The run's status does not mean the checks passed; read the errors. Any ERROR means
        stop. severity (ERROR, WARNING, INFO) narrows the items listed.
        """
        # includeSummary=true drops validationResult, where the failed checks are.
        data = await get_client().get(f"/system/check-sets/{run_id}")
        return _precheck_result(run_id, data, severity)

    @mcp.tool
    async def sddc_versions(target_version: str) -> dict[str, Any]:
        """Installed vCenter, NSX, ESX and Avi versions, and what a target release's BOM lists.

        The versions the user checks for interoperability before an Avi upgrade. Avi clusters
        include their status, and avi_target_image is the controller image version to download.
        A read that fails is named in `errors`; its value is unknown, not absent.
        """
        c = get_client()
        errors: list[str] = []

        async def read(path: str) -> dict[str, Any]:
            try:
                return await c.get(path)
            except (SddcError, httpx.HTTPError, ValueError) as e:
                errors.append(f"{path}: {e}")
                return {}

        def elements(data: dict[str, Any]) -> list[dict[str, Any]]:
            return data.get("elements", []) or []

        installed = {}
        for name, path, key in (
            ("vcenter", "/vcenters", "version"),
            ("nsx", "/nsxt-clusters", "version"),
            ("esx", "/hosts", "esxiVersion"),
        ):
            found = {str(e.get(key) or "unknown") for e in elements(await read(path))}
            installed[name] = sorted(found)
        avi = [
            {
                "name": a.get("clusterName"),
                "fqdn": a.get("clusterFqdn"),
                "version": a.get("version"),
                "status": a.get("clusterStatus"),
                "domains": [d.get("name") for d in a.get("domains", []) or []],
            }
            for a in elements(await read("/nsx-alb-clusters"))
        ]
        releases = elements(await read("/releases"))
        release = next((r for r in releases if r.get("version") == target_version), None)
        if release is None:
            errors.append(f"/releases: no release {target_version}")
        bom = {b.get("name"): b.get("version") for b in (release or {}).get("bom", []) or []}
        target = {
            "vcenter": bom.get("VCENTER"),
            "nsx": bom.get("NSX_T_MANAGER"),
            "esx": bom.get("HOST") or bom.get("ESX_HOST"),
            "avi": bom.get("NSX_ALB"),
        }
        image = None
        if target["avi"]:
            image = guards.avi_image_tag(await read("/product-version-catalogs"), target["avi"])
        return {
            "installed": installed,
            "avi_clusters": avi,
            "target_version": target_version,
            "target_bom": target,
            "avi_target_image": image,
            "errors": errors,
        }

    # ---- write tools ------------------------------------------------------------------

    @mcp.tool
    async def sddc_plan(
        domain_id: str, target_version: str, ctx: Context
    ) -> str | InputRequiredResult:
        """Plan a domain to a target VCF release (no custom patches) after the user approves.

        Planning creates no task; check the result with sddc_release.
        """
        c = get_client()
        try:
            domain, refusal = await _lookup(c, domain_id)
            if refusal:
                return refusal
            assert domain is not None
            release = await c.release(domain_id)
            refusal = guards.sddc_no_custom_bom(release)
            if refusal:
                return refusal
            planned = guards.sddc_planned_target(release)
            if planned == target_version:
                return f"Domain {domain.get('name')} is already planned to {planned}. Nothing sent."
            if planned:
                return (
                    f"Refused: domain {domain.get('name')} is already planned to {planned}, "
                    f"not {target_version}. Changing a plan is the user's call in the SDDC "
                    "Manager UI."
                )
            refusal = guards.sddc_nothing_running(await c.tasks(), await c.upgrades())
            if refusal:
                return refusal
            refusal = guards.sddc_target_offered(await c.future_releases(domain_id), target_version)
            if refusal:
                return refusal
            current = await c.current_release(domain_id)
            stop = await _confirm(
                ctx,
                "plan",
                f"Approve planning domain {domain.get('name')} (id {domain_id}) to a new "
                f"release?\nComponent: VCF release plan\n"
                f"Current version: {current}\nTarget version: {target_version}",
            )
            if stop is not None:
                return stop
            await c.patch(f"/releases/domains/{domain_id}", {"targetVersion": target_version})
            after = await c.release(domain_id)
        except SddcError as e:
            return f"SDDC Manager error: {e}"
        return (
            f"Planned domain {domain.get('name')} to {target_version}. SDDC Manager now reports "
            f"target {after.get('targetVersion') or 'empty'}. No task was created."
        )

    @mcp.tool
    async def sddc_download(bundle_id: str, ctx: Context) -> str | InputRequiredResult:
        """Download one bundle now after the user approves. Returns the SDDC task id."""
        c = get_client()
        try:
            bundle = next((b for b in await c.bundles() if b.get("id") == bundle_id), None)
            if bundle is None:
                return f"Refused: {bundle_id!r} is not a bundle id known to SDDC Manager."
            refusal = guards.sddc_download_allowed(bundle)
            if refusal:
                return refusal
            ctype = guards.sddc_bundle_type(bundle)
            current = (await c.current_versions()).get(ctype, "see the SDDC Manager UI")
            stop = await _confirm(
                ctx,
                "download",
                f"Approve download of the {ctype} bundle (id {bundle_id})?\n"
                "Domain: any (bundles are shared by all domains)\n"
                f"Current version: {current}\n"
                f"Target version: {guards.sddc_bundle_to_version(bundle)}",
            )
            if stop is not None:
                return stop
            resp = await c.patch(
                f"/bundles/{bundle_id}", {"bundleDownloadSpec": {"downloadNow": True}}
            )
        except SddcError as e:
            return f"SDDC Manager error: {e}"
        task_id = resp.get("id") if isinstance(resp, dict) else None
        # SDDC Manager answers GET /v1/tasks/{id} with 404 for this task, so the download is
        # followed through the bundle's downloadStatus instead.
        return (
            f"Download of {ctype} bundle {bundle_id} started"
            + (f" (SDDC task id {task_id})" if isinstance(task_id, str) else "")
            + f". Use sddc_wait_download with bundle id {bundle_id} to follow it; "
            "sddc_wait cannot follow a download."
        )

    async def _check_set_resources(
        c: SddcClient, domain_id: str, target: str, component: str, cluster_id: str | None
    ) -> tuple[str | None, list[dict[str, Any]], str, str | None]:
        """(query id, resources to check, target build, refusal) for one component.

        Done the way the VCF Operations UI does it on 9.1: the target is the component's
        build from its next bundle (9.1.2.0.25936686, not 9.1.2.0), and the query returns the
        resources without check-set ids; the run then selects all checks with [{}]."""
        bundle_type = _PRECHECK_BUNDLE[component]
        bundles = {b.get("id"): b for b in await c.bundles()}
        ups = [
            u
            for u in await c.upgradables(domain_id, target)
            if guards.sddc_bundle_type(bundles.get(u.get("bundleId")) or {}) == bundle_type
            or u.get("bundleType") == bundle_type
        ]
        if cluster_id and component == "ESX":
            mine = [u for u in ups if (u.get("resource") or {}).get("resourceId") == cluster_id]
            ups = mine or [u for u in ups if (u.get("resource") or {}).get("type") != "CLUSTER"]
        bundle = bundles.get(ups[0].get("bundleId")) if ups else None
        if bundle is None:
            return None, [], "", (
                f"Refused: SDDC Manager offers no {bundle_type} bundle for domain {domain_id} "
                f"at {target}, so there is no {component} upgrade to precheck yet. Prechecks run "
                "for the component SDDC Manager offers next (sddc_upgradables)."
            )
        build = guards.sddc_bundle_to_version(bundle)

        async def query(resources: list[dict[str, Any]] | None) -> dict[str, Any]:
            domain: dict[str, Any] = {"domainId": domain_id}
            if resources is not None:
                domain["resources"] = resources
            return await c.post(
                "/system/check-sets/queries", {"checkSetType": "UPGRADE", "domains": [domain]}
            )

        if component == guards.SDDC_MANAGER:
            wanted = [{"resourceType": guards.SDDC_MANAGER, "resourceTargetVersion": build}]
            keys = None
        else:
            # The resource type names differ between components and releases, so ask which
            # resources there are and pick them by the ids in the inventory.
            ids, refusal = await _component_ids(c, domain_id, component, cluster_id)
            if refusal:
                return None, [], build, refusal
            offered = (await query(None)).get("resources") or []
            mine = [r for r in offered if r.get("resourceId") in ids]
            if not mine:
                types = ", ".join(sorted({str(r.get("resourceType")) for r in offered})) or "none"
                return None, [], build, (
                    f"Refused: SDDC Manager offers no upgrade checks for {component} "
                    f"({', '.join(sorted(ids))}). Resource types offered: {types}."
                )
            wanted = [
                {
                    "resourceType": r.get("resourceType"),
                    "resourceId": r.get("resourceId"),
                    "resourceTargetVersion": build,
                }
                for r in mine
            ]
            keys = {(r["resourceType"], r["resourceId"]) for r in wanted}
        result = await query(wanted)
        found = [
            r
            for r in result.get("resources") or []
            if (
                r.get("resourceType") == guards.SDDC_MANAGER
                if keys is None
                else (r.get("resourceType"), r.get("resourceId")) in keys
            )
        ]
        covered = {(r.get("resourceType"), r.get("resourceId")) for r in found}
        if not found or (keys and keys - covered):
            return None, [], build, (
                f"Refused: SDDC Manager returned no {component} resource to check at {build}."
            )
        return result.get("queryId"), found[:1] if keys is None else found, build, None

    @mcp.tool
    async def sddc_precheck(
        domain_id: str,
        ctx: Context,
        component: Literal["SDDC_MANAGER", "NSX", "VCENTER", "ESX"] = "SDDC_MANAGER",
        cluster_id: str | None = None,
    ) -> str | InputRequiredResult:
        """Run the upgrade precheck of one component for the planned target after the user
        approves. ESX needs the cluster_id to check. Returns the run id for
        sddc_wait_precheck.
        """
        c = get_client()
        try:
            domain, refusal = await _lookup(c, domain_id)
            if refusal:
                return refusal
            assert domain is not None
            target = guards.sddc_planned_target(await c.release(domain_id))
            if target is None:
                return (
                    f"Refused: domain {domain.get('name')} has no planned target release. "
                    "Run sddc_plan first."
                )
            query_id, resources, build, refusal = await _check_set_resources(
                c, domain_id, target, component, cluster_id
            )
            if refusal:
                return refusal
            listed = "\n".join(
                f"- {r.get('resourceName')} ({r.get('resourceType')}, resource id "
                f"{r.get('resourceId')}) at {r.get('resourceVersion')}"
                for r in resources
            )
            stop = await _confirm(
                ctx,
                "precheck",
                f"Approve the upgrade precheck of {component} in domain {domain.get('name')} "
                f"(id {domain_id})?\nResources and current versions:\n{listed}\n"
                f"Target version: {build} (VCF {target})\nCheck-set query: {query_id}",
            )
            if stop is not None:
                return stop
            # metadata.targetVersion is looked up as a VCF release: a component build such as
            # NSX 9.1.2.0.25929667 fails with HTTP 500 ("Failed to retrieve the VCF target
            # version release"). SDDC Manager's own build works because it is the plan's
            # targetSddcManagerVersion, so it keeps the build; the rest send the VCF release.
            # The component build goes only in the query's resourceTargetVersion.
            release_version = build if component == guards.SDDC_MANAGER else target
            resp = await c.post(
                "/system/check-sets",
                {
                    "queryId": query_id,
                    "resources": [
                        {
                            "resourceName": res.get("resourceName"),
                            "resourceId": res.get("resourceId"),
                            "resourceType": res.get("resourceType"),
                            "domain": res.get("domain"),
                            # [{}] selects every check, as the VCF Operations UI sends it.
                            "checkSets": [
                                {"checkSetId": cs.get("checkSetId")}
                                for cs in res.get("checkSets") or []
                            ]
                            or [{}],
                        }
                        for res in resources
                    ],
                    "metadata": {"targetVersion": release_version},
                },
            )
        except SddcError as e:
            return f"SDDC Manager error: {e}"
        run_id = resp.get("id") if isinstance(resp, dict) else None
        if not isinstance(run_id, str):
            return f"Precheck submitted, but no run id was found in the response: {resp}"
        # The run id is not an SDDC task: GET /v1/tasks/{id} answers 404.
        return (
            f"Precheck of {component} in domain {domain.get('name')} started. Run id: {run_id}. "
            "Use sddc_wait_precheck with this run id; it returns the findings. The run's status "
            "does not mean the checks passed: read the errors."
        )

    @mcp.tool
    async def sddc_upgrade(
        domain_id: str, bundle_id: str, ctx: Context
    ) -> str | InputRequiredResult:
        """Upgrade the SDDC Manager component of a domain with one bundle after approval.

        Returns the SDDC task id. For the other components use sddc_upgrade_nsx,
        sddc_upgrade_vcenter and sddc_upgrade_esx.
        """
        c = get_client()
        try:
            domain, refusal = await _lookup(c, domain_id)
            if refusal:
                return refusal
            assert domain is not None
            refusal = guards.sddc_nothing_running(await c.tasks(), await c.upgrades())
            if refusal:
                return refusal
            release = await c.release(domain_id)
            target = guards.sddc_planned_target(release)
            if target is None:
                return (
                    f"Refused: domain {domain.get('name')} has no planned target release. "
                    "Run sddc_plan first."
                )
            refusal = guards.sddc_no_custom_bom(release)
            if refusal:
                return refusal
            bundle, refusal = guards.sddc_upgrade_bundle(
                await c.upgradables(domain_id, target),
                await c.bundles(),
                bundle_id,
                domain_id,
                target,
            )
            if refusal:
                return refusal
            assert bundle is not None
            current = (await c.current_versions()).get(guards.SDDC_MANAGER, "unknown")
            stop = await _confirm(
                ctx,
                "upgrade",
                f"Approve upgrade of SDDC Manager in domain {domain.get('name')} "
                f"(id {domain_id})?\nCurrent version: {current}\n"
                f"Target version: {guards.sddc_bundle_to_version(bundle)}\n"
                f"Bundle: {bundle_id}",
            )
            if stop is not None:
                return stop
            resp = await c.post(
                "/upgrades",
                {
                    "bundleId": bundle_id,
                    "resourceType": "DOMAIN",
                    "resourceUpgradeSpecs": [{"resourceId": domain_id, "upgradeNow": True}],
                },
            )
        except SddcError as e:
            return f"SDDC Manager error: {e}"
        return _started(f"SDDC Manager upgrade in domain {domain.get('name')}", resp)

    # ---- long-running task ------------------------------------------------------------

    async def _poll(
        key: dict[str, Any],
        fetch: Callable[[], Awaitable[dict[str, Any]]],
        step: Callable[[dict[str, Any]], dict[str, Any] | str],
        progress: Progress,
    ) -> dict[str, Any]:
        """Call fetch every poll_interval until step returns a result (a dict) instead of a
        progress message. An upgrade can restart SDDC Manager, or the vCenter it logs in
        through, so connection errors, 5xx and rejected logins are tolerated for a while."""
        failures = rejected = 0
        while True:
            try:
                data = await fetch()
                failures = rejected = 0
            except (SddcError, httpx.TransportError) as e:
                status = e.status if isinstance(e, SddcError) else None
                if status is not None and status < 500 and status != 401:
                    return {**key, "status": "UNKNOWN", "error": str(e)}
                failures += 1
                rejected += status == 401
                await progress.set_message(
                    f"SDDC Manager unavailable ({failures}/{max_poll_failures})"
                )
                if failures >= max_poll_failures or rejected >= max_rejected:
                    return {
                        **key,
                        "status": "UNKNOWN",
                        "error": f"gave up after {failures} consecutive errors: {e}",
                    }
                await asyncio.sleep(poll_interval)
                continue
            out = step(data)
            if isinstance(out, dict):
                return out
            await progress.set_message(out)
            await asyncio.sleep(poll_interval)

    @mcp.tool(task=TaskConfig(mode="optional", poll_interval=timedelta(seconds=30)))
    async def sddc_wait(task_id: str, progress: Progress = Progress()) -> dict[str, Any]:  # noqa: B008
        """Poll an SDDC Manager task until it reaches a terminal status; return the final status.

        Not for bundle downloads: use sddc_wait_download. An upgrade can restart SDDC Manager,
        or the vCenter it logs in through. Connection errors and 5xx are tolerated for about
        2 hours, rejected logins for about 30 minutes.
        """
        c = get_client()

        def step(t: dict[str, Any]) -> dict[str, Any] | str:
            status = t.get("status")
            if not guards.sddc_is_terminal(status):
                return f"{t.get('name')}: {status} - {_current_step(t)}"
            out = {**_brief_task(t), "summary": f"{t.get('name')} finished {status}."}
            if guards.sddc_status(status) not in guards.SDDC_SUCCESS:
                out.update(_recent(t))
                if _umds_task(t):
                    out["next"] = UMDS_PARTIAL
            return out

        return await _poll({"task_id": task_id}, lambda: c.task(task_id), step, progress)

    @mcp.tool(task=TaskConfig(mode="optional", poll_interval=timedelta(seconds=30)))
    async def sddc_wait_download(
        bundle_id: str,
        progress: Progress = Progress(),  # noqa: B008
    ) -> dict[str, Any]:
        """Poll a bundle's download status until the download ends; return the final status.

        Use after sddc_download, with the bundle id. Errors are tolerated as in sddc_wait.
        """
        c = get_client()
        pending = 0

        def step(b: dict[str, Any]) -> dict[str, Any] | str:
            nonlocal pending
            status = guards.sddc_status(b.get("downloadStatus"))
            out = {"bundle_id": bundle_id, "status": status}
            if status == "PENDING":
                # Right after sddc_download the bundle can still read PENDING for a moment;
                # if it stays there the download never started.
                pending += 1
                if pending > max_pending_polls:
                    return {**out, "summary": "The download did not start: still PENDING."}
            elif guards.sddc_is_terminal(status):
                return {**out, "summary": f"Download of bundle {bundle_id} finished {status}."}
            return f"bundle {bundle_id}: {status or 'no status'}"

        return await _poll({"bundle_id": bundle_id}, lambda: c.bundle(bundle_id), step, progress)

    @mcp.tool(task=TaskConfig(mode="optional", poll_interval=timedelta(seconds=30)))
    async def sddc_wait_precheck(
        run_id: str,
        progress: Progress = Progress(),  # noqa: B008
    ) -> dict[str, Any]:
        """Poll a precheck run until it ends; return its findings as sddc_precheck_result does.

        Use after sddc_precheck, with its run id (not sddc_wait: the run is not an SDDC task).
        Any ERROR means stop. Errors are tolerated as in sddc_wait.
        """
        c = get_client()

        def step(data: dict[str, Any]) -> dict[str, Any] | str:
            status = guards.sddc_status(data.get("status"))
            if status in ("IN_PROGRESS", "PENDING", ""):
                pct = (data.get("discoveryProgress") or {}).get("percentageComplete")
                return f"precheck {run_id}: {status or 'no status'}" + (
                    f" ({pct}%)" if pct is not None else ""
                )
            return _precheck_result(run_id, data, None)

        return await _poll(
            {"run_id": run_id}, lambda: c.get(f"/system/check-sets/{run_id}"), step, progress
        )
