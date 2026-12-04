"""Read-only views of a running Supervisor upgrade, for supervisor_status and supervisor_wait.

The Supervisor's own API (`software/supervisors/upgrades/{supervisor}`) only says INPROGRESS
with a step and percent. During the "upgrade host" step the work is done by vSphere Lifecycle
Manager on each Supervisor cluster: it sets the new Spherelet solution, scans, applies it
(`ClusterApplySolutionTask`) and puts each host in maintenance mode. When that apply fails,
vCenter retries it while the Supervisor still reports INPROGRESS at the same percent, so the
cause is only visible in the cluster's vLCM tasks and the hosts.

Paths, all read only and checked against a 9.1.2 vCenter during a stalled upgrade:

- `GET /api/vcenter/namespace-management/supervisors/{supervisor}/conditions`
- `GET /api/vcenter/namespace-management/supervisors/{supervisor}/topology`: zones and clusters
- `GET /api/esx/settings/clusters/{cluster}/software/compliance`: per host, the
  `com.vmware.vsphere-wcp` solution's current and target version
- VI JSON API (`/sdk/vim25/{release}/...`, which accepts the `/api` session):
  `ClusterComputeResource/{cluster}/host|recentTask|drsFault|configurationEx`,
  `HostSystem/{host}/name|runtime|overallStatus|triggeredAlarmState`, `Alarm/{alarm}/info`,
  `Task/{task}/info`, `TaskManager/TaskManager/recentTask`, and the task history:
  `TaskManager/TaskManager/CreateCollectorForTasks`, `TaskHistoryCollector/{id}/latestPage`,
  `.../ReadNextTasks`, `.../DestroyCollector`. Collector ids contain `[` and `]`; httpx keeps
  them unencoded in the path, which vCenter needs.
"""

from __future__ import annotations

import asyncio
import re
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

from .client import BackupError, VcenterClient

NS = "/api/vcenter/namespace-management"
SOLUTION = "com.vmware.vsphere-wcp"
VLCM = "com.vmware.vcIntegrity.lifecycle."
APPLY = f"{VLCM}ClusterApplySolutionTask"
WCP_UPGRADE = "com.vmware.wcp.upgrade"
ENTER_MM = "ClusterComputeResource.enterMaintenanceMode"
# vSphere HA agent states that are healthy; anything else fails vLCM's host health check.
HA_OK = {"master", "connectedToMaster"}
# The oldest VI JSON release; used when the vCenter version cannot be read.
VIM_FALLBACK = "8.0.1.0"
HISTORY_PAGES = 10
TASK_FETCH_LIMIT = 60
READ_ERRORS = (BackupError, httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError)


def vim_release(version: Any) -> str:
    """VI JSON release from a vCenter version such as 9.1.2.0.25946533."""
    m = re.match(r"^(\d+)\.(\d+)\.(\d+)(?:\.(\d+))?", str(version or ""))
    if not m or int(m.group(1)) < 8:
        return VIM_FALLBACK
    return ".".join(g or "0" for g in m.groups())


def _vim(release: str, path: str) -> str:
    return f"/sdk/vim25/{release}/{path}"


def _moref(kind: str, value: str) -> dict[str, str]:
    return {"_typeName": "ManagedObjectReference", "type": kind, "value": value}


def _text(m: Any) -> str:
    if isinstance(m, dict):
        return str(
            m.get("default_message") or m.get("message") or m.get("localized") or m.get("id") or ""
        )[:300]
    return str(m or "")[:300]


def _condition(c: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": c.get("type"),
        "status": c.get("status"),
        "severity": c.get("severity") or None,
        "reason": c.get("reason") or None,
        "description": _text(c.get("description")),
        "messages": [_text(m) for m in c.get("messages") or []][:5],
        "last_transition_time": c.get("last_transition_time"),
    }


def not_true(conditions: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    return [_condition(c) for c in conditions or [] if str(c.get("status") or "") != "TRUE"]


def upgrade_progress(upgrade: dict[str, Any]) -> dict[str, Any] | None:
    """Step, percent and component conditions of a running upgrade, from
    software/supervisors/upgrades/{supervisor}."""
    status = upgrade.get("upgrade_status") or {}
    if not status:
        return None
    p = status.get("progress") or {}
    total, done = p.get("total"), p.get("completed")
    percent = (
        round(done * 100 / total)
        if isinstance(total, int | float) and isinstance(done, int | float) and total
        else done
    )
    components = status.get("components") or []
    counts: dict[str, int] = {}
    for c in components:
        key = str(c.get("status") or "UNKNOWN")
        counts[key] = counts.get(key, 0) + 1
    return {
        "desired_version": status.get("desired_version"),
        "step": _text(p.get("message")) or None,
        "percent": percent,
        "components": counts,
        "components_not_ready": not_true(components),
        "messages": [_text(m) for m in status.get("messages") or []][:10],
    }


def task_row(info: dict[str, Any]) -> dict[str, Any]:
    error = info.get("error") or {}
    messages = [_text(m) for m in error.get("faultMessage") or []]
    return {
        "task": info.get("key"),
        "name": info.get("descriptionId"),
        "entity": info.get("entityName"),
        "state": info.get("state"),
        "progress": info.get("progress"),
        "started": info.get("startTime"),
        "completed": info.get("completeTime"),
        "message": _text(info.get("description")) or None,
        "error": "; ".join(m for m in messages if m)
        or error.get("localizedMessage")
        or (error.get("faultstring") if error else None)
        or None,
    }


def _when(value: Any) -> datetime | None:
    try:
        when = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=UTC)


def failed_applies(rows: list[dict[str, Any]], since: datetime | None) -> list[dict[str, Any]]:
    """vLCM solution applies that ended in error at or after since."""
    out = []
    for r in rows:
        if r["name"] != APPLY or r["state"] != "error":
            continue
        ended = _when(r["completed"]) or _when(r["started"])
        if since is None or (ended is not None and ended >= since):
            out.append(r)
    return out


async def supervisor_clusters(v: VcenterClient, supervisor_id: str) -> list[str]:
    zones = await v.get(f"{NS}/supervisors/{supervisor_id}/topology") or []
    return [str(c) for z in zones for c in z.get("clusters") or []]


async def task_infos(v: VcenterClient, release: str, refs: list[dict[str, Any]]) -> list[dict]:
    refs = refs[:TASK_FETCH_LIMIT]
    infos = await asyncio.gather(
        *(v.get(_vim(release, f"Task/{r.get('value')}/info")) for r in refs),
        return_exceptions=True,
    )
    return [i for i in infos if isinstance(i, dict)]


async def recent_cluster_tasks(v: VcenterClient, release: str, cluster: str) -> list[dict]:
    """Rows of the cluster's recent tasks (vCenter keeps finished ones for a few minutes)."""
    refs = await v.get(_vim(release, f"ClusterComputeResource/{cluster}/recentTask")) or []
    return [task_row(i) for i in await task_infos(v, release, refs)]


async def wcp_upgrade_task(v: VcenterClient, release: str, name: str | None) -> dict | None:
    """The running com.vmware.wcp.upgrade task of the Supervisor called name."""
    refs = await v.get(_vim(release, "TaskManager/TaskManager/recentTask")) or []
    for info in await task_infos(v, release, refs):
        if info.get("descriptionId") == WCP_UPGRADE and (
            name is None or info.get("entityName") == name
        ):
            return task_row(info)
    return None


async def task_history(
    v: VcenterClient, release: str, cluster: str, since: datetime
) -> list[dict[str, Any]]:
    """Rows of every task on the cluster started since, oldest first."""
    spec = {
        "filter": {
            "_typeName": "TaskFilterSpec",
            "entity": {
                "_typeName": "TaskFilterSpecByEntity",
                "entity": _moref("ClusterComputeResource", cluster),
                "recursion": "self",
            },
            "time": {
                "_typeName": "TaskFilterSpecByTime",
                "timeType": "startedTime",
                "beginTime": since.astimezone(UTC).isoformat(timespec="seconds"),
            },
        }
    }
    collector = await v.post(_vim(release, "TaskManager/TaskManager/CreateCollectorForTasks"), spec)
    cid = (collector or {}).get("value")
    if not cid:
        return []
    base = _vim(release, f"TaskHistoryCollector/{cid}")
    seen: dict[str, dict[str, Any]] = {}
    try:
        for info in await v.get(f"{base}/latestPage") or []:
            seen[str(info.get("key"))] = info
        for _ in range(HISTORY_PAGES):
            page = await v.post(f"{base}/ReadNextTasks", {"maxCount": 100}) or []
            if not page:
                break
            for info in page:
                seen[str(info.get("key"))] = info
    finally:
        try:
            await v.post(f"{base}/DestroyCollector", {})
        except READ_ERRORS:
            pass
    rows = [task_row(i) for i in seen.values()]
    return sorted(rows, key=lambda r: str(r["started"] or ""))


async def cluster_hosts(v: VcenterClient, release: str, cluster: str) -> dict[str, Any]:
    """Per host: Spherelet solution version and compliance, maintenance mode, vSphere HA
    state, overall status and triggered alarms; plus HA enabled and DRS faults."""
    refs = await v.get(_vim(release, f"ClusterComputeResource/{cluster}/host")) or []
    try:
        config = await v.get(_vim(release, f"ClusterComputeResource/{cluster}/configurationEx"))
        ha_enabled = bool(((config or {}).get("dasConfig") or {}).get("enabled"))
    except READ_ERRORS:
        ha_enabled = None
    try:
        compliance = await v.get(f"/api/esx/settings/clusters/{cluster}/software/compliance")
        per_host = (compliance or {}).get("hosts") or {}
    except READ_ERRORS:
        per_host = {}
    alarm_names: dict[str, str] = {}

    async def alarm_name(ref: dict[str, Any]) -> str:
        key = str(ref.get("value"))
        if key not in alarm_names:
            try:
                info = await v.get(_vim(release, f"Alarm/{key}/info")) or {}
                alarm_names[key] = str(info.get("name") or key)
            except READ_ERRORS:
                alarm_names[key] = key
        return alarm_names[key]

    async def host(ref: dict[str, Any]) -> dict[str, Any]:
        moid = str(ref.get("value"))
        name, runtime, overall, alarms, issues = await asyncio.gather(
            v.get(_vim(release, f"HostSystem/{moid}/name")),
            v.get(_vim(release, f"HostSystem/{moid}/runtime")),
            v.get(_vim(release, f"HostSystem/{moid}/overallStatus")),
            v.get(_vim(release, f"HostSystem/{moid}/triggeredAlarmState")),
            v.get(_vim(release, f"HostSystem/{moid}/configIssue")),
        )
        runtime = runtime or {}
        comp = per_host.get(moid) or {}
        sol = (comp.get("solutions") or {}).get(SOLUTION) or {}
        return {
            "host": moid,
            "name": name,
            "connection": runtime.get("connectionState"),
            "maintenance_mode": runtime.get("inMaintenanceMode"),
            "ha_state": (runtime.get("dasHostState") or {}).get("state"),
            "overall_status": overall,
            "alarms": [
                f"{await alarm_name(a.get('alarm') or {})} ({a.get('overallStatus')})"
                for a in alarms or []
            ],
            "config_issues": list(
                dict.fromkeys(
                    str(i.get("fullFormattedMessage") or "").strip()[:300] for i in issues or []
                )
            )[:3],
            "compliance_errors": [
                _text(n.get("message"))
                for n in (comp.get("notifications") or {}).get("errors") or []
            ][:3],
            "spherelet_current": (sol.get("current") or {}).get("version"),
            "spherelet_target": (sol.get("target") or {}).get("version"),
            "spherelet_status": sol.get("status"),
            "compliance": comp.get("status"),
            "impact": comp.get("impact"),
            "stage_status": comp.get("stage_status"),
        }

    hosts = list(await asyncio.gather(*(host(r) for r in refs)))
    drs: list[dict[str, Any]] = []
    try:
        for f in await v.get(_vim(release, f"ClusterComputeResource/{cluster}/drsFault")) or []:
            for by_vm in f.get("faultsByVm") or []:
                vm = str((by_vm.get("vm") or {}).get("value"))
                try:
                    vm_name = await v.get(_vim(release, f"VirtualMachine/{vm}/name"))
                except READ_ERRORS:
                    vm_name = vm
                drs.append(
                    {
                        "reason": f.get("reason"),
                        "vm": vm_name,
                        "faults": [x.get("faultstring") for x in by_vm.get("fault") or []],
                    }
                )
    except READ_ERRORS:
        pass
    return {"ha_enabled": ha_enabled, "hosts": hosts, "drs_faults": drs}


def blockers(cluster: str, view: dict[str, Any], failed: list[dict[str, Any]]) -> list[str]:
    """Known causes of a stuck host step, in plain sentences."""
    out = []
    for h in view["hosts"]:
        name = h["name"] or h["host"]
        if h["connection"] not in (None, "connected"):
            out.append(f"{cluster}: host {name} is {h['connection']}.")
        if h["compliance_errors"]:
            out.append(
                f"{cluster}: vLCM cannot check host {name} "
                f"({h['compliance'] or 'no compliance'}): {'; '.join(h['compliance_errors'])}"
            )
        if h["overall_status"] == "red":
            out.append(
                f"{cluster}: host {name} overall status is red"
                + (f": {h['config_issues'][0]}" if h["config_issues"] else ".")
            )
        if view["ha_enabled"] and h["ha_state"] not in HA_OK:
            out.append(
                f"{cluster}: host {name} vSphere HA state is {h['ha_state'] or 'unknown'}; vLCM's "
                "health check fails on it. Run 'Reconfigure for vSphere HA' on the host."
            )
    for f in failed:
        out.append(
            f"{cluster}: vLCM {f['task']} (apply solution) failed at {f['completed']}: "
            f"{f['error'] or 'no message'}"
        )
    for d in view["drs_faults"]:
        out.append(
            f"{cluster}: DRS fault {d['reason']} on VM {d['vm']}: {'; '.join(map(str, d['faults']))}"
            " (can stop a host from entering maintenance mode)."
        )
    return out


async def host_report(
    v: VcenterClient,
    release: str,
    supervisor_id: str,
    since: datetime | None = None,
    history: bool = False,
) -> dict[str, Any]:
    """Per Supervisor cluster: hosts, DRS faults, vLCM tasks since the upgrade started (with
    history) and blockers. Reads that fail are listed in `errors`."""
    errors: list[str] = []
    clusters: list[dict[str, Any]] = []
    try:
        moids = await supervisor_clusters(v, supervisor_id)
    except READ_ERRORS as e:
        return {"clusters": [], "blockers": [], "errors": [f"topology: {e}"]}
    start = since or datetime.now(UTC) - timedelta(hours=24)
    found: list[str] = []
    for c in moids:
        row: dict[str, Any] = {"cluster": c}
        try:
            view = await cluster_hosts(v, release, c)
            row.update(view)
        except READ_ERRORS as e:
            errors.append(f"cluster {c} hosts: {e}")
            view = {"ha_enabled": None, "hosts": [], "drs_faults": []}
        failed: list[dict[str, Any]] = []
        if history:
            try:
                rows = await task_history(v, release, c, start)
                vlcm = [
                    r for r in rows if str(r["name"]).startswith((VLCM, ENTER_MM, "com.vmware.wcp"))
                ]
                failed = failed_applies(vlcm, start)
                row["vlcm_tasks"] = vlcm[-20:]
                row["failed_apply_attempts"] = len(failed)
            except READ_ERRORS as e:
                errors.append(f"cluster {c} task history: {e}")
        clusters.append(row)
        found += blockers(c, view, failed[-3:])
    return {"clusters": clusters, "blockers": found, "errors": errors}
