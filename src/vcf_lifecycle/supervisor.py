"""vSphere Supervisor upgrades through the vCenter API of a domain: a read, two approval-gated
writes and two waits.

The vCenter host comes from SDDC Manager. The paths are vCenter 9.1's
`namespace_management.software.supervisors` services, read from the vAPI metadata of a 9.1.2
vCenter:

- `GET  /software/supervisors/upgrades[/{supervisor}]`: current, desired and available versions,
  state (READY, INPROGRESS, ERROR) and the progress of a running upgrade
- `POST /software/supervisors/{supervisor}/prechecks?action=run` `{"target_version"}` (204)
- `GET  /software/supervisors/{supervisor}/prechecks`: results per target version
- `POST /software/supervisors/upgrades/jobs/{supervisor}`
  `{"desired_version", "ignore_precheck_warnings"}`
- `POST /software/supervisors/versions/{version}?action=check-compatibility&supervisor=<id>`:
  read only; COMPATIBLE, COMPATIBLE_AND_DEGRADED or INCOMPATIBLE with vCenter, ESX and NSX

The hosts, vLCM tasks and blockers of a running upgrade come from supervisor_progress.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import quote

import httpx
from fastmcp import Context, FastMCP
from fastmcp.dependencies import Progress
from fastmcp.utilities.tasks import TaskConfig
from mcp.types import InputRequiredResult

from . import guards
from . import supervisor_progress as sp
from .backup import domain_vcenter
from .client import BackupError, SddcClient, SddcError, VcenterClient
from .sddc import _confirm

NS = "/api/vcenter/namespace-management"
SUMMARIES = f"{NS}/supervisors/summaries"
UPGRADES = f"{NS}/software/supervisors/upgrades"
READ_ERRORS = (BackupError, SddcError, httpx.HTTPError, ValueError, KeyError, TypeError)
# Statuses of a precheck run (conditions.condition_group.status).
PRECHECK_DONE = {"SUCCEEDED", "WARNING", "ERROR", "UNKNOWN"}


def _msg(m: Any) -> str:
    if isinstance(m, dict):
        return str(m.get("default_message") or m.get("localized") or m.get("id") or "")[:300]
    return str(m or "")[:300]


def _prechecks_path(supervisor_id: str) -> str:
    return f"{NS}/software/supervisors/{supervisor_id}/prechecks"


def _when(value: Any) -> datetime | None:
    try:
        when = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=UTC)


def _findings(conditions: list[dict[str, Any]] | None) -> dict[str, list[dict[str, Any]]]:
    """Conditions that did not pass, by severity. A FALSE condition without a severity is an
    ERROR; an UNKNOWN one is listed under unknown."""
    out: dict[str, list[dict[str, Any]]] = {"errors": [], "warnings": [], "info": [], "unknown": []}
    for c in conditions or []:
        status = str(c.get("status") or "").upper()
        if status == "TRUE":
            continue
        item = {
            "type": c.get("type"),
            "description": _msg(c.get("description")),
            "reason": c.get("reason"),
            "messages": [_msg(m) for m in c.get("messages") or []][:5],
        }
        if status == "UNKNOWN":
            out["unknown"].append(item)
            continue
        severity = str(c.get("severity") or "ERROR").upper()
        key = {"WARNING": "warnings", "INFO": "info"}.get(severity, "errors")
        out[key].append(item)
    return out


def _result_for(prechecks: dict[str, Any] | None, target: str) -> dict[str, Any] | None:
    for r in (prechecks or {}).get("precheck_results") or []:
        if r.get("target_version") == target:
            return r
    return None


def _newest_transition(result: dict[str, Any]) -> datetime | None:
    times = [_when(c.get("last_transition_time")) for c in result.get("conditions") or []]
    return max((t for t in times if t), default=None)


def _compat_brief(info: dict[str, Any]) -> dict[str, Any]:
    return {
        "compatibility": info.get("compatibility"),
        "incompatibility_reasons": [_msg(m) for m in info.get("incompatibility_reasons") or []],
        "degraded_capabilities": [
            c.get("name")
            for c in info.get("capabilities") or []
            if c.get("status") == "SUPPORTED_AND_DEGRADED"
        ],
    }


def register_supervisor(
    mcp: FastMCP,
    get_sddc: Callable[[], SddcClient],
    get_vcenter: Callable[[str], VcenterClient],
    poll_interval: float = 30.0,
    max_poll_failures: int = 120,
    max_unchanged_polls: int = 10,
    stall_seconds: float = 7200.0,
) -> None:
    async def locate(
        domain_id: str, supervisor_id: str
    ) -> tuple[dict[str, Any], VcenterClient | None, dict[str, Any], str | None]:
        """(vCenter, its client, the Supervisor's upgrade info and summary, refusal)."""
        vc, refusal = await domain_vcenter(get_sddc(), domain_id)
        if refusal:
            return {}, None, {}, refusal
        v = get_vcenter(vc["fqdn"])
        summaries = (await v.get(SUMMARIES) or {}).get("items") or []
        summary = next((s for s in summaries if s.get("supervisor") == supervisor_id), None)
        if summary is None:
            known = ", ".join(str(s.get("supervisor")) for s in summaries) or "none"
            return (
                vc,
                v,
                {},
                (
                    f"Refused: vCenter {vc['fqdn']} has no Supervisor {supervisor_id!r}. "
                    f"Supervisors there: {known}."
                ),
            )
        upgrade = await v.get(f"{UPGRADES}/{supervisor_id}") or {}
        return vc, v, {**upgrade, "summary": summary.get("info") or {}}, None

    async def compatibility(v: VcenterClient, supervisor_id: str, version: str) -> dict[str, Any]:
        return _compat_brief(
            await v.post(
                f"{NS}/software/supervisors/versions/{quote(version, safe='')}",
                {},
                action="check-compatibility",
                supervisor=supervisor_id,
            )
            or {}
        )

    async def prechecks(v: VcenterClient, supervisor_id: str) -> dict[str, Any]:
        """Precheck results; vCenter answers 404 while none has run."""
        try:
            return await v.get(_prechecks_path(supervisor_id)) or {}
        except BackupError as e:
            if e.status == 404:
                return {}
            raise

    def health_refusal(sup: dict[str, Any], supervisor_id: str) -> str | None:
        state = str(sup.get("state") or "")
        if state != "READY":
            return (
                f"Refused: Supervisor {supervisor_id} upgrade state is {state or 'unknown'}, "
                "not READY. Follow a running upgrade with supervisor_wait; an ERROR state is "
                "for the user to resolve in vCenter."
            )
        info = sup["summary"]
        if info.get("config_status") != "RUNNING" or info.get("kubernetes_status") != "READY":
            return (
                f"Refused: Supervisor {info.get('name')} is config_status "
                f"{info.get('config_status')}, kubernetes_status {info.get('kubernetes_status')}. "
                "It must be RUNNING and READY."
            )
        return None

    def version_refusal(sup: dict[str, Any], target: str) -> str | None:
        if sup.get("current_version") == target:
            return f"Refused: the Supervisor is already at {target}."
        offered = sup.get("available_versions") or []
        if target not in offered:
            return (
                f"Refused: vCenter does not offer {target!r} for this Supervisor. Offered: "
                f"{', '.join(offered) or 'none'}."
            )
        return None

    # ---- read -------------------------------------------------------------------------

    @mcp.tool
    async def supervisor_status(
        domain_id: str, target_version: str | None = None
    ) -> dict[str, Any]:
        """The vSphere Supervisors on a domain's vCenter: health, upgrade state, current and
        available versions, the precheck results per target version and the Supervisor
        conditions that are not TRUE. Per Supervisor cluster, one row per host (Spherelet
        solution version current and target, vLCM compliance, maintenance mode, vSphere HA
        state, overall status, triggered alarms) and DRS faults; `blockers` lists hosts whose
        HA agent is not healthy, failed vLCM solution applies and DRS faults. During an upgrade
        also `upgrade_progress` (step, percent, components not ready), the WCP upgrade task and
        the cluster's vLCM tasks since the upgrade started. With target_version (a Supervisor
        version such as v1.34.11+vmware.5-vsc9.1.2.0-25946533), also vCenter's compatibility
        check of that version. Failed reads are listed in `errors`."""
        errors: list[str] = []
        out: dict[str, Any] = {"vcenter": None, "supervisors": [], "errors": errors}
        try:
            vc, refusal = await domain_vcenter(get_sddc(), domain_id)
            if refusal:
                raise ValueError(refusal)
            out["vcenter"] = {"fqdn": vc["fqdn"], "version": vc.get("version")}
            v = get_vcenter(vc["fqdn"])
            release = sp.vim_release(vc.get("version"))
            summaries = (await v.get(SUMMARIES) or {}).get("items") or []
            upgrades = {
                u.get("supervisor"): u
                for u in (await v.get(UPGRADES) or {}).get("supervisors") or []
            }
        except READ_ERRORS as e:
            errors.append(f"Supervisors: {e}")
            return out
        for s in summaries:
            sid = s.get("supervisor")
            info = s.get("info") or {}
            up = upgrades.get(sid) or {}
            row: dict[str, Any] = {
                "id": sid,
                "name": info.get("name"),
                "config_status": info.get("config_status"),
                "kubernetes_status": info.get("kubernetes_status"),
                "messages": [_msg(m) for m in info.get("messages") or []],
                "state": up.get("state"),
                "current_version": up.get("current_version"),
                "desired_version": up.get("desired_version"),
                "available_versions": up.get("available_versions") or [],
                "last_upgraded_date": up.get("last_upgraded_date"),
            }
            try:
                results = (await prechecks(v, str(sid))).get("precheck_results") or []
                row["prechecks"] = [
                    {
                        "target_version": r.get("target_version"),
                        "status": r.get("status"),
                        **{k: len(x) for k, x in _findings(r.get("conditions")).items()},
                    }
                    for r in results
                ]
            except READ_ERRORS as e:
                errors.append(f"Supervisor {sid} prechecks: {e}")
            if target_version:
                try:
                    row["compatibility"] = await compatibility(v, str(sid), target_version)
                except READ_ERRORS as e:
                    errors.append(f"Supervisor {sid} compatibility with {target_version}: {e}")
            try:
                row["conditions_not_ready"] = sp.not_true(
                    await v.get(f"{NS}/supervisors/{sid}/conditions")
                )
            except READ_ERRORS as e:
                errors.append(f"Supervisor {sid} conditions: {e}")
            upgrading = up.get("state") == "INPROGRESS"
            since = None
            if upgrading:
                try:
                    # The list has no upgrade_status; the per-Supervisor read has it.
                    detail = await v.get(f"{UPGRADES}/{sid}") or {}
                    row["upgrade_progress"] = sp.upgrade_progress(detail)
                except READ_ERRORS as e:
                    errors.append(f"Supervisor {sid} upgrade progress: {e}")
                try:
                    task = await sp.wcp_upgrade_task(v, release, info.get("name"))
                    row["upgrade_task"] = task
                    since = _when(task["started"]) if task else None
                except READ_ERRORS as e:
                    errors.append(f"Supervisor {sid} upgrade task: {e}")
            report = await sp.host_report(v, release, str(sid), since=since, history=upgrading)
            row["clusters"] = report["clusters"]
            row["blockers"] = report["blockers"]
            errors.extend(f"Supervisor {sid} {e}" for e in report["errors"])
            out["supervisors"].append(row)
        return out

    # ---- precheck ---------------------------------------------------------------------

    @mcp.tool
    async def supervisor_precheck(
        domain_id: str, supervisor_id: str, target_version: str, ctx: Context
    ) -> str | InputRequiredResult:
        """Run vCenter's Supervisor upgrade prechecks for one target version (one of the
        Supervisor's available_versions from supervisor_status) after the user approves.
        Follow it with supervisor_wait_precheck."""
        s = get_sddc()
        try:
            refusal = guards.sddc_nothing_running(await s.tasks(), await s.upgrades())
            if refusal:
                return refusal
            vc, v, sup, refusal = await locate(domain_id, supervisor_id)
            if refusal or v is None:
                return refusal or "Refused: no vCenter."
            if sup.get("state") == "INPROGRESS":
                return f"Refused: Supervisor {supervisor_id} is upgrading. Use supervisor_wait."
            refusal = version_refusal(sup, target_version)
            if refusal:
                return refusal
            compat = await compatibility(v, supervisor_id, target_version)
            if compat["compatibility"] == "INCOMPATIBLE":
                return (
                    f"Refused: vCenter reports {target_version} INCOMPATIBLE with this "
                    f"Supervisor's vCenter, ESX or NSX: {'; '.join(compat['incompatibility_reasons'])}"
                )
            name = sup["summary"].get("name")
            stop = await _confirm(
                ctx,
                "Supervisor precheck",
                f"Approve Supervisor upgrade precheck in domain {vc['domain_name']} "
                f"(id {domain_id})?\nvCenter: {vc['fqdn']}\n"
                f"Supervisor: {name} (id {supervisor_id})\n"
                f"Current version: {sup.get('current_version')}\n"
                f"Target version: {target_version}\n"
                f"Compatibility: {compat['compatibility']}"
                + (
                    f" (degraded: {', '.join(compat['degraded_capabilities'])})"
                    if compat["degraded_capabilities"]
                    else ""
                )
                + "\nThe precheck changes nothing on the Supervisor.",
            )
            if stop is not None:
                return stop
        except READ_ERRORS as e:
            return f"Supervisor precheck not started, a check failed: {e}"
        since = datetime.now(UTC).isoformat(timespec="seconds")
        try:
            await v.post(
                _prechecks_path(supervisor_id), {"target_version": target_version}, action="run"
            )
        except BackupError as e:
            if e.status is not None and 400 <= e.status < 500:
                return f"vCenter rejected the Supervisor precheck: {e}"
            return (
                f"The Supervisor precheck request failed after it was sent ({e}). It may have "
                "started. Check supervisor_status."
            )
        except httpx.HTTPError as e:
            return (
                f"The Supervisor precheck request failed after it was sent ({type(e).__name__}). "
                "It may have started. Check supervisor_status."
            )
        return (
            f"Supervisor precheck started for {target_version}. Use supervisor_wait_precheck "
            f"with domain_id {domain_id}, supervisor_id {supervisor_id}, target_version "
            f"{target_version} and since {since}."
        )

    async def poll(
        key: dict[str, Any],
        fetch: Callable[[], Any],
        step: Callable[[Any], dict[str, Any] | str],
        progress: Progress,
    ) -> dict[str, Any]:
        failures = 0
        while True:
            try:
                data = await fetch()
                failures = 0
            except (BackupError, SddcError, httpx.TransportError) as e:
                status = getattr(e, "status", None)
                if status is not None and status < 500 and status != 401:
                    return {**key, "status": "UNKNOWN", "error": str(e)}
                failures += 1
                await progress.set_message(
                    f"vCenter API unavailable ({failures}/{max_poll_failures})"
                )
                if failures >= max_poll_failures:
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

    async def client_for(domain_id: str) -> tuple[VcenterClient | None, str]:
        """(client, VI JSON release), or (None, why not)."""
        try:
            vc, refusal = await domain_vcenter(get_sddc(), domain_id)
        except READ_ERRORS as e:
            return None, str(e)
        if refusal:
            return None, refusal
        return get_vcenter(vc["fqdn"]), sp.vim_release(vc.get("version"))

    @mcp.tool(task=TaskConfig(mode="optional", poll_interval=timedelta(seconds=30)))
    async def supervisor_wait_precheck(
        domain_id: str,
        supervisor_id: str,
        target_version: str,
        since: str | None = None,
        progress: Progress = Progress(),  # noqa: B008
    ) -> dict[str, Any]:
        """Poll the Supervisor upgrade precheck for target_version until it is no longer
        RUNNING; return its status and the conditions that did not pass. `since` is the time
        supervisor_precheck returned. Judge it by `errors` and `warnings`. `host_warnings`
        lists what vCenter's precheck does not check but stops the host step: hosts whose
        vSphere HA agent is not healthy, and DRS faults."""
        key = {"supervisor_id": supervisor_id, "target_version": target_version}
        v, release = await client_for(domain_id)
        if v is None:
            return {**key, "status": "UNKNOWN", "error": release}
        started = _when(since) if since else None
        seen_running = False
        idle = 0

        def step(data: dict[str, Any]) -> dict[str, Any] | str:
            nonlocal seen_running, idle
            result = _result_for(data, target_version)
            status = str((result or {}).get("status") or "").upper()
            if result is None or status == "RUNNING" or status not in PRECHECK_DONE:
                if result is not None:
                    seen_running = True
                    idle = 0
                    return f"Supervisor precheck for {target_version}: {status or 'no status'}"
                idle += 1
                if idle > max_unchanged_polls:
                    return {**key, "status": "UNKNOWN", "summary": "No precheck result appeared."}
                return "Supervisor precheck not started yet"
            newest = _newest_transition(result)
            fresh = seen_running or started is None or (newest is not None and newest >= started)
            if not fresh:
                idle += 1
                if idle <= max_unchanged_polls:
                    return "Supervisor precheck: waiting for this run's result"
            findings = _findings(result.get("conditions"))
            out = {
                **key,
                "status": status,
                **findings,
                "summary": f"Supervisor precheck for {target_version} finished {status}: "
                f"{len(findings['errors'])} errors, {len(findings['warnings'])} warnings.",
            }
            if not fresh:
                out["note"] = (
                    "No condition changed since the precheck was started; this may be an "
                    "earlier run's result. Check supervisor_status."
                )
            return out

        out = await poll(key, lambda: prechecks(v, supervisor_id), step, progress)
        if out.get("status") in PRECHECK_DONE:
            report = await sp.host_report(v, release, supervisor_id)
            out["host_warnings"] = report["blockers"]
            if report["errors"]:
                out["host_errors"] = report["errors"]
        return out

    # ---- upgrade ----------------------------------------------------------------------

    @mcp.tool
    async def supervisor_upgrade(
        domain_id: str,
        supervisor_id: str,
        target_version: str,
        ctx: Context,
        accept_warnings: list[str] | None = None,
    ) -> str | InputRequiredResult:
        """Upgrade one Supervisor to target_version after the user approves. Needs a finished
        precheck for that version without errors; precheck warnings block it unless every
        warning's condition type is in accept_warnings. Follow it with supervisor_wait."""
        s = get_sddc()
        accept = set(accept_warnings or [])
        try:
            refusal = guards.sddc_nothing_running(await s.tasks(), await s.upgrades())
            if refusal:
                return refusal
            vc, v, sup, refusal = await locate(domain_id, supervisor_id)
            if refusal or v is None:
                return refusal or "Refused: no vCenter."
            refusal = health_refusal(sup, supervisor_id) or version_refusal(sup, target_version)
            if refusal:
                return refusal
            compat = await compatibility(v, supervisor_id, target_version)
            if compat["compatibility"] == "INCOMPATIBLE":
                return (
                    f"Refused: vCenter reports {target_version} INCOMPATIBLE: "
                    f"{'; '.join(compat['incompatibility_reasons'])}"
                )
            result = _result_for(await prechecks(v, supervisor_id), target_version)
            if result is None:
                return (
                    f"Refused: no precheck has run for {target_version}. Run "
                    "supervisor_precheck first."
                )
            status = str(result.get("status") or "").upper()
            findings = _findings(result.get("conditions"))
            if status not in {"SUCCEEDED", "WARNING"} or findings["errors"] or findings["unknown"]:
                return (
                    f"Refused: the precheck for {target_version} is {status or 'without status'} "
                    f"with {len(findings['errors'])} errors and {len(findings['unknown'])} "
                    "unknown conditions. Fix them and run the precheck again."
                )
            warnings = sorted({str(w["type"]) for w in findings["warnings"]})
            missing = [w for w in warnings if w not in accept]
            if missing:
                return (
                    f"Refused: the precheck has warnings that were not accepted: "
                    f"{', '.join(missing)}. The user must accept each by its type in "
                    "accept_warnings, or fix it and run the precheck again."
                )
            name = sup["summary"].get("name")
            report = await sp.host_report(v, sp.vim_release(vc.get("version")), supervisor_id)
            stop = await _confirm(
                ctx,
                "Supervisor upgrade",
                f"Approve Supervisor upgrade in domain {vc['domain_name']} (id {domain_id})?\n"
                f"vCenter: {vc['fqdn']}\nSupervisor: {name} (id {supervisor_id})\n"
                f"Current version: {sup.get('current_version')}\n"
                f"Target version: {target_version}\n"
                f"Compatibility: {compat['compatibility']}"
                + (
                    f" (degraded: {', '.join(compat['degraded_capabilities'])})"
                    if compat["degraded_capabilities"]
                    else ""
                )
                + f"\nPrecheck: {status}"
                + (f"\nAccepted precheck warnings: {', '.join(warnings)}" if warnings else "")
                + (
                    "\nHost warnings (the host step can stall on these):\n- "
                    + "\n- ".join(report["blockers"])
                    if report["blockers"]
                    else ""
                )
                + "\nThe control plane VMs are replaced one at a time and the Supervisor "
                "components on the ESX hosts are upgraded. The Supervisor API can be briefly "
                "unavailable. There is no rollback.",
            )
            if stop is not None:
                return stop
        except READ_ERRORS as e:
            return f"Supervisor upgrade not started, a check failed: {e}"
        body: dict[str, Any] = {"desired_version": target_version}
        if warnings:
            body["ignore_precheck_warnings"] = True
        try:
            resp = await v.post(f"{UPGRADES}/jobs/{supervisor_id}", body)
        except BackupError as e:
            if e.status is not None and 400 <= e.status < 500:
                return f"vCenter rejected the Supervisor upgrade: {e}"
            return (
                f"The Supervisor upgrade request failed after it was sent ({e}). It may have "
                "started. Check supervisor_status; do not send it again."
            )
        except httpx.HTTPError as e:
            return (
                f"The Supervisor upgrade request failed after it was sent ({type(e).__name__}). "
                "It may have started. Check supervisor_status; do not send it again."
            )
        job = f" Job id: {resp}." if isinstance(resp, str) else ""
        return (
            f"Supervisor upgrade to {target_version} started.{job} Use supervisor_wait with "
            f"domain_id {domain_id}, supervisor_id {supervisor_id} and target_version "
            f"{target_version}."
        )

    @mcp.tool(task=TaskConfig(mode="optional", poll_interval=timedelta(seconds=30)))
    async def supervisor_wait(
        domain_id: str,
        supervisor_id: str,
        target_version: str,
        progress: Progress = Progress(),  # noqa: B008
    ) -> dict[str, Any]:
        """Poll a Supervisor upgrade until the Supervisor is READY at target_version (SUCCEEDED)
        or its upgrade state is ERROR (FAILED); then read its health. Returns early with
        STALLED when a vLCM solution apply on a Supervisor cluster fails after the wait
        started (vCenter keeps retrying it while the upgrade stays INPROGRESS), or when the
        step and percent have not changed for stall_seconds; a STALLED result has the hosts,
        vLCM tasks and blockers. Each result has the last step and percent. Anything but
        SUCCEEDED means stop."""
        key = {"supervisor_id": supervisor_id, "target_version": target_version}
        v, release = await client_for(domain_id)
        if v is None:
            return {**key, "status": "UNKNOWN", "error": release}
        started = datetime.now(UTC)
        clock = asyncio.get_running_loop().time
        seen_progress = False
        idle = 0
        last_progress: dict[str, Any] | None = None
        mark: tuple[Any, Any] | None = None
        mark_since = clock()
        clusters: list[str] | None = None

        async def fetch() -> dict[str, Any]:
            nonlocal clusters
            up = await v.get(f"{UPGRADES}/{supervisor_id}") or {}
            failed: list[dict[str, Any]] = []
            if up.get("state") == "INPROGRESS":
                try:
                    if clusters is None:
                        clusters = await sp.supervisor_clusters(v, supervisor_id)
                    for c in clusters:
                        failed += sp.failed_applies(
                            await sp.recent_cluster_tasks(v, release, c), started
                        )
                except sp.READ_ERRORS:
                    pass  # the next poll reads them again
            return {"up": up, "failed": failed}

        def step(data: dict[str, Any]) -> dict[str, Any] | str:
            nonlocal seen_progress, idle, last_progress, mark, mark_since
            up = data["up"]
            state = str(up.get("state") or "")
            current = up.get("current_version")
            running = up.get("upgrade_status") or {}
            if state == "INPROGRESS":
                seen_progress = True
                idle = 0
                last_progress = sp.upgrade_progress(up) or {}
                if data["failed"]:
                    return {
                        **key,
                        "status": "STALLED",
                        "current_version": current,
                        "upgrade_progress": last_progress,
                        "failed_applies": data["failed"],
                        "summary": "A vLCM solution apply failed on a Supervisor cluster during "
                        f"the host step: {data['failed'][-1]['error'] or 'no message'}",
                    }
                now = clock()
                new_mark = (last_progress.get("step"), last_progress.get("percent"))
                if new_mark != mark:
                    mark, mark_since = new_mark, now
                elif now - mark_since >= stall_seconds:
                    return {
                        **key,
                        "status": "STALLED",
                        "current_version": current,
                        "upgrade_progress": last_progress,
                        "summary": f"The upgrade has been at {mark[1]}% ({mark[0]}) for "
                        f"{round((now - mark_since) / 60)} minutes.",
                    }
                return (
                    f"Supervisor upgrade to {running.get('desired_version') or target_version}: "
                    f"{last_progress.get('percent', '?')}% {last_progress.get('step') or ''}"
                ).strip()
            msgs = [
                _msg(m.get("details") if isinstance(m, dict) else m)
                for m in [*(up.get("messages") or []), *(running.get("messages") or [])]
            ]
            if state == "READY" and current == target_version:
                return {**key, "status": "SUCCEEDED", "current_version": current, "messages": msgs}
            if state == "ERROR":
                comps = _findings(running.get("components"))
                return {
                    **key,
                    "status": "FAILED",
                    "current_version": current,
                    "messages": msgs,
                    "failed_components": comps["errors"] + comps["unknown"],
                }
            idle += 1
            if seen_progress or idle > max_unchanged_polls:
                return {
                    **key,
                    "status": "UNKNOWN",
                    "state": state,
                    "current_version": current,
                    "messages": msgs,
                    "summary": f"The Supervisor is {state or 'in no state'} at {current}, not at "
                    f"{target_version}" + ("." if seen_progress else ", and no upgrade started."),
                }
            return f"Supervisor upgrade not started yet ({state} at {current})"

        out = await poll(key, fetch, step, progress)
        if last_progress is not None:
            out.setdefault("upgrade_progress", last_progress)
        if out.get("status") == "STALLED":
            try:
                summary = next(
                    (
                        i.get("info") or {}
                        for i in (await v.get(SUMMARIES) or {}).get("items") or []
                        if i.get("supervisor") == supervisor_id
                    ),
                    {},
                )
                task = await sp.wcp_upgrade_task(v, release, summary.get("name"))
                out["upgrade_task"] = task
                since = (_when(task["started"]) if task else None) or started
            except READ_ERRORS:
                since = started
            report = await sp.host_report(v, release, supervisor_id, since=since, history=True)
            out.update(clusters=report["clusters"], blockers=report["blockers"])
            if report["errors"]:
                out["errors"] = report["errors"]
        if out.get("status") == "SUCCEEDED":
            try:
                items = (await v.get(SUMMARIES) or {}).get("items") or []
                info = next(
                    (i.get("info") or {} for i in items if i.get("supervisor") == supervisor_id), {}
                )
                out["config_status"] = info.get("config_status")
                out["kubernetes_status"] = info.get("kubernetes_status")
                if (
                    info.get("config_status") != "RUNNING"
                    or info.get("kubernetes_status") != "READY"
                ):
                    out["status"] = "UNHEALTHY"
            except READ_ERRORS as e:
                out["health_error"] = str(e)
        out.setdefault(
            "summary",
            f"Supervisor {supervisor_id} upgrade to {target_version} finished {out['status']}.",
        )
        return out
