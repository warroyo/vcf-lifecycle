"""Avi Load Balancer tools: reads, approval-gated backup, precheck and upgrade, and a wait task.

The image is uploaded by the user. Nothing here uploads, deletes or rolls back. Warnings are
skipped only when the user accepted each one by code.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import Any, Literal

import httpx
from fastmcp import Context, FastMCP
from fastmcp.dependencies import Progress
from fastmcp.utilities.tasks import TaskConfig
from mcp.types import InputRequiredResult

from . import avi_backup as bundle
from . import guards
from .approval import approval
from .client import AviClient, AviError, FleetError, SddcClient, SddcError

Scope = Literal["system", "controller", "service_engines"]
IMPACT = {
    "system": "the controllers AND ALL Service Engine groups and can interrupt traffic",
    "controller": "the controllers ONLY; Service Engine groups stay on their version",
    "service_engines": "ONLY the Service Engine groups listed here and can interrupt traffic",
}

NOT_ALL_TENANTS = (
    "the Avi user is not a superuser, so Service Engine groups in other tenants may be hidden."
)

READ_ERRORS = (AviError, SddcError, FleetError, httpx.HTTPError, ValueError)


def _tenant(row: dict[str, Any], tenants: dict[str, str]) -> str:
    uuid = str(row.get("tenant_ref") or "").rsplit("/", 1)[-1].split("#")[0]
    return tenants.get(uuid, uuid)


def _node(row: dict[str, Any], tenants: dict[str, str]) -> dict[str, Any]:
    state = row.get("state") or {}
    return {
        "name": row.get("name"),
        "uuid": row.get("uuid"),
        "tenant": _tenant(row, tenants),
        "cloud": str(row.get("obj_cloud_ref") or "").rsplit("/", 1)[-1] or None,
        "type": row.get("node_type"),
        "version": row.get("version"),
        "patch_version": row.get("patch_version"),
        "operation": row.get("upgrade_ops"),
        "state": state.get("state"),
        "reason": state.get("reason"),
        "tasks": f"{row.get('tasks_completed')}/{row.get('total_tasks')}",
    }


def _checks(rows: list[dict[str, Any]], tenants: dict[str, str]) -> list[dict[str, Any]]:
    """Checks of these rows that did not succeed; the same finding on many nodes is one entry."""
    out: dict[tuple[str, ...], dict[str, Any]] = {}
    for r, c in guards.avi_not_passed(rows):
        details = (c.get("error_details") or []) + (c.get("details") or [])
        item = {
            "state": c.get("state"),
            "code": c.get("check_code"),
            "description": str(c.get("description") or "")[:300],
            "details": "; ".join(str(d) for d in details)[:300],
        }
        key = tuple(str(v) for v in item.values())
        found = out.setdefault(key, {**item, "nodes": []})
        found["nodes"].append(f"{guards.avi_label(r)} in tenant {_tenant(r, tenants)}")
    return list(out.values())


def _groups(rows: list[dict[str, Any]], tenants: dict[str, str]) -> str:
    return "".join(
        f"\n- {guards.avi_label(r)} in tenant {_tenant(r, tenants)} at {r.get('version')}"
        for r in rows
        if r.get("node_type") == guards.AVI_SE_GROUP
    )


def register_avi(
    mcp: FastMCP,
    get_client: Callable[[], AviClient],
    get_sddc: Callable[[], SddcClient],
    fleet_tasks: Callable[[], Awaitable[list[dict[str, Any]]]],
    poll_interval: float = 30.0,
    max_poll_failures: int = 120,
    max_unchanged_polls: int = 20,
    max_polls: int = 720,
    export_timeout: float = 900.0,
) -> None:
    # ---- read tools -------------------------------------------------------------------

    @mcp.tool
    async def avi_status() -> dict[str, Any]:
        """Avi controller cluster health, the version and upgrade state of the controller and
        each Service Engine group in every tenant, and the last precheck with the checks that did not pass."""
        c = get_client()
        runtime = await c.cluster_runtime()
        rows = await c.upgrade_status()
        ctrl = guards.avi_controller(rows)
        problem = guards.avi_unhealthy(runtime)
        return {
            "healthy": problem is None,
            "problem": problem,
            "all_tenants_visible": c.sees_all_tenants,
            "cluster_state": (runtime.get("cluster_state") or {}).get("state"),
            "nodes": [
                {k: n.get(k) for k in ("name", "role", "state")}
                for n in runtime.get("node_states") or []
            ],
            "upgrade_status": [_node(r, c.tenants) for r in rows],
            "precheck": {
                "state": guards.avi_precheck_state(ctrl),
                "image_ref": ((ctrl or {}).get("upgrade_readiness") or {}).get("image_ref"),
                "not_passed": _checks(rows, c.tenants),
            },
        }

    @mcp.tool
    async def avi_images() -> list[dict[str, Any]]:
        """Images on the Avi controller: uuid, name, type and upload state."""
        return [
            {
                "uuid": i.get("uuid"),
                "name": i.get("name"),
                "type": i.get("type"),
                "upload_state": (i.get("img_state") or {}).get("state"),
            }
            for i in await get_client().images()
        ]

    # ---- write tools ------------------------------------------------------------------

    @mcp.tool
    async def avi_backup(ctx: Context) -> str | InputRequiredResult:
        """Back up the whole Avi configuration to this machine after the user approves, and
        verify the file. The passphrase is stored in a separate file and is never returned."""
        c = get_client()

        async def counts() -> dict[str, int]:
            return {k: await c.count(p) for k, p in bundle.COUNTED.items()}

        try:
            rows = await c.upgrade_status()
            if not c.sees_all_tenants:
                return f"Refused: {NOT_ALL_TENANTS}"
            refusal = guards.avi_nothing_running(rows) or guards.avi_unhealthy(
                await c.cluster_runtime()
            )
            if refusal:
                return f"Refused: {refusal.removeprefix('Refused: ')}"
            version = str((guards.avi_controller(rows) or {}).get("version") or "")
            if not version:
                return "Refused: the Avi controller did not report its version."
            cfg = c.settings
            path, secret = bundle.paths(cfg.backup_dir, cfg.passphrase_dir, cfg.host, version)
            decision = await approval(
                ctx,
                f"Approve Avi backup?\nController: {cfg.host}\nVersion: {version}\n"
                "Exports the configuration of every tenant, with keys and credentials encrypted.\n"
                f"Bundle folder: {path.parent}\nPassphrase folder: {secret.parent}",
            )
            if isinstance(decision, InputRequiredResult):
                return decision
            if decision != "accept":
                return (
                    f"Avi backup not started: approval was not given ({decision}). "
                    "Nothing was sent."
                )
            before = await counts()
            bundle.make_dir(path.parent)
            bundle.make_dir(secret.parent)
            # Stored first: a bundle without its passphrase cannot be restored.
            passphrase = bundle.new_passphrase()
            bundle.write_private(secret, passphrase)
        except (*READ_ERRORS, OSError, KeyError, TypeError) as e:
            return f"Avi backup not started, a check failed: {type(e).__name__}: {e}"

        try:
            resp = await c.post(
                "/api/configuration/export?full_system=true",
                {"passphrase": passphrase, "bundle_mode": True},
                timeout=export_timeout,
            )
        except (AviError, httpx.HTTPError, ValueError) as e:
            secret.unlink(missing_ok=True)
            # An Avi error body can echo the request, so it is not shown.
            text = f"HTTP {e.status}" if isinstance(e, AviError) else type(e).__name__
            return f"Avi backup FAILED, the export failed: {text}"
        link = bundle.download_path(resp)
        if link is None:
            secret.unlink(missing_ok=True)
            return "Avi backup FAILED: the export returned no download link for a bundle."

        partial = path.with_name(path.name + ".partial")
        try:
            with os.fdopen(bundle.create_private(partial), "wb") as f:
                await c.download(link, f, export_timeout)
                f.flush()
                os.fsync(f.fileno())
            partial.rename(path)
        except (AviError, httpx.HTTPError, ValueError, OSError) as e:
            # A retry makes a new export with a new passphrase, so this one matches nothing.
            secret.unlink(missing_ok=True)
            return (
                f"Avi backup FAILED, the download failed: {type(e).__name__}: {e}\n"
                "The passphrase file was removed. Run avi_backup again."
            )
        finally:
            partial.unlink(missing_ok=True)

        try:
            digest = await asyncio.to_thread(bundle.sha256, path)
            bundle.write_private(path.with_name(path.name + ".sha256"), f"{digest}  {path.name}\n")
            after = await counts()
            found, problems = await asyncio.to_thread(
                bundle.verify, path, passphrase, version, before, after
            )
        except (AviError, httpx.HTTPError, ValueError, OSError, KeyError, TypeError) as e:
            digest = "unknown"
            found, problems = {}, [f"verification stopped: {type(e).__name__}: {e}"]
        lines = [
            "Avi backup VERIFIED." if not problems else "Avi backup NOT VERIFIED. Do not upgrade.",
            *(f"- {p}" for p in problems),
            f"Bundle: {path}",
            f"sha256: {digest}",
            f"Passphrase file: {secret}",
            f"Version: {version}",
            "Objects: " + (", ".join(f"{k} {n}" for k, n in found.items()) or "not read"),
        ]
        return "\n".join(lines)

    async def _gated(
        ctx: Context,
        operation: str,
        image_uuid: str,
        target_version: str,
        scope: str,
        se_group_uuids: list[str] | None,
        accept_warnings: list[str] | None = None,
    ) -> str | InputRequiredResult:
        c, s = get_client(), get_sddc()
        try:
            refusal = guards.sddc_nothing_running(
                await s.tasks(), await s.upgrades()
            ) or guards.no_active_task(await fleet_tasks())
            if refusal:
                return refusal
            rows = await c.upgrade_status()
            if scope != "controller" and not c.sees_all_tenants:
                return f"Refused: {NOT_ALL_TENANTS}"
            ctrl = guards.avi_controller(rows)
            if ctrl is None:
                return "Refused: the Avi controller did not report its upgrade status."
            refusal = guards.avi_nothing_running(rows) or guards.avi_unhealthy(
                await c.cluster_runtime()
            )
            if refusal:
                return f"Refused: {refusal.removeprefix('Refused: ')}"
            release = await s.get("/releases")
            bom = next(
                (
                    {b.get("name"): b.get("version") for b in r.get("bom") or []}
                    for r in release.get("elements") or []
                    if r.get("version") == target_version
                ),
                {},
            )
            tag = guards.avi_image_tag(await s.get("/product-version-catalogs"), bom.get("NSX_ALB"))
            image, refusal = guards.avi_image(await c.images(), image_uuid, tag, target_version)
            if refusal:
                return refusal
            assert image is not None
            name = str(image.get("name"))
            if (
                scope != "service_engines"
                and operation == "upgrade"
                and guards.avi_tag(ctrl.get("version")) == tag
            ):
                return (
                    f"Refused: the Avi controller is already at {tag}. "
                    "Use scope service_engines for groups that are behind."
                )
            groups, refusal = guards.avi_targets(rows, scope, se_group_uuids, tag)
            if refusal:
                return refusal
            if operation == "upgrade":
                refusal = guards.avi_precheck_passed(
                    rows, scope, groups, image_uuid, accept_warnings or []
                )
                if refusal:
                    return refusal
                warning = (
                    f"This upgrades {IMPACT[scope]}.\nAccept only if you checked interoperability and "
                    "stored a configuration backup off the controller."
                )
            else:
                warning = "Runs pre-checks only (prechecks_only); no upgrade follows."
            since = guards.avi_changed(rows, scope, groups, operation)
            checked = guards.avi_checked_rows(rows, scope, groups)
            skip = _checks(checked, c.tenants) if operation == "upgrade" else []
            names = _groups(
                rows if scope == "system" else guards.avi_scope(rows, scope, groups), c.tenants
            )
            if skip:
                lines = [f"- {k['code']}: {k['details'] or k['description']}\n    on {', '.join(k['nodes'])}"
                    for k in skip]
                warning += (
                    "\nThese precheck warnings will be SKIPPED (skip_warnings), and so will any "
                    "new warning Avi raises when it starts:\n" + "\n".join(lines)
                )
            decision = await approval(
                ctx,
                f"Approve Avi {operation}?\nController: {c.settings.host}\n"
                f"Current version: {ctrl.get('version')}\nTarget image: {name} ({image_uuid})\n"
                f"VCF release: {target_version}\nScope: {scope}{names}\n{warning}",
            )
            if isinstance(decision, InputRequiredResult):
                return decision
            if decision != "accept":
                return (
                    f"Avi {operation} not started: approval was not given ({decision}). "
                    "Nothing was sent."
                )
        except READ_ERRORS as e:
            return f"Avi {operation} not started, a check failed: {type(e).__name__}: {e}"
        # Without "system" or groups Avi upgrades the controller only.
        body: dict[str, Any] = {"image_uuid": image_uuid}
        if scope == "system":
            body["system"] = True
        elif scope == "service_engines":
            body["se_group_uuids"] = groups
        if operation == "precheck":
            body["prechecks_only"] = True
        elif skip:
            body["skip_warnings"] = True
        try:
            resp = await c.post("/api/upgrade", body)
        except (AviError, httpx.HTTPError, ValueError) as e:
            if isinstance(e, AviError) and e.status is not None and 400 <= e.status < 500:
                return f"Avi rejected the {operation}: {e}"
            return (
                f"The Avi {operation} request failed after it was sent ({type(e).__name__}: {e}). "
                "It may have started. Check avi_status; do not send it again."
            )
        status = resp.get("status_code") if isinstance(resp, dict) else None
        return (
            f"Avi {operation} requested (response: {status or 'no status code'}). Follow it with "
            f"avi_wait(operation={operation!r}, image_name={name!r}, since={since!r}, "
            f"scope={scope!r}, se_group_uuids={groups or None!r})."
        )

    @mcp.tool
    async def avi_precheck(
        image_uuid: str,
        target_version: str,
        ctx: Context,
        scope: Scope = "system",
        se_group_uuids: list[str] | None = None,
    ) -> str | InputRequiredResult:
        """Run the Avi upgrade pre-checks for an uploaded image after the user approves.
        target_version is the VCF release. scope and se_group_uuids are those of the
        avi_upgrade that follows."""
        return await _gated(ctx, "precheck", image_uuid, target_version, scope, se_group_uuids)

    @mcp.tool
    async def avi_upgrade(
        image_uuid: str,
        target_version: str,
        ctx: Context,
        scope: Scope = "system",
        se_group_uuids: list[str] | None = None,
        accept_warnings: list[str] | None = None,
    ) -> str | InputRequiredResult:
        """Upgrade Avi to an uploaded image after the user approves. Needs an avi_precheck of
        the same image and scope without errors.

        scope: system (controllers and all Service Engine groups), controller (controllers
        only) or service_engines (groups only, once the controller is at the target).
        se_group_uuids: for service_engines, the groups to upgrade (uuids from avi_status);
        left out, every group that is behind.

        accept_warnings: check codes of precheck warnings the user has seen and explicitly
        accepted, for example ["SYSERR_MC_BACKUP_ERR"] once a backup is stored off the
        controller. Every warning must be listed, or the upgrade is refused."""
        return await _gated(
            ctx, "upgrade", image_uuid, target_version, scope, se_group_uuids, accept_warnings
        )

    # ---- long-running task ------------------------------------------------------------

    @mcp.tool(task=TaskConfig(mode="optional", poll_interval=timedelta(seconds=30)))
    async def avi_wait(
        operation: Literal["precheck", "upgrade"],
        image_name: str,
        since: str,
        scope: Scope = "system",
        se_group_uuids: list[str] | None = None,
        progress: Progress = Progress(),  # noqa: B008
    ) -> dict[str, Any]:
        """Poll an Avi precheck or upgrade until it ends; return SUCCEEDED, WARNING, FAILED or
        UNKNOWN. Use the arguments avi_precheck or avi_upgrade returned.

        Controller restarts are tolerated for about an hour. Results older than `since` are
        ignored. An upgrade succeeds only when everything in scope reports the image's version.
        """
        c = get_client()
        tag = guards.avi_tag(image_name)
        if scope == "service_engines" and not se_group_uuids:
            return {"status": "UNKNOWN", "error": "se_group_uuids is needed for service_engines"}
        failures = rejected = unchanged = 0
        for _ in range(max_polls):
            try:
                rows = await c.upgrade_status()
                failures = rejected = 0
                if scope != "controller" and not c.sees_all_tenants:
                    return {"status": "UNKNOWN", "error": NOT_ALL_TENANTS}
            except (AviError, httpx.HTTPError, ValueError) as e:
                # Repeated bad logins could lock the account, so stop early on those.
                rejected += isinstance(e, AviError) and e.status in {401, 403}
                failures += 1
                await progress.set_message(f"Avi unavailable ({failures}/{max_poll_failures})")
                if rejected >= 3 or failures >= max_poll_failures:
                    return {
                        "status": "UNKNOWN",
                        "error": f"gave up after {failures} consecutive errors: {e}",
                    }
                await asyncio.sleep(poll_interval)
                continue
            verdict = guards.avi_verdict(rows, operation, tag, since, scope, se_group_uuids)
            if verdict:
                out: dict[str, Any] = {
                    "status": verdict,
                    "nodes": [_node(r, c.tenants) for r in rows],
                }
                if operation == "precheck" or verdict != "SUCCEEDED":
                    out["checks_not_passed"] = _checks(
                        guards.avi_checked_rows(rows, scope, se_group_uuids), c.tenants
                    )
                await progress.set_message(f"Avi {operation}: {verdict}")
                return out
            unchanged = unchanged + 1 if guards.avi_changed(rows, scope, se_group_uuids, operation) == since else 0
            if unchanged >= max_unchanged_polls:
                return {
                    "status": "UNKNOWN",
                    "error": f"no new {operation} state since the request; check the Avi UI",
                    "nodes": [_node(r, c.tenants) for r in rows],
                }
            await progress.set_message(
                f"Avi {operation}: "
                + ", ".join(f"{n['name']} {n['state']} {n['tasks']}" for n in (_node(r, c.tenants) for r in rows))[
                    :300
                ]
            )
            await asyncio.sleep(poll_interval)
        return {"status": "UNKNOWN", "error": "still not finished; check the Avi UI"}
