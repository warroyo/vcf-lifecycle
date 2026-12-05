"""ESX cluster images before an ESX upgrade: a read, four approval-gated writes and a wait.

The steps the Upgrade Planner export calls "Build ESX image in vCenter" and "Importing Images
for Lifecycle". Everything SDDC Manager's 9.1 API can do goes through it:

- `GET  /v1/hosts`, `/v1/clusters`: each cluster's hosts and their installed ESX
- `GET  /v1/clusters/{id}/image-compliance`: the cluster's compliance with its image (404 until
  SDDC Manager computed it)
- `GET  /v1/personalities`: SDDC Manager's cluster images
- `POST /v1/vcenters/repository-images/queries`, `GET .../queries/{id}`: vCenter's image library
- `GET  /v1/system/settings/depot/depot-sync-info`: the depot sync state
- `PATCH /v1/system/host-bundle-depot` `{"action": "SYNC"}`: the UMDS (ESX) depot sync
- `POST /v1/personalities` REFERRED: import a cluster's image or a library image

SDDC Manager cannot compose an image, and it has no read of a cluster's desired image (its
`/v1/upgradables/domains/{id}/clusters` returns no softwareInfo on 9.1.2), of the vLCM depot or
of drafts. Only the build and those reads use the vCenter API (vSphere Lifecycle Manager's `esx.settings`, paths read from the vAPI metadata of a
9.1.2 vCenter):

- `GET  /api/esx/settings/clusters/{cluster}/software`: the cluster's desired image
- `GET  /api/esx/settings/depot-content/{base-images,add-ons,components}`
- `GET  /api/esx/settings/depots/online`, `.../depots/sync-schedule`: vLCM's depots
- `POST /api/esx/settings/depots?action=sync&vmw-task=true`: vLCM's depot sync
- `GET|POST /api/esx/settings/clusters/{cluster}/software/drafts`: list, create
- `PUT  .../drafts/{draft}/software/base-image` `{"version"}`, `.../software/add-on`
  `{"name", "version"}`, `PATCH .../software/components` `{"components_to_set"}`
- `POST .../drafts/{draft}?action=validate|commit&vmw-task=true`, `DELETE .../drafts/{draft}`
- `GET  /api/cis/tasks/{task}`

Nothing here remediates a cluster: SDDC Manager's ESX upgrade does that.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import httpx
from fastmcp import Context, FastMCP
from fastmcp.dependencies import Progress
from fastmcp.utilities.tasks import TaskConfig
from mcp.types import InputRequiredResult

from . import guards
from .backup import domain_vcenter
from .client import BackupError, SddcClient, SddcError, VcenterClient
from .sddc import UMDS_PARTIAL, _confirm, _started, _umds_task

SETTINGS = "/api/esx/settings"
DEPOT = f"{SETTINGS}/depot-content"
DEPOTS = f"{SETTINGS}/depots"
TASKS = "/api/cis/tasks"
REPO_QUERIES = "/vcenters/repository-images/queries"
READ_ERRORS = (BackupError, SddcError, httpx.HTTPError, ValueError, KeyError, TypeError)
TASK_RUNNING = {"PENDING", "RUNNING", "BLOCKED"}
TASK = {"vmw-task": "true"}
QUERY_DONE = {"COMPLETED", "FAILED"}


def _software_path(moid: str) -> str:
    return f"{SETTINGS}/clusters/{moid}/software"


def _drafts_path(moid: str) -> str:
    return f"{_software_path(moid)}/drafts"


def _msg(m: Any) -> str:
    if isinstance(m, dict):
        return str(m.get("default_message") or m.get("localized") or m.get("id") or "")[:300]
    return str(m or "")[:300]


def _image(sw: dict[str, Any]) -> dict[str, Any]:
    """The parts of a vCenter desired image that decide what a new one needs."""
    add_on = sw.get("add_on") or None
    return {
        "base_image": (sw.get("base_image") or {}).get("version"),
        "add_on": {"name": add_on.get("name"), "version": add_on.get("version")}
        if add_on
        else None,
        "components": dict(sw.get("components") or {}),
        "hardware_support": sorted((sw.get("hardware_support") or {}).get("packages") or {}),
        "solutions": {k: (v or {}).get("version") for k, v in (sw.get("solutions") or {}).items()},
    }


def _named_versions(items: Any) -> dict[str, str]:
    """SDDC Manager components or packages, as a map or a list, to name: version."""
    if isinstance(items, list):
        return {
            str(i.get("id") or i.get("name") or i.get("pkg")): str(i.get("version"))
            for i in items
            if isinstance(i, dict)
        }
    out: dict[str, str] = {}
    for k, v in (items or {}).items() if isinstance(items, dict) else []:
        out[str(k)] = str(v.get("version") if isinstance(v, dict) else v)
    return out


def _sddc_image(sw: dict[str, Any] | None) -> dict[str, Any]:
    """An SDDC Manager softwareInfo in the same shape as _image."""
    sw = sw or {}
    add_on = sw.get("addOn") or None
    return {
        "base_image": (sw.get("baseImage") or {}).get("version"),
        "add_on": {"name": add_on.get("name"), "version": add_on.get("version")}
        if add_on
        else None,
        "components": _named_versions(sw.get("components")),
        "hardware_support": sorted(
            _named_versions((sw.get("hardwareSupport") or {}).get("packages"))
        ),
    }


def _repo_image(r: dict[str, Any]) -> dict[str, Any]:
    sw = r.get("repositoryImageSoftware") or {}
    add_on = sw.get("addOn") or None
    return {
        "vcenter_image_id": (r.get("repositoryImageId") or {}).get("vCenterImageId"),
        "name": r.get("name"),
        "base_image": (sw.get("baseImage") or {}).get("version"),
        "add_on": {"name": add_on.get("name"), "version": add_on.get("version")}
        if add_on
        else None,
        "components": _named_versions(sw.get("components")),
        "modified": r.get("modifiedTime"),
    }


def _depot_versions(items: list[dict[str, Any]] | None) -> dict[str, list[str]]:
    """vCenter depot add-ons or components: name to the versions the depot holds."""
    return {
        str(i.get("name")): [str(v.get("version")) for v in i.get("versions") or []]
        for i in items or []
    }


def _notifications(n: Any) -> dict[str, list[str]]:
    n = n if isinstance(n, dict) else {}
    return {
        key: [_msg(x.get("message") if isinstance(x, dict) else x) for x in n.get(key) or []]
        for key in ("errors", "warnings", "info")
    }


def _task_messages(task: dict[str, Any]) -> dict[str, list[str]]:
    """Notifications of a vLCM task, from the result and the task itself, plus its error."""
    out = _notifications(
        (task.get("result") or {}).get("notifications")
        if isinstance(task.get("result"), dict)
        else None
    )
    own = _notifications(task.get("notifications"))
    for key in out:
        out[key] += [m for m in own[key] if m not in out[key]]
    err = task.get("error")
    if isinstance(err, dict):
        out["errors"] += [_msg(m) for m in err.get("messages") or []]
    return out


def _online_depots(depots: Any) -> list[dict[str, Any]]:
    """vLCM's online depots (a map of depot id to summary), enabled ones first."""
    items = depots.items() if isinstance(depots, dict) else []
    rows = [
        {
            "id": k,
            "location": d.get("location"),
            "enabled": d.get("enabled"),
            "description": d.get("description"),
            "owner": d.get("ownerdata") or d.get("owner"),
        }
        for k, d in items
        if isinstance(d, dict)
    ]
    return sorted(rows, key=lambda r: (r["enabled"] is not True, str(r["location"])))


def _brief_draft(draft_id: str, d: dict[str, Any]) -> str:
    meta = d.get("metadata") or {}
    return (
        f"{draft_id} (owner {meta.get('owner')}, {meta.get('status')}, "
        f"created {meta.get('creation_time')})"
    )


def _esx(image: dict[str, Any]) -> str:
    return image.get("base_image") or "unknown"


def _esx_bundles(bundles: list[dict[str, Any]], target: str) -> list[dict[str, Any]]:
    """SDDC Manager's ESX (HOST) bundles of the target build, with their download status."""
    return [
        {
            "id": b.get("id"),
            "version": b.get("version"),
            "download_status": guards.sddc_status(b.get("downloadStatus")),
        }
        for b in bundles
        if guards.sddc_bundle_type(b) == guards.ESX_BUNDLE
        and guards.sddc_bundle_to_version(b) == target
    ]


def _bundle_refusal(bundles: list[dict[str, Any]], target: str) -> str | None:
    """Refusal while the target's ESX bundle is known but not downloaded: no sync can bring
    the build into vCenter's depot before that."""
    if not bundles or any(b["download_status"] == "SUCCESSFUL" for b in bundles):
        return None
    busy = next((b for b in bundles if b["download_status"] in guards.SDDC_DOWNLOAD_BUSY), None)
    if busy:
        return (
            f"Refused: the ESX {target} bundle ({busy['id']}) download is "
            f"{busy['download_status']}. Follow it with sddc_wait_download, then sync."
        )
    return (
        f"Refused: the ESX {target} bundle ({bundles[0]['id']}) is not downloaded "
        f"({bundles[0]['download_status'] or 'no status'}). Download it with sddc_download "
        "and follow it with sddc_wait_download first."
    )


def register_esx_image(
    mcp: FastMCP,
    get_sddc: Callable[[], SddcClient],
    get_vcenter: Callable[[str], VcenterClient],
    poll_interval: float = 10.0,
    max_poll_failures: int = 60,
    validate_max_polls: int = 90,
    query_max_polls: int = 12,
) -> None:
    async def sddc_cluster(
        domain_id: str, cluster_id: str
    ) -> tuple[dict[str, Any], dict[str, Any], str | None]:
        """(vCenter, the SDDC Manager cluster, refusal). SDDC Manager only."""
        s = get_sddc()
        vc, refusal = await domain_vcenter(s, domain_id)
        if refusal:
            return {}, {}, refusal
        cluster, refusal = guards.sddc_cluster(await s.elements("/clusters"), cluster_id, domain_id)
        if refusal or cluster is None:
            return vc, {}, refusal or "Refused: unknown cluster."
        if cluster.get("isImageBased") is not True:
            return (
                vc,
                cluster,
                (
                    f"Refused: cluster {cluster.get('name')} is not image based; it has no "
                    "vSphere Lifecycle Manager image."
                ),
            )
        return vc, cluster, None

    async def repository_images(vcenter_id: str) -> list[dict[str, Any]]:
        """vCenter's image library, through SDDC Manager's asynchronous query."""
        s = get_sddc()
        data = await s.post(REPO_QUERIES, {"vCenterIds": [vcenter_id]}) or {}

        def done(info: dict[str, Any]) -> bool:
            # 9.1 answers {"status": "COMPLETED", "queryId"}; the reference also documents
            # completed/failure flags.
            return bool(
                info.get("completed")
                or info.get("failure")
                or str(info.get("status") or "").upper() in QUERY_DONE
                or not info.get("queryId")
            )

        for _ in range(query_max_polls):
            info = data.get("queryInfo") or {}
            if done(info):
                break
            await asyncio.sleep(poll_interval)
            data = await s.get(f"{REPO_QUERIES}/{info['queryId']}") or {}
        info = data.get("queryInfo") or {}
        failed = info.get("failure") or str(info.get("status") or "").upper() == "FAILED"
        if failed or data.get("errors"):
            detail = (info.get("errorResponse") or {}).get("message") or data.get("errors")
            raise ValueError(f"repository images query failed: {detail}")
        if not done(info):
            raise ValueError("repository images query did not complete in time")
        return [_repo_image(r) for r in (data.get("result") or {}).get("elements") or []]

    async def locate(
        domain_id: str, cluster_id: str
    ) -> tuple[dict[str, Any], VcenterClient | None, dict[str, Any], str, str | None]:
        """For the build: (vCenter, its client, the SDDC Manager cluster, its vCenter id,
        refusal)."""
        vc, cluster, refusal = await sddc_cluster(domain_id, cluster_id)
        if refusal:
            return vc, None, cluster, "", refusal
        v = get_vcenter(vc["fqdn"])
        found = await v.get("/api/vcenter/cluster", names=cluster.get("name")) or []
        if len(found) != 1:
            return (
                vc,
                v,
                cluster,
                "",
                (
                    f"Refused: vCenter {vc['fqdn']} has {len(found)} clusters named "
                    f"{cluster.get('name')!r}, expected one."
                ),
            )
        return vc, v, cluster, str(found[0]["cluster"]), None

    async def base_images(v: VcenterClient) -> list[str]:
        return [str(b.get("version")) for b in await v.get(f"{DEPOT}/base-images") or []]

    async def drafts(v: VcenterClient, moid: str) -> dict[str, Any]:
        return await v.get(_drafts_path(moid)) or {}

    # ---- read -------------------------------------------------------------------------

    @mcp.tool
    async def esx_image_status(domain_id: str, target_version: str) -> dict[str, Any]:
        """What building an ESX image at target_version (an ESX build such as
        9.1.2.0.25946735) needs. From SDDC Manager: each image-based cluster's hosts with
        their installed ESX and its image compliance (once SDDC Manager computed it), the
        cluster images in SDDC Manager and in vCenter's image library with whether each is at
        the target, SDDC Manager's own depot sync state (`sddc_depot_sync`, not vLCM's) and
        failed UMDS sync tasks. From vCenter, which SDDC Manager cannot read: each cluster's
        desired image (base image, vendor add-on, components, hardware support, solutions),
        whether the target base image is in the vLCM depot, which versions the depot holds of
        each add-on and component, open image drafts, vLCM's online depots (`vlcm_depots`) and
        its scheduled depot sync (`vlcm_sync_schedule`; vCenter exposes no last sync time).
        vLCM only sees new depot content after its own sync: esx_vlcm_sync. `esx_bundles` is SDDC Manager's ESX (HOST) bundle of the target with its
        download status: until it is SUCCESSFUL no depot sync brings the target into vCenter's
        depot. Failed reads are listed in `errors`."""
        s = get_sddc()
        errors: list[str] = []
        out: dict[str, Any] = {
            "target_version": target_version,
            "vcenter": None,
            "clusters": [],
            "sddc_images": [],
            "library_images": [],
            "esx_bundles": [],
            "sddc_depot_sync": None,
            "umds_sync_failures": [],
            "target_in_depot": None,
            "depot_base_images": [],
            "vlcm_depots": [],
            "vlcm_sync_schedule": None,
            "errors": errors,
        }
        try:
            out["sddc_images"] = [
                {
                    "id": p.get("personalityId"),
                    "name": p.get("personalityName"),
                    "esx_version": _esx(_sddc_image(p.get("softwareInfo"))),
                }
                for p in await s.elements("/personalities")
            ]
            for i in out["sddc_images"]:
                i["at_target"] = i["esx_version"] == target_version
        except READ_ERRORS as e:
            errors.append(f"SDDC Manager images: {e}")
        try:
            out["esx_bundles"] = _esx_bundles(await s.bundles(), target_version)
        except READ_ERRORS as e:
            errors.append(f"SDDC Manager bundles: {e}")
        try:
            out["sddc_depot_sync"] = await s.get("/system/settings/depot/depot-sync-info")
        except READ_ERRORS as e:
            errors.append(f"SDDC Manager depot sync info: {e}")
        try:
            out["umds_sync_failures"] = [
                {
                    "id": t.get("id"),
                    "name": t.get("name"),
                    "status": t.get("status"),
                    "created": t.get("creationTimestamp"),
                    "errors": [_msg((e or {}).get("message")) for e in t.get("errors") or []][:3],
                }
                for t in await s.tasks()
                if _umds_task(t) and "FAIL" in str(t.get("status") or "").upper()
            ][:5]
            if out["umds_sync_failures"]:
                out["umds_sync_note"] = UMDS_PARTIAL
        except READ_ERRORS as e:
            errors.append(f"SDDC Manager tasks: {e}")
        try:
            vc, refusal = await domain_vcenter(s, domain_id)
            if refusal:
                raise ValueError(refusal)
            out["vcenter"] = {"id": vc.get("id"), "fqdn": vc["fqdn"], "version": vc.get("version")}
            clusters = [
                c
                for c in guards.sddc_in_domain(await s.elements("/clusters"), domain_id)
                if c.get("isImageBased") is True
            ]
            hosts = {h.get("id"): h for h in await s.elements("/hosts")}
        except READ_ERRORS as e:
            errors.append(f"SDDC Manager domain: {e}")
            return out
        try:
            out["library_images"] = await repository_images(str(vc.get("id")))
            for i in out["library_images"]:
                i["at_target"] = i["base_image"] == target_version
        except READ_ERRORS as e:
            errors.append(f"vCenter image library (through SDDC Manager): {e}")
        for c in clusters:
            members = [
                hosts.get(h.get("id")) or {"fqdn": h.get("id")} for h in c.get("hosts") or []
            ]
            row: dict[str, Any] = {
                "id": c.get("id"),
                "name": c.get("name"),
                "hosts": {str(h.get("fqdn")): h.get("esxiVersion") for h in members},
            }
            out["clusters"].append(row)
            try:
                comp = await s.get(f"/clusters/{c.get('id')}/image-compliance") or {}
                row["compliance"] = {
                    "status": comp.get("status"),
                    "image": (comp.get("clusterImage") or {}).get("name"),
                    "not_compliant": [
                        f"{d.get('componentType')} {d.get('componentName') or d.get('entityName')}: "
                        f"{d.get('componentCurrentVersion')} -> {d.get('componentTargetVersion')}"
                        for d in comp.get("imageComplianceDetails") or []
                        if d.get("complianceStatus") not in (None, "COMPLIANT")
                    ][:10],
                    "checked": comp.get("timestamp"),
                }
            except SddcError as e:
                if e.status == 404:
                    row["compliance"] = {"status": "NOT_COMPUTED"}
                else:
                    errors.append(f"cluster {c.get('name')} image compliance: {e}")
            except READ_ERRORS as e:
                errors.append(f"cluster {c.get('name')} image compliance: {e}")

        # vCenter only: SDDC Manager has no read of a cluster's desired image, the vLCM depot
        # contents or drafts. (Its /upgradables/domains/{id}/clusters has no softwareInfo.)
        try:
            v = get_vcenter(vc["fqdn"])
            bases = await base_images(v)
            out["target_in_depot"] = target_version in bases
            out["depot_base_images"] = sorted(bases, reverse=True)[:5]
            add_ons = _depot_versions(await v.get(f"{DEPOT}/add-ons"))
            components = _depot_versions(await v.get(f"{DEPOT}/components"))
            moids = {
                str(c.get("name")): str(c.get("cluster"))
                for c in await v.get("/api/vcenter/cluster") or []
            }
        except READ_ERRORS as e:
            errors.append(f"vCenter depot: {e}")
            return out
        try:
            out["vlcm_depots"] = _online_depots(await v.get(f"{DEPOTS}/online"))
            out["vlcm_sync_schedule"] = await v.get(f"{DEPOTS}/sync-schedule")
        except READ_ERRORS as e:
            errors.append(f"vCenter vLCM depots: {e}")
        for row in out["clusters"]:
            moid = moids.get(str(row["name"]))
            if not moid:
                errors.append(f"cluster {row['name']}: not found in vCenter")
                continue
            row["vcenter_cluster"] = moid
            try:
                img = _image(await v.get(_software_path(moid)) or {})
                row["image"] = img
                row["at_target"] = img["base_image"] == target_version
                if img["add_on"]:
                    row["add_on_in_depot"] = add_ons.get(str(img["add_on"]["name"]), [])
                row["components_in_depot"] = {n: components.get(n, []) for n in img["components"]}
                row["drafts"] = [_brief_draft(k, d) for k, d in (await drafts(v, moid)).items()]
            except READ_ERRORS as e:
                errors.append(f"cluster {row['name']} image: {e}")
        return out

    # ---- depot sync -------------------------------------------------------------------

    @mcp.tool
    async def esx_depot_sync(
        domain_id: str, ctx: Context, target_version: str | None = None
    ) -> str | InputRequiredResult:
        """Run SDDC Manager's UMDS sync of its ESX (host bundle) depot after the user
        approves, the depot vCenter's vSphere Lifecycle Manager reads base images from. The
        ESX (HOST) bundle of the target is downloaded with sddc_download first. With
        target_version, refused when it is already in vCenter's depot or while its ESX bundle
        is not downloaded. Returns the SDDC task id: follow it with sddc_wait, then
        esx_vlcm_sync (vLCM does not reload its depots on its own until its daily sync), then
        esx_image_status. A UMDS sync that ends FAILED can still have updated the patch store:
        a VVS (compatibility data) 404 alone does not stop the ESX metadata download, so run
        esx_vlcm_sync and esx_image_status before deciding the target is missing."""
        s = get_sddc()
        try:
            refusal = guards.sddc_nothing_running(await s.tasks(), await s.upgrades())
            if refusal:
                return refusal
            vc, refusal = await domain_vcenter(s, domain_id)
            if refusal:
                return refusal
            if target_version and target_version in await base_images(get_vcenter(vc["fqdn"])):
                return (
                    f"Refused: ESX {target_version} is already in vCenter's depot. "
                    "No sync is needed."
                )
            if target_version:
                refusal = _bundle_refusal(
                    _esx_bundles(await s.bundles(), target_version), target_version
                )
                if refusal:
                    return refusal
            sync = await s.get("/system/settings/depot/depot-sync-info") or {}
            stop = await _confirm(
                ctx,
                "Depot sync",
                "Approve an SDDC Manager UMDS sync of the ESX host bundle depot?\n"
                f"Domain: {vc['domain_name']} (vCenter {vc['fqdn']})\n"
                + (f"Looking for ESX {target_version}.\n" if target_version else "")
                + f"Last depot sync: {sync.get('syncStatus')} at "
                f"{sync.get('lastSyncCompletionTimestamp')}\n"
                "The sync only updates the depot. No cluster image or host changes.",
            )
            if stop is not None:
                return stop
        except READ_ERRORS as e:
            return f"Depot sync not started, a check failed: {e}"
        try:
            resp = await s.patch("/system/host-bundle-depot", {"action": "SYNC"})
        except (SddcError, httpx.HTTPError) as e:
            if isinstance(e, SddcError) and e.status == 409:
                return f"SDDC Manager refused the sync, one is already running: {e}"
            if isinstance(e, SddcError) and e.status is not None and 400 <= e.status < 500:
                return f"SDDC Manager rejected the depot sync: {e}"
            return (
                f"The depot sync request failed after it was sent ({type(e).__name__}: {e}). "
                "It may have started. Check esx_image_status."
            )
        return (
            _started("UMDS depot sync", resp)
            + " Then run esx_vlcm_sync, whatever the status, and esx_image_status."
        )

    # ---- build ------------------------------------------------------------------------

    async def run_task(v: VcenterClient, task_id: str) -> dict[str, Any]:
        """Poll a vCenter task inline until it ends; a timeout reads as status TIMEOUT."""
        for _ in range(validate_max_polls):
            task = await v.get(f"{TASKS}/{task_id}") or {}
            if str(task.get("status") or "") not in TASK_RUNNING:
                return task
            await asyncio.sleep(poll_interval)
        return {"status": "TIMEOUT"}

    @mcp.tool
    async def esx_vlcm_sync(
        domain_id: str, ctx: Context, target_version: str | None = None
    ) -> str | InputRequiredResult:
        """Sync vCenter's vSphere Lifecycle Manager depots after the user approves (the vSphere
        Client's Lifecycle Manager > Actions > Sync Updates), so vLCM sees content that landed
        in its depots since its last sync, such as a base image esx_depot_sync brought into
        SDDC Manager's patch store. Waits for the vCenter task, then returns its status and
        messages, whether target_version (if given) is now in the depot and the newest base
        images there. Changes no cluster image or host."""
        try:
            vc, refusal = await domain_vcenter(get_sddc(), domain_id)
            if refusal:
                return refusal
            v = get_vcenter(vc["fqdn"])
            before = await base_images(v)
            depots = _online_depots(await v.get(f"{DEPOTS}/online"))
            enabled = [str(d["location"]) for d in depots if d["enabled"] is True]
            stop = await _confirm(
                ctx,
                "vLCM depot sync",
                f"Approve a vSphere Lifecycle Manager depot sync on vCenter {vc['fqdn']} "
                f"(domain {vc['domain_name']})?\n"
                + (
                    f"ESX {target_version} is "
                    + ("already" if target_version in before else "not")
                    + " in vLCM's depot.\n"
                    if target_version
                    else ""
                )
                + f"Enabled online depots: {', '.join(enabled) or 'none'}\n"
                "The sync only reloads depot content. No cluster image or host changes.",
            )
            if stop is not None:
                return stop
        except READ_ERRORS as e:
            return f"vLCM depot sync not started, a check failed: {e}"
        try:
            task_id = str(await v.post(DEPOTS, {}, action="sync", **TASK))
        except (BackupError, httpx.HTTPError) as e:
            return f"vCenter rejected the vLCM depot sync, or the request failed: {e}"
        try:
            task = await run_task(v, task_id)
            bases = await base_images(v)
        except (BackupError, httpx.HTTPError) as e:
            return (
                f"vLCM depot sync started (vCenter task {task_id}), but reading its result "
                f"failed: {e}. Check esx_image_status."
            )
        status = str(task.get("status") or "")
        notes = _task_messages(task)
        newest = ", ".join(sorted(bases, reverse=True)[:5]) or "nothing"
        lines = [
            f"vLCM depot sync (vCenter task {task_id}) "
            + (
                "did not finish in time; it may still be running."
                if status == "TIMEOUT"
                else f"finished {status or 'without status'}."
            ),
            f"Started {task.get('start_time')}, ended {task.get('end_time')}.",
        ]
        if notes["errors"]:
            lines.append(f"Errors: {notes['errors']}")
        if notes["warnings"]:
            lines.append(f"Warnings: {notes['warnings']}")
        lines.append(f"Newest base images in vLCM's depot: {newest}.")
        if target_version:
            lines.append(
                f"target_in_depot: true. ESX {target_version} is in vLCM's depot."
                if target_version in bases
                else f"target_in_depot: false. ESX {target_version} is still not in vLCM's "
                "depot: check that its ESX (HOST) bundle is downloaded and esx_depot_sync "
                "brought it into SDDC Manager's patch store, and that the depots above serve it."
            )
        return "\n".join(lines)

    @mcp.tool
    async def esx_image_build(
        domain_id: str,
        cluster_id: str,
        target_version: str,
        ctx: Context,
        add_on: dict[str, str] | None = None,
        components: dict[str, str] | None = None,
        accept_warnings: bool = False,
    ) -> str | InputRequiredResult:
        """Change one cluster's vSphere Lifecycle Manager image to ESX target_version after the
        user approves: create a draft from the current image, set the base image, keep the
        add-on, components and solutions unless the user names new ones (add_on
        {"name", "version"}, components {name: version}), validate, and commit only if the
        validation has no errors (and no warnings unless accept_warnings). A failed draft is
        deleted. Does not remediate: the hosts stay as they are until sddc_upgrade_esx.
        Follow the commit with esx_image_wait, then esx_image_import."""
        s = get_sddc()
        try:
            refusal = guards.sddc_nothing_running(await s.tasks(), await s.upgrades())
            if refusal:
                return refusal
            vc, v, cluster, moid, refusal = await locate(domain_id, cluster_id)
            if refusal or v is None:
                return refusal or "Refused: no vCenter."
            name = cluster.get("name")
            if cluster.get("status") != "ACTIVE":
                return f"Refused: cluster {name} is {cluster.get('status')}, not ACTIVE."
            img = _image(await v.get(_software_path(moid)) or {})
            if img["base_image"] == target_version:
                return f"Refused: the image of cluster {name} already has ESX {target_version}."
            bases = await base_images(v)
            if target_version not in bases:
                return (
                    f"Refused: ESX {target_version} is not in vCenter's depot. Download the ESX "
                    "(HOST) bundle with sddc_download, then run esx_depot_sync. Depot has: "
                    f"{', '.join(sorted(bases, reverse=True)[:5]) or 'nothing'}."
                )
            open_drafts = await drafts(v, moid)
            if open_drafts:
                listed = "; ".join(_brief_draft(k, d) for k, d in open_drafts.items())
                return (
                    f"Refused: cluster {name} has an open image draft: {listed}. The user "
                    "commits or discards it in vCenter first."
                )
            if add_on:
                if not add_on.get("name") or not add_on.get("version"):
                    return "Refused: add_on needs both name and version."
                held = _depot_versions(await v.get(f"{DEPOT}/add-ons")).get(add_on["name"], [])
                if add_on["version"] not in held:
                    return (
                        f"Refused: the depot has no add-on {add_on['name']} {add_on['version']}. "
                        f"Versions there: {', '.join(held) or 'none'}."
                    )
            if components:
                held_c = _depot_versions(await v.get(f"{DEPOT}/components"))
                missing = [
                    f"{n} {ver}" for n, ver in components.items() if ver not in held_c.get(n, [])
                ]
                if missing:
                    return (
                        f"Refused: the depot does not have these components: {', '.join(missing)}."
                    )
            kept_add_on = img["add_on"]
            new_add_on = add_on or kept_add_on
            new_components = {**img["components"], **(components or {})}
            stop = await _confirm(
                ctx,
                "ESX image build",
                f"Approve a new ESX image for cluster {name} (id {cluster_id}, vCenter "
                f"{vc['fqdn']} {moid}) in domain {vc['domain_name']}?\n"
                f"Base image: {img['base_image']} -> {target_version}\n"
                f"Vendor add-on: "
                + (f"{new_add_on['name']} {new_add_on['version']}" if new_add_on else "none")
                + (" (changed)" if add_on else " (kept)")
                + "\nComponents: "
                + (", ".join(f"{k} {x}" for k, x in new_components.items()) or "none")
                + (" (changed)" if components else " (kept)")
                + f"\nSolutions (kept): {', '.join(img['solutions']) or 'none'}\n"
                f"Hardware support (kept): {', '.join(img['hardware_support']) or 'none'}\n"
                "The draft is validated and committed only if the validation passes. The commit "
                "changes the cluster's desired image: every host is then NON-COMPLIANT until "
                "sddc_upgrade_esx remediates the cluster. Nothing is remediated now.",
            )
            if stop is not None:
                return stop
        except READ_ERRORS as e:
            return f"ESX image build not started, a check failed: {e}"

        draft: str | None = None
        try:
            draft = str(await v.post(_drafts_path(moid), {}))
            path = f"{_drafts_path(moid)}/{draft}"
            await v.put(f"{path}/software/base-image", {"version": target_version})
            if add_on:
                await v.put(
                    f"{path}/software/add-on",
                    {"name": add_on["name"], "version": add_on["version"]},
                )
            if components:
                await v.patch(f"{path}/software/components", {"components_to_set": components})
            task = await run_task(v, str(await v.post(path, {}, action="validate", **TASK)))
            status = str(task.get("status") or "")
            notes = _task_messages(task)
            if (
                status != "SUCCEEDED"
                or notes["errors"]
                or (notes["warnings"] and not accept_warnings)
            ):
                await v.delete(path)
                draft = None
                reason = (
                    "the validation did not finish in time"
                    if status == "TIMEOUT"
                    else f"the validation ended {status} with {len(notes['errors'])} errors and "
                    f"{len(notes['warnings'])} warnings"
                )
                return (
                    f"ESX image not committed: {reason}. The draft was deleted; the cluster "
                    f"image is unchanged.\nErrors: {notes['errors']}\nWarnings: {notes['warnings']}\n"
                    + (
                        "If the user accepts every warning, run esx_image_build again with "
                        "accept_warnings."
                        if notes["warnings"] and not notes["errors"] and status == "SUCCEEDED"
                        else "An add-on or component without a version for the target is for "
                        "the user to choose; never pick one."
                    )
                )
        except (BackupError, httpx.HTTPError) as e:
            cleanup = ""
            if draft is not None:
                try:
                    await v.delete(f"{_drafts_path(moid)}/{draft}")
                    cleanup = " The draft was deleted; the cluster image is unchanged."
                except (BackupError, httpx.HTTPError):
                    cleanup = f" Draft {draft} could not be deleted; discard it in vCenter."
            return f"ESX image build failed before the commit: {e}.{cleanup}"
        try:
            commit = await v.post(
                path,
                {"message": f"ESX {target_version} for the VCF upgrade"},
                action="commit",
                **TASK,
            )
        except (BackupError, httpx.HTTPError) as e:
            return (
                f"The commit of draft {draft} failed ({e}). It may have been committed. Check "
                "esx_image_status before anything else."
            )
        return (
            f"Validation passed ({len(notes['warnings'])} warnings accepted: {notes['warnings']}). "
            f"Commit of cluster {name}'s image to ESX {target_version} started. vCenter task "
            f"id: {commit}. Use esx_image_wait with domain_id {domain_id} and task_id {commit}, "
            "then esx_image_import."
        )

    # ---- wait -------------------------------------------------------------------------

    @mcp.tool(task=TaskConfig(mode="optional", poll_interval=timedelta(seconds=30)))
    async def esx_image_wait(
        domain_id: str,
        task_id: str,
        progress: Progress = Progress(),  # noqa: B008
    ) -> dict[str, Any]:
        """Poll the vCenter commit task of esx_image_build until it ends; return SUCCEEDED,
        FAILED or UNKNOWN with its error, warning and info messages. Not for SDDC Manager
        tasks: use sddc_wait."""
        key = {"task_id": task_id}
        try:
            vc, refusal = await domain_vcenter(get_sddc(), domain_id)
        except READ_ERRORS as e:
            return {**key, "status": "UNKNOWN", "error": str(e)}
        if refusal:
            return {**key, "status": "UNKNOWN", "error": refusal}
        v = get_vcenter(vc["fqdn"])
        failures = 0
        while True:
            try:
                task = await v.get(f"{TASKS}/{task_id}") or {}
                failures = 0
            except (BackupError, httpx.TransportError) as e:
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
                        "error": f"gave up after {failures} errors: {e}",
                    }
                await asyncio.sleep(poll_interval)
                continue
            status = str(task.get("status") or "")
            if status in TASK_RUNNING:
                pct = (task.get("progress") or {}).get("completed")
                await progress.set_message(
                    f"{task.get('operation') or 'task'}: {status}"
                    + (f" ({pct}%)" if pct is not None else "")
                )
                await asyncio.sleep(poll_interval)
                continue
            result = task.get("result")
            return {
                **key,
                "status": status if status in {"SUCCEEDED", "FAILED"} else "UNKNOWN",
                "operation": f"{task.get('service')}.{task.get('operation')}",
                **_task_messages(task),
                **({"result": result} if isinstance(result, str | int) else {}),
                "summary": f"vCenter task {task_id} finished {status or 'without status'}.",
            }

    # ---- import -----------------------------------------------------------------------

    @mcp.tool
    async def esx_image_import(
        domain_id: str,
        name: str,
        ctx: Context,
        cluster_id: str | None = None,
        vcenter_image_id: str | None = None,
        expected_version: str | None = None,
    ) -> str | InputRequiredResult:
        """Import an ESX image into SDDC Manager as a cluster image called name, after the
        user approves: either the current image of one cluster (cluster_id, the SDDC Manager
        cluster id) or an image of vCenter's image library (vcenter_image_id, from
        esx_image_status `library_images`). With expected_version, refused unless the image
        has that ESX version. SDDC Manager only. Returns the SDDC task id: follow it with
        sddc_wait, then sddc_upgrade_options lists the image for sddc_upgrade_esx."""
        s = get_sddc()
        try:
            if bool(cluster_id) == bool(vcenter_image_id):
                return "Refused: give exactly one of cluster_id and vcenter_image_id."
            if not name.strip():
                return "Refused: give the image a name."
            refusal = guards.sddc_nothing_running(await s.tasks(), await s.upgrades())
            if refusal:
                return refusal
            source: dict[str, Any]
            if cluster_id:
                # SDDC Manager has no read of a cluster's desired image: vCenter has it.
                vc, v, cluster, moid, refusal = await locate(domain_id, cluster_id)
                if refusal or v is None:
                    return refusal or "Refused: no vCenter."
                img = _image(await v.get(_software_path(moid)) or {})
                what = f"the image of cluster {cluster.get('name')}"
                # Exactly one source: SDDC Manager rejects clusterId with clusterMorId as
                # ambiguous (PERSONALITY_UPLOAD_SPEC_INVALID_DATA).
                source = {"vCenterId": vc.get("id"), "clusterId": cluster_id}
            else:
                vc, refusal = await domain_vcenter(s, domain_id)
                if refusal:
                    return refusal
                library = await repository_images(str(vc.get("id")))
                found = next(
                    (i for i in library if i["vcenter_image_id"] == vcenter_image_id), None
                )
                if found is None:
                    return (
                        f"Refused: vCenter {vc['fqdn']}'s image library has no image "
                        f"{vcenter_image_id!r}. Images there: "
                        f"{', '.join(f'{i["name"]} ({i["vcenter_image_id"]})' for i in library) or 'none'}."
                    )
                img = found
                what = f"library image {found['name']}"
                source = {"vCenterId": vc.get("id"), "vCenterImageId": vcenter_image_id}
            if expected_version and img["base_image"] != expected_version:
                return f"Refused: {what} has ESX {_esx(img)}, not {expected_version}." + (
                    " Build it first with esx_image_build." if cluster_id else ""
                )
            images = await s.elements("/personalities")
            if any(p.get("personalityName") == name for p in images):
                return f"Refused: SDDC Manager already has a cluster image named {name!r}."
            same = [
                str(p.get("personalityName"))
                for p in images
                if _esx(_sddc_image(p.get("softwareInfo"))) == img["base_image"]
            ]
            stop = await _confirm(
                ctx,
                "ESX image import",
                f"Approve importing {what} (vCenter {vc['fqdn']}) into SDDC Manager as "
                f"{name!r}?\nESX: {_esx(img)}\nVendor add-on: "
                + (
                    f"{img['add_on']['name']} {img['add_on']['version']}"
                    if img["add_on"]
                    else "none"
                )
                + "\nComponents: "
                + (", ".join(f"{k} {x}" for k, x in img["components"].items()) or "none")
                + "\n"
                + (
                    f"SDDC Manager already has images with this ESX version: {', '.join(same)}\n"
                    if same
                    else ""
                )
                + "Only SDDC Manager's image list changes. No host or cluster changes.",
            )
            if stop is not None:
                return stop
        except READ_ERRORS as e:
            return f"ESX image import not started, a check failed: {e}"
        body = {"name": name, "uploadMode": "REFERRED", "uploadSpecReferredMode": source}
        try:
            resp = await s.post("/personalities", body)
        except (SddcError, httpx.HTTPError) as e:
            if isinstance(e, SddcError) and e.status is not None and 400 <= e.status < 500:
                return f"SDDC Manager rejected the image import: {e}"
            return (
                f"The image import request failed after it was sent ({type(e).__name__}: {e}). "
                "It may have started. Check sddc_upgrade_options; do not send it again."
            )
        return _started(f"Import of cluster image {name!r}", resp)
