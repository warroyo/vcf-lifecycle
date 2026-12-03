"""vCenter and NSX backups before their upgrades: a read, two approval-gated writes, two waits.

The hosts come from SDDC Manager. The default target is SDDC Manager's own backup location,
where SDDC Manager already sends the NSX backups. Nothing here restores or deletes a backup.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

import httpx
from fastmcp import Context, FastMCP
from fastmcp.dependencies import Progress
from fastmcp.utilities.tasks import TaskConfig
from mcp.types import InputRequiredResult

from . import guards
from .client import BackupError, NsxClient, SddcClient, SddcError, VcenterClient
from .sddc import _confirm, _lookup

VC_BACKUP = "/api/appliance/recovery/backup"
LOCATION_TYPES = {"FTP", "FTPS", "HTTP", "HTTPS", "SCP", "SFTP", "NFS", "SMB"}
VC_RUNNING = {"INPROGRESS", "NONE"}
TASK_RUNNING = {"PENDING", "RUNNING", "BLOCKED"}
SAME_HOST = (
    "WARNING: the target is the SDDC Manager appliance itself. A backup stored on SDDC Manager "
    "is lost with it (single point of failure). Acceptable in a lab; accept only if you know."
)
READ_ERRORS = (BackupError, SddcError, httpx.HTTPError, ValueError, KeyError, TypeError)


def _stamp() -> str:
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")


def _age_hours(when: datetime | None) -> float | None:
    if when is None:
        return None
    return round((datetime.now(UTC) - when).total_seconds() / 3600, 1)


def _iso(value: Any) -> datetime | None:
    try:
        when = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=UTC)


def _ms(value: Any) -> datetime | None:
    return datetime.fromtimestamp(value / 1000, UTC) if isinstance(value, int | float) else None


def _when(ms: Any) -> str | None:
    when = _ms(ms)
    return when.isoformat() if when else None


def _text(messages: Any) -> list[str]:
    return [
        str(m.get("default_message") or m.get("id") or "")[:300]
        for m in messages or []
        if isinstance(m, dict)
    ]


def _sddc_host(sddc: SddcClient) -> str:
    return (urlsplit(sddc.settings.host).hostname or "").lower()


def _sddc_location(config: dict[str, Any]) -> dict[str, Any] | None:
    locs = config.get("backupLocations") or []
    if not locs:
        return None
    loc = locs[0]
    return {
        "protocol": str(loc.get("protocol") or "").upper(),
        "server": loc.get("server"),
        "port": loc.get("port"),
        "username": loc.get("username"),
        "directory": str(loc.get("directoryPath") or "").rstrip("/"),
    }


def _target(
    sddc_loc: dict[str, Any] | None, location: str | None, location_user: str | None
) -> tuple[dict[str, Any], str | None]:
    """(location_type, base url, user, server) of the backup, or a refusal."""
    if location:
        parts = urlsplit(location)
        kind = parts.scheme.upper()
        if kind not in LOCATION_TYPES or not parts.hostname:
            return {}, (
                f"Refused: {location!r} is not a backup location URL. Use "
                "<protocol>://<server>[:port]/<path>, protocol one of "
                f"{', '.join(sorted(t.lower() for t in LOCATION_TYPES))}."
            )
        return {
            "type": kind,
            "base": location.rstrip("/"),
            "user": location_user,
            "server": parts.hostname.lower(),
        }, None
    if sddc_loc is None or not sddc_loc["server"] or not sddc_loc["directory"]:
        return {}, (
            "Refused: SDDC Manager has no backup location, and no location was given. Give "
            "location (and location_user), or configure the SDDC Manager backup first."
        )
    if sddc_loc["protocol"] not in LOCATION_TYPES:
        return {}, f"Refused: SDDC Manager's backup protocol {sddc_loc['protocol']} is unknown."
    port = f":{sddc_loc['port']}" if sddc_loc.get("port") else ""
    return {
        "type": sddc_loc["protocol"],
        "base": f"{sddc_loc['protocol'].lower()}://{sddc_loc['server']}{port}"
        f"{sddc_loc['directory']}",
        "user": location_user or sddc_loc["username"],
        "server": str(sddc_loc["server"]).lower(),
    }, None


def _vc_parts(
    offered: list[dict[str, Any]], wanted: list[str] | None
) -> tuple[list[str], str | None]:
    """vCenter's own default parts, or the ones asked for plus the required ones."""
    ids = {str(p.get("id")) for p in offered}
    required = [str(p.get("id")) for p in offered if p.get("optional") is False]
    if wanted is None:
        return [
            str(p.get("id"))
            for p in offered
            if p.get("selected_by_default") or p.get("optional") is False
        ], None
    unknown = [w for w in wanted if w not in ids]
    if unknown:
        return [], (
            f"Refused: vCenter offers no backup part {', '.join(unknown)}. "
            f"Offered: {', '.join(sorted(ids))}."
        )
    return [*required, *(w for w in wanted if w not in required)], None


def _newest(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    return max(rows, key=lambda r: r.get("start_time") or 0, default=None)


async def domain_vcenter(s: SddcClient, domain_id: str) -> tuple[dict[str, Any], str | None]:
    """The one vCenter of a domain, as SDDC Manager lists it, plus the domain name."""
    domain, refusal = await _lookup(s, domain_id)
    if refusal or domain is None:
        return {}, refusal
    found = guards.sddc_in_domain(await s.elements("/vcenters"), domain_id)
    if len(found) != 1 or not found[0].get("fqdn"):
        return {}, f"Refused: expected one vCenter in the domain, found {len(found)}."
    return {**found[0], "domain_name": domain.get("name")}, None


def register_backup(
    mcp: FastMCP,
    get_sddc: Callable[[], SddcClient],
    get_vcenter: Callable[[str], VcenterClient],
    get_nsx: Callable[[str], NsxClient],
    location_password: Callable[[], str],
    poll_interval: float = 30.0,
    max_poll_failures: int = 20,
    max_unchanged_polls: int = 10,
) -> None:
    async def vcenter_of(domain_id: str) -> tuple[dict[str, Any], str | None]:
        return await domain_vcenter(get_sddc(), domain_id)

    async def nsx_of(domain_id: str) -> tuple[dict[str, Any], str | None]:
        s = get_sddc()
        domain, refusal = await _lookup(s, domain_id)
        if refusal or domain is None:
            return {}, refusal
        found = guards.sddc_in_domain(await s.elements("/nsxt-clusters"), domain_id)
        if len(found) != 1 or not found[0].get("vipFqdn"):
            return {}, f"Refused: expected one NSX instance in the domain, found {len(found)}."
        return {**found[0], "domain_name": domain.get("name")}, None

    async def poll(
        key: dict[str, Any],
        fetch: Callable[[], Awaitable[Any]],
        step: Callable[[Any], dict[str, Any] | str],
        progress: Progress,
    ) -> dict[str, Any]:
        failures = 0
        while True:
            try:
                data = await fetch()
                failures = 0
            except (BackupError, httpx.TransportError) as e:
                status = e.status if isinstance(e, BackupError) else None
                if status is not None and status < 500 and status != 401:
                    return {**key, "status": "UNKNOWN", "error": str(e)}
                failures += 1
                await progress.set_message(f"API unavailable ({failures}/{max_poll_failures})")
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

    # ---- read -------------------------------------------------------------------------

    @mcp.tool
    async def backup_status(domain_id: str) -> dict[str, Any]:
        """Backups of a domain's vCenter and NSX: SDDC Manager's backup location, the newest
        successful vCenter backup and NSX cluster backup with their age in hours, and any
        backup running now. Failed reads are listed in `errors`."""
        s = get_sddc()
        errors: list[str] = []
        out: dict[str, Any] = {"sddc_backup_location": None, "vcenter": None, "nsx": None}
        try:
            out["sddc_backup_location"] = _sddc_location(
                await s.get("/system/backup-configuration")
            )
        except READ_ERRORS as e:
            errors.append(f"SDDC Manager backup configuration: {e}")

        try:
            vc, refusal = await vcenter_of(domain_id)
            if refusal:
                raise ValueError(refusal)
            v = get_vcenter(vc["fqdn"])
            jobs = await v.get(f"{VC_BACKUP}/job/details") or {}
            done = [
                {"id": k, **j}
                for k, j in jobs.items()
                if j.get("status") == "SUCCEEDED" and _iso(j.get("end_time"))
            ]
            last = max(done, key=lambda j: _iso(j.get("end_time")), default=None)
            out["vcenter"] = {
                "fqdn": vc["fqdn"],
                "version": vc.get("version"),
                "schedules": len(await v.get(f"{VC_BACKUP}/schedules") or {}),
                "running": [k for k, j in jobs.items() if j.get("status") in TASK_RUNNING],
                "last_succeeded": None
                if last is None
                else {
                    "job_id": last["id"],
                    "end_time": last.get("end_time"),
                    "age_hours": _age_hours(_iso(last.get("end_time"))),
                    "location": last.get("location"),
                    "size": last.get("size"),
                },
            }
        except READ_ERRORS as e:
            errors.append(f"vCenter: {e}")

        try:
            nsx, refusal = await nsx_of(domain_id)
            if refusal:
                raise ValueError(refusal)
            n = get_nsx(nsx["vipFqdn"])
            config = await n.get("/api/v1/cluster/backups/config")
            history = await n.get("/api/v1/cluster/backups/history")
            status = await n.get("/api/v1/cluster/backups/status")
            ok = [r for r in history.get("cluster_backup_statuses") or [] if r.get("success")]
            last = max(ok, key=lambda r: r.get("end_time") or 0, default=None)
            server = config.get("remote_file_server") or {}
            out["nsx"] = {
                "fqdn": nsx["vipFqdn"],
                "version": nsx.get("version"),
                "backup_enabled": config.get("backup_enabled"),
                "target": {"server": server.get("server"), "directory": server.get("directory_path")}
                if server
                else None,
                "operation": status.get("operation_type"),
                "last_succeeded": None
                if last is None
                else {
                    "backup_id": last.get("backup_id"),
                    "end_time": _when(last.get("end_time")),
                    "age_hours": _age_hours(_ms(last.get("end_time"))),
                },
            }
        except READ_ERRORS as e:
            errors.append(f"NSX: {e}")
        out["errors"] = errors
        return out

    # ---- vCenter ----------------------------------------------------------------------

    @mcp.tool
    async def vcenter_backup(
        domain_id: str,
        ctx: Context,
        location: str | None = None,
        location_user: str | None = None,
        parts: list[str] | None = None,
    ) -> str | InputRequiredResult:
        """Take a file-based backup of a domain's vCenter after the user approves. The
        target is SDDC Manager's backup location unless `location` (a URL such as
        sftp://server:22/path) is given; each backup goes in its own new folder. The location
        password comes from VCF_BACKUP_LOCATION_PASSWORD. `parts` defaults to the parts vCenter
        itself selects by default. Returns the backup job id for vcenter_backup_wait."""
        s = get_sddc()
        try:
            refusal = guards.sddc_nothing_running(await s.tasks(), await s.upgrades())
            if refusal:
                return refusal
            vc, refusal = await vcenter_of(domain_id)
            if refusal:
                return refusal
            sddc_loc = None
            if not location:
                sddc_loc = _sddc_location(await s.get("/system/backup-configuration"))
            target, refusal = _target(sddc_loc, location, location_user)
            if refusal:
                return refusal
            password = location_password()
            if target["user"] and not password:
                return (
                    f"Refused: the backup location needs the password of {target['user']}. Set "
                    "VCF_BACKUP_LOCATION_PASSWORD in the server's environment and restart it."
                )
            v = get_vcenter(vc["fqdn"])
            jobs = await v.get(f"{VC_BACKUP}/job/details") or {}
            running = [k for k, j in jobs.items() if j.get("status") in TASK_RUNNING]
            if running:
                return (
                    f"Refused: vCenter backup job {running[0]} is still running. Follow it with "
                    "vcenter_backup_wait."
                )
            chosen, refusal = _vc_parts(await v.get(f"{VC_BACKUP}/parts") or [], parts)
            if refusal:
                return refusal
            version = str(vc.get("version") or "unknown")
            folder = f"{target['base']}/{vc['fqdn']}/M_{version}_{_stamp()}"
            same = target["server"] == _sddc_host(s)
            stop = await _confirm(
                ctx,
                "vCenter backup",
                f"Approve vCenter backup in domain {vc['domain_name']} (id {domain_id})?\n"
                f"vCenter: {vc['fqdn']}\nVersion: {version}\n"
                f"Target: {folder} ({target['type']}, user {target['user'] or 'none'})\n"
                f"Parts: {', '.join(chosen)}\n"
                "vCenter stays up; the backup takes from minutes to over an hour."
                + (f"\n{SAME_HOST}" if same else ""),
            )
            if stop is not None:
                return stop
        except READ_ERRORS as e:
            return f"vCenter backup not started, a check failed: {e}"
        body: dict[str, Any] = {
            "parts": chosen,
            "location_type": target["type"],
            "location": folder,
            "comment": f"vcf-lifecycle pre-upgrade backup of {version}",
        }
        if target["user"]:
            body["location_user"] = target["user"]
            body["location_password"] = password
        try:
            resp = await v.post(f"{VC_BACKUP}/job", body)
        except BackupError as e:
            if e.status is not None and 400 <= e.status < 500:
                return f"vCenter rejected the backup: {e}"
            return (
                f"The vCenter backup request failed after it was sent ({e}). It may have "
                "started. Check backup_status; do not send it again."
            )
        except httpx.HTTPError as e:
            return (
                f"The vCenter backup request failed after it was sent ({type(e).__name__}). It "
                "may have started. Check backup_status; do not send it again."
            )
        job_id = resp.get("id") if isinstance(resp, dict) else None
        if not isinstance(job_id, str):
            return f"vCenter backup submitted, but no job id was found in the response: {resp}"
        state = resp.get("state")
        if state == "FAILED":
            msgs = "; ".join(_text(resp.get("messages")))
            return f"vCenter backup FAILED at start (job {job_id}): {msgs}"
        return (
            f"vCenter backup started. Job id: {job_id}. Location: {folder}. Use "
            f"vcenter_backup_wait with domain_id {domain_id} and job_id {job_id}."
        )

    @mcp.tool(task=TaskConfig(mode="optional", poll_interval=timedelta(seconds=30)))
    async def vcenter_backup_wait(
        domain_id: str,
        job_id: str,
        progress: Progress = Progress(),  # noqa: B008
    ) -> dict[str, Any]:
        """Poll a vCenter backup job until it ends; return its state, location, size and
        messages. Anything but SUCCEEDED means stop."""
        key = {"job_id": job_id}
        try:
            vc, refusal = await vcenter_of(domain_id)
        except READ_ERRORS as e:
            return {**key, "status": "UNKNOWN", "error": str(e)}
        if refusal:
            return {**key, "status": "UNKNOWN", "error": refusal}
        v = get_vcenter(vc["fqdn"])

        def step(job: Any) -> dict[str, Any] | str:
            job = job if isinstance(job, dict) else {}
            state = str(job.get("state") or "")
            if state in VC_RUNNING or not state:
                return f"vCenter backup {job_id}: {state or 'no state'} ({job.get('progress')}%)"
            return {
                **key,
                "status": state,
                "start_time": job.get("start_time"),
                "end_time": job.get("end_time"),
                "messages": _text(job.get("messages"))[-5:],
            }

        out = await poll(key, lambda: v.get(f"{VC_BACKUP}/job/{job_id}"), step, progress)
        if out.get("status") == "UNKNOWN":
            return out
        try:
            details = (await v.get(f"{VC_BACKUP}/job/details", jobs=job_id) or {}).get(job_id) or {}
            out.update(
                {
                    "location": details.get("location"),
                    "size": details.get("size"),
                    "duration_seconds": details.get("duration"),
                }
            )
        except READ_ERRORS as e:
            out["details_error"] = str(e)
        out["summary"] = f"vCenter backup {job_id} of {vc['fqdn']} finished {out['status']}."
        return out

    # ---- NSX --------------------------------------------------------------------------

    @mcp.tool
    async def nsx_backup(domain_id: str, ctx: Context) -> str | InputRequiredResult:
        """Back up a domain's NSX Manager cluster to its configured remote target (the one
        SDDC Manager set) after the user approves. Returns what nsx_backup_wait needs."""
        s = get_sddc()
        try:
            refusal = guards.sddc_nothing_running(await s.tasks(), await s.upgrades())
            if refusal:
                return refusal
            nsx, refusal = await nsx_of(domain_id)
            if refusal:
                return refusal
            n = get_nsx(nsx["vipFqdn"])
            config = await n.get("/api/v1/cluster/backups/config")
            server = config.get("remote_file_server") or {}
            if not server.get("server"):
                return (
                    f"Refused: NSX {nsx['vipFqdn']} has no backup target. Configure it in SDDC "
                    "Manager or NSX first."
                )
            status = await n.get("/api/v1/cluster/backups/status")
            if str(status.get("operation_type") or "none").lower() != "none":
                return (
                    f"Refused: NSX {nsx['vipFqdn']} is already running a "
                    f"{status.get('operation_type')} operation. Wait for it to finish."
                )
            history = await n.get("/api/v1/cluster/backups/history")
            before = _newest(history.get("cluster_backup_statuses") or [])
            previous = (before or {}).get("backup_id")
            same = str(server.get("server")).lower() == _sddc_host(s)
            stop = await _confirm(
                ctx,
                "NSX backup",
                f"Approve NSX backup in domain {nsx['domain_name']} (id {domain_id})?\n"
                f"NSX: {nsx['vipFqdn']}\nVersion: {nsx.get('version')}\n"
                f"Target: {server.get('server')}:{server.get('directory_path')}\n"
                "Backs up the cluster, node and inventory configuration; NSX stays up."
                + (f"\n{SAME_HOST}" if same else ""),
            )
            if stop is not None:
                return stop
        except READ_ERRORS as e:
            return f"NSX backup not started, a check failed: {e}"
        try:
            await n.post("/api/v1/cluster", action="backup_to_remote")
        except BackupError as e:
            if e.status is not None and 400 <= e.status < 500:
                return f"NSX rejected the backup: {e}"
            return (
                f"The NSX backup request failed after it was sent ({e}). It may have started. "
                "Check backup_status; do not send it again."
            )
        except httpx.HTTPError as e:
            return (
                f"The NSX backup request failed after it was sent ({type(e).__name__}). It may "
                "have started. Check backup_status; do not send it again."
            )
        return (
            f"NSX backup started on {nsx['vipFqdn']}. Use nsx_backup_wait with domain_id "
            f"{domain_id} and previous_backup_id {previous!r}."
        )

    @mcp.tool(task=TaskConfig(mode="optional", poll_interval=timedelta(seconds=30)))
    async def nsx_backup_wait(
        domain_id: str,
        previous_backup_id: str | None = None,
        progress: Progress = Progress(),  # noqa: B008
    ) -> dict[str, Any]:
        """Poll an NSX backup started by nsx_backup until it ends; return whether the cluster
        and node backups succeeded. previous_backup_id is the one nsx_backup returned.
        Anything but SUCCEEDED means stop."""
        key: dict[str, Any] = {"previous_backup_id": previous_backup_id}
        try:
            nsx, refusal = await nsx_of(domain_id)
        except READ_ERRORS as e:
            return {**key, "status": "UNKNOWN", "error": str(e)}
        if refusal:
            return {**key, "status": "UNKNOWN", "error": refusal}
        n = get_nsx(nsx["vipFqdn"])
        idle = 0

        async def fetch() -> dict[str, Any]:
            status = await n.get("/api/v1/cluster/backups/status")
            if str(status.get("operation_type") or "none").lower() != "none":
                return {"status": status}
            return {"status": status, "history": await n.get("/api/v1/cluster/backups/history")}

        def step(data: dict[str, Any]) -> dict[str, Any] | str:
            nonlocal idle
            status = data["status"]
            if "history" not in data:
                idle = 0
                return (
                    f"NSX {status.get('operation_type')}: "
                    f"{status.get('current_step') or status.get('current_step_title') or ''}"
                )
            history = data["history"]
            cluster = _newest(history.get("cluster_backup_statuses") or [])
            if cluster is None or cluster.get("backup_id") == previous_backup_id:
                # Right after nsx_backup the operation can still read none for a moment.
                idle += 1
                if idle > max_unchanged_polls:
                    return {
                        **key,
                        "status": "UNKNOWN",
                        "summary": "No new NSX backup appeared. Check backup_status.",
                    }
                return "NSX backup not started yet"
            bid = cluster.get("backup_id")
            node = next(
                (
                    r
                    for r in history.get("node_backup_statuses") or []
                    if r.get("backup_id") == bid
                ),
                None,
            )
            ok = cluster.get("success") is True and (node is None or node.get("success") is True)
            failed = [
                f"{what}: {r.get('error_message') or r.get('error_code') or 'failed'}"
                for what, r in (("cluster", cluster), ("node", node))
                if r is not None and r.get("success") is not True
            ]
            return {
                **key,
                "status": "SUCCEEDED" if ok else "FAILED",
                "backup_id": bid,
                "start_time": _when(cluster.get("start_time")),
                "end_time": _when(cluster.get("end_time")),
                "errors": failed,
                "summary": f"NSX backup {bid} of {nsx['vipFqdn']} "
                f"{'SUCCEEDED' if ok else 'FAILED'}.",
            }

        return await poll(key, fetch, step, progress)

