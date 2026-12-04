"""FastMCP server: read tools, approval-gated write tools, and a polling task."""

from __future__ import annotations

import asyncio
import os
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
from fastmcp import Context, FastMCP
from fastmcp.dependencies import Progress
from fastmcp.skills.provider import SkillsDirectoryProvider
from fastmcp.utilities.tasks import TaskConfig
from fastmcp_tasks import TasksExtension
from mcp.types import InputRequiredResult

from . import guards
from .approval import approval
from .avi import register_avi
from .backup import register_backup
from .client import AviClient, FleetClient, FleetError, NsxClient, SddcClient, VcenterClient
from .config import AviSettings, BackupSettings, SddcSettings, Settings
from .esx_image import register_esx_image
from .sddc import register_sddc
from .sddc_components import register_sddc_components
from .supervisor import register_supervisor

INSTRUCTIONS = (
    "Drives VMware Cloud Foundation 9.1 upgrades one component at a time: VCF management components "
    "through the Fleet Lifecycle API, SDDC Manager, NSX, vCenter and ESX through the SDDC Manager "
    "API, and Avi through its controller API, and the vSphere Supervisor and the ESX image build through the vCenter API. vCenter and NSX backups go through their own APIs. The `vcf-upgrade` skill is the workflow: follow it. "
    "Write tools ask the user for approval and refuse unsafe requests."
)

SKILLS_DIR = Path(__file__).parent / "skills"
SKILL_FILE = SKILLS_DIR / "vcf-upgrade" / "SKILL.md"
HEALTHY = {"running", "ready", "healthy", "up", "true", "ok"}


def _skill_body() -> str:
    """SKILL.md without its front matter."""
    text = SKILL_FILE.read_text()
    if text.startswith("---"):
        text = text.split("---", 2)[2]
    return text.strip()


def _brief_task(t: dict[str, Any]) -> dict[str, Any]:
    return {k: t.get(k) for k in ("id", "name", "status", "createTime", "endTime")}


def _text(msg: Any) -> str:
    if isinstance(msg, dict):
        return str(msg.get("localizedMessage") or msg.get("defaultMessage") or "")
    return str(msg or "")


def _stage_messages(task: dict[str, Any], limit: int = 5) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for stage in task.get("stages", []) or []:
        for m in stage.get("messages", []) or []:
            out.append(
                {
                    "stage": str(stage.get("name")),
                    "stage_status": str(stage.get("status")),
                    "level": str(m.get("level")),
                    "message": _text(m.get("message"))[:300],
                }
            )
    return out[-limit:]


def _current_stage(task: dict[str, Any]) -> str:
    stages = task.get("stages", []) or []
    for s in stages:
        if not guards.is_terminal(s.get("status")):
            return _text(s.get("description")) or str(s.get("name"))
    if stages:
        return _text(stages[-1].get("description")) or str(stages[-1].get("name"))
    return "no stages yet"


PLAN_EXECUTION_SUFFIX = "_PLAN_EXECUTION"


def _is_plan_execution(task: dict[str, Any]) -> bool:
    return str(task.get("name") or "").upper().endswith(PLAN_EXECUTION_SUFFIX)


def _component_task_ids(plan_task: dict[str, Any], tasks: list[dict[str, Any]]) -> list[str]:
    """Ids of the component tasks a plan execution started.

    Fleet lists them in the plan task's `subTasks`, and each one names the plan task in its
    `parentTaskId`. `GET /tasks` lists component tasks but not plan executions.
    """
    plan_id = plan_task.get("id")
    ids: list[str] = []
    for sub in plan_task.get("subTasks") or []:
        sid = sub.get("id") if isinstance(sub, dict) else sub
        if isinstance(sid, str) and sid != plan_id and sid not in ids:
            ids.append(sid)
    for t in tasks:
        if t.get("parentTaskId") == plan_id and isinstance(t.get("id"), str) and t["id"] not in ids:
            ids.append(t["id"])
    return ids


def _task_id_from(resp: Any) -> str | None:
    if not isinstance(resp, dict):
        return None
    for key in ("taskId", "id"):
        if isinstance(resp.get(key), str):
            return resp[key]
    inner = resp.get("task")
    if isinstance(inner, dict) and isinstance(inner.get("id"), str):
        return inner["id"]
    return None


def build_server(
    client: FleetClient | None = None,
    poll_interval: float = 30.0,
    max_poll_failures: int = 15,
    sddc_client: SddcClient | None = None,
    sddc_poll_interval: float = 30.0,
    sddc_max_poll_failures: int = 240,
    avi_client: AviClient | None = None,
    avi_poll_interval: float = 30.0,
    avi_max_poll_failures: int = 120,
    backup_settings: BackupSettings | None = None,
    backup_poll_interval: float = 30.0,
    backup_max_poll_failures: int = 20,
    supervisor_poll_interval: float = 30.0,
    supervisor_max_poll_failures: int = 120,
    supervisor_stall_seconds: float = 7200.0,
    esx_poll_interval: float = 10.0,
    esx_max_poll_failures: int = 60,
) -> FastMCP:
    os.environ.setdefault("FASTMCP_DOCKET_EXECUTION_TTL", "PT24H")

    holder: dict[str, FleetClient] = {}
    if client is not None:
        holder["c"] = client

    def fleet() -> FleetClient:
        if "c" not in holder:
            holder["c"] = FleetClient(Settings.from_env())
        return holder["c"]

    sddc_holder: dict[str, SddcClient] = {}
    if sddc_client is not None:
        sddc_holder["c"] = sddc_client

    def sddc() -> SddcClient:
        if "c" not in sddc_holder:
            sddc_holder["c"] = SddcClient(SddcSettings.from_env())
        return sddc_holder["c"]

    avi_holder: dict[str, AviClient] = {}
    if avi_client is not None:
        avi_holder["c"] = avi_client

    def avi() -> AviClient:
        if "c" not in avi_holder:
            avi_holder["c"] = AviClient(AviSettings.from_env())
        return avi_holder["c"]

    backup_holder: dict[str, BackupSettings] = {}
    if backup_settings is not None:
        backup_holder["s"] = backup_settings

    def backup_cfg() -> BackupSettings:
        if "s" not in backup_holder:
            backup_holder["s"] = BackupSettings.from_env()
        return backup_holder["s"]

    vcenters: dict[str, VcenterClient] = {}
    nsxs: dict[str, NsxClient] = {}

    def vcenter(fqdn: str) -> VcenterClient:
        if fqdn not in vcenters:
            vcenters[fqdn] = VcenterClient(fqdn, backup_cfg())
        return vcenters[fqdn]

    def nsx(fqdn: str) -> NsxClient:
        if fqdn not in nsxs:
            nsxs[fqdn] = NsxClient(fqdn, backup_cfg())
        return nsxs[fqdn]

    async def current_fleet_tasks() -> list[dict[str, Any]]:
        """Fleet tasks; none when Fleet Lifecycle is not configured at all."""
        return await fleet().tasks() if fleet().settings.host else []

    mcp = FastMCP("vcf-lifecycle", instructions=INSTRUCTIONS)
    mcp.add_extension(TasksExtension())
    mcp.add_provider(SkillsDirectoryProvider(SKILLS_DIR))

    # The same workflow as a prompt, for clients that list MCP prompts but not skills.
    @mcp.prompt(name="vcf-upgrade")
    def vcf_upgrade(planner_export: str | None = None) -> str:
        """Plan and run a VCF 9.x upgrade from a VCF Upgrade Planner text export."""
        body = _skill_body()
        if planner_export:
            body += f"\n\n## Upgrade Planner export\n\n```\n{planner_export.strip()}\n```"
        return body

    # ---- read tools -------------------------------------------------------------------

    @mcp.tool
    async def fleet_components() -> list[dict[str, Any]]:
        """List the VCF management components Fleet Lifecycle manages, with id, type and current version."""
        return [
            {"id": c.get("id"), "type": c.get("componentType"), "version": c.get("version")}
            for c in await fleet().components()
        ]

    @mcp.tool
    async def fleet_plans() -> list[dict[str, Any]]:
        """List upgrade plans: id, status, target release version and the component targets."""
        out = []
        for p in await fleet().plans():
            desired = p.get("spec", {}).get("desiredSoftware", {})
            out.append(
                {
                    "id": p.get("id"),
                    "status": p.get("status"),
                    "target_version": desired.get("version"),
                    "components": {
                        c.get("type"): c.get("version") for c in desired.get("components", [])
                    },
                }
            )
        return out

    @mcp.tool
    async def fleet_plan(plan_id: str) -> dict[str, Any]:
        """Show one upgrade plan with the bundles it needs (GET /upgrade-plans/{id}/bundles)."""
        c = fleet()
        plan = await c.get(f"/upgrade-plans/{plan_id}")
        bundles = await c.get(f"/upgrade-plans/{plan_id}/bundles")
        desired = plan.get("spec", {}).get("desiredSoftware", {})
        return {
            "id": plan.get("id"),
            "status": plan.get("status"),
            "target_version": desired.get("version"),
            "components": {x.get("type"): x.get("version") for x in desired.get("components", [])},
            "bundles": [
                {
                    "component": b.get("componentType"),
                    "version": b.get("version"),
                    "bundle_type": b.get("bundleType"),
                    "status": b.get("status"),
                }
                for fds in bundles.get("elements", [])
                for b in fds.get("components", [])
            ],
        }

    @mcp.tool
    async def fleet_target_versions() -> list[dict[str, Any]]:
        """List release versions Fleet Lifecycle can target (GET /release-versions/target-versions)."""
        data = await fleet().get("/release-versions/target-versions")
        return [
            {
                "version": e.get("version"),
                "components": {c.get("type"): c.get("versions") for c in e.get("components", [])},
            }
            for e in data.get("elements", [])
        ]

    @mcp.tool
    async def fleet_task(task_id: str) -> dict[str, Any]:
        """Top-level status of a Fleet task plus its last few stage messages.

        Only the top-level status decides success or failure; stages can fail and recover.
        """
        t = await fleet().task(task_id)
        return {
            **_brief_task(t),
            "current_stage": _current_stage(t),
            "recent_messages": _stage_messages(t),
        }

    @mcp.tool
    async def fleet_tasks(limit: int = 10) -> list[dict[str, Any]]:
        """Recent Fleet tasks (id, name, status, createTime), newest first."""
        tasks = sorted(await fleet().tasks(), key=lambda t: t.get("createTime", ""), reverse=True)
        return [_brief_task(t) for t in tasks[:limit]]

    @mcp.tool
    async def vsp_health() -> dict[str, Any]:
        """VSP (VCF services runtime) status and node readiness.

        Run before and after each VCF management component step (Fleet Lifecycle).
        """
        c = fleet()
        vsp = next((x for x in await c.components() if x.get("componentType") == "VSP"), None)
        if vsp is None:
            return {"healthy": False, "problems": ["no VSP component found"]}
        status = await c.get(f"/components/{vsp['id']}/status")
        nodes = (await c.get(f"/components/{vsp['id']}/nodes")).get("nodes", [])
        problems: list[str] = []
        if str(status.get("status", "")).lower() not in HEALTHY:
            problems.append(f"VSP status is {status.get('status')}")
        by_type: dict[str, int] = {}
        for n in nodes:
            by_type[str(n.get("nodeType"))] = by_type.get(str(n.get("nodeType")), 0) + 1
            for key in ("status", "state", "ready", "readiness"):
                if key in n and str(n[key]).lower() not in HEALTHY:
                    problems.append(f"node {n.get('name')} {key}={n[key]}")
        return {
            "healthy": not problems,
            "vsp_status": status.get("status"),
            "node_count": len(nodes),
            "nodes_by_type": by_type,
            "problems": problems,
        }

    # ---- write tools ------------------------------------------------------------------

    async def _gated_post(
        ctx: Context, action: str, plan_id: str, component_id: str
    ) -> str | InputRequiredResult:
        c = fleet()
        try:
            refusal = guards.no_active_task(await c.tasks())
            if refusal:
                return refusal
            components = await c.components()
            refusal = guards.single_real_component(components, component_id)
            if refusal:
                return refusal
            comp = guards.find_component(components, component_id)
            assert comp is not None
            plan = await c.get(f"/upgrade-plans/{plan_id}")
            refusal = guards.fleet_lcm_first(components, plan, comp)
            if refusal:
                return refusal
            ctype = comp.get("componentType")
            target = guards.plan_target_version(plan, ctype) or "not listed in plan"
            decision = await approval(
                ctx,
                f"Approve {action} of {ctype} (id {component_id})?\n"
                f"Current version: {comp.get('version')}\n"
                f"Target version: {target}\n"
                f"Plan: {plan_id}",
            )
            if isinstance(decision, InputRequiredResult):
                return decision
            if decision != "accept":
                return (
                    f"{action} not started: approval was not given ({decision}). Nothing was sent."
                )
            resp = await c.post(
                f"/upgrade-plans/{plan_id}",
                {"componentsFilter": [{"id": component_id}]},
                action=action,
            )
        except FleetError as e:
            return f"Fleet Lifecycle error: {e}"
        task_id = _task_id_from(resp)
        if task_id is None:
            return (
                f"{action} submitted for {ctype}, but no task id was found in the response: {resp}"
            )
        return (
            f"{action} started for {ctype}. Fleet task id: {task_id}. Use fleet_wait to follow it."
        )

    @mcp.tool
    async def fleet_precheck(
        plan_id: str, component_id: str, ctx: Context
    ) -> str | InputRequiredResult:
        """Run the precheck for ONE component after the user approves. Returns the Fleet task id."""
        return await _gated_post(ctx, "precheck", plan_id, component_id)

    @mcp.tool
    async def fleet_apply(
        plan_id: str, component_id: str, ctx: Context
    ) -> str | InputRequiredResult:
        """Apply the upgrade of ONE component after the user approves. Returns the Fleet task id."""
        return await _gated_post(ctx, "apply", plan_id, component_id)

    # ---- long-running task ------------------------------------------------------------

    @mcp.tool(task=TaskConfig(mode="optional", poll_interval=timedelta(seconds=30)))
    async def fleet_wait(task_id: str, progress: Progress = Progress()) -> dict[str, Any]:  # noqa: B008
        """Poll a Fleet task until it reaches a terminal status; return the final status.

        For a plan execution (the task fleet_precheck and fleet_apply return), also waits for
        the component task it starts and returns the worse of the two: Fleet marks the plan
        execution SUCCEEDED even when the component task fails.
        Tolerates transient 5xx and connection errors while Fleet's own pods restart.
        """
        c = fleet()

        class GaveUp(Exception):
            pass

        failures = 0

        async def call(fn: Any, *args: Any) -> Any:
            nonlocal failures
            while True:
                try:
                    result = await fn(*args)
                    failures = 0
                    return result
                except (FleetError, httpx.TransportError) as e:
                    if (
                        isinstance(e, FleetError)
                        and "HTTP 4" in str(e)
                        and "HTTP 401" not in str(e)
                    ):
                        raise GaveUp(str(e)) from e
                    failures += 1
                    await progress.set_message(
                        f"Fleet API unavailable ({failures}/{max_poll_failures})"
                    )
                    if failures >= max_poll_failures:
                        raise GaveUp(f"gave up after {failures} consecutive errors: {e}") from e
                    await asyncio.sleep(poll_interval)

        async def until_terminal(tid: str) -> dict[str, Any]:
            while True:
                t = await call(c.task, tid)
                status = t.get("status")
                if guards.is_terminal(status):
                    await progress.set_message(f"{t.get('name')}: {status}")
                    return t
                await progress.set_message(f"{t.get('name')}: {status} - {_current_stage(t)}")
                await asyncio.sleep(poll_interval)

        try:
            t = await until_terminal(task_id)
        except GaveUp as e:
            return {"task_id": task_id, "status": "UNKNOWN", "error": str(e)}
        status = t.get("status")
        out = {**_brief_task(t), "summary": f"{t.get('name')} finished {status}."}
        if status != "SUCCEEDED":
            out["recent_messages"] = _stage_messages(t)
            return out
        if not _is_plan_execution(t):
            return out

        # The plan execution only starts the component task; that task holds the real result.
        try:
            child_ids = _component_task_ids(t, [])
            for attempt in range(3):
                if child_ids:
                    break
                if attempt:
                    await asyncio.sleep(poll_interval)
                # subTasks can lag the plan task's own status; read both again.
                latest = await call(c.task, task_id)
                child_ids = _component_task_ids(latest, await call(c.tasks))
            if not child_ids:
                return {
                    **out,
                    "status": "UNKNOWN",
                    "summary": (
                        f"{t.get('name')} finished SUCCEEDED, but no component task was found "
                        "for it. Check fleet_tasks and fleet_components before going on."
                    ),
                }
            children = [await until_terminal(cid) for cid in child_ids]
        except GaveUp as e:
            return {
                **out,
                "status": "UNKNOWN",
                "summary": f"{t.get('name')} finished SUCCEEDED; its component task is unknown.",
                "error": str(e),
            }
        out["component_tasks"] = [_brief_task(ch) for ch in children]
        bad = next((ch for ch in children if ch.get("status") != "SUCCEEDED"), None)
        if bad is None:
            names = ", ".join(str(ch.get("name")) for ch in children)
            out["summary"] = f"{t.get('name')} finished SUCCEEDED; {names} finished SUCCEEDED."
            return out
        return {
            **out,
            "status": bad.get("status"),
            "summary": (
                f"{t.get('name')} finished SUCCEEDED, but component task {bad.get('name')} "
                f"({bad.get('id')}) finished {bad.get('status')}."
            ),
            "failed_task": _brief_task(bad),
            "recent_messages": _stage_messages(bad),
        }

    register_sddc(mcp, sddc, sddc_poll_interval, sddc_max_poll_failures)

    register_sddc_components(mcp, sddc)

    register_avi(mcp, avi, sddc, current_fleet_tasks, avi_poll_interval, avi_max_poll_failures)

    register_backup(
        mcp,
        sddc,
        vcenter,
        nsx,
        lambda: backup_cfg().location_password,
        backup_poll_interval,
        backup_max_poll_failures,
    )

    register_supervisor(
        mcp,
        sddc,
        vcenter,
        supervisor_poll_interval,
        supervisor_max_poll_failures,
        stall_seconds=supervisor_stall_seconds,
    )

    register_esx_image(mcp, sddc, vcenter, esx_poll_interval, esx_max_poll_failures)

    return mcp


mcp = build_server()


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
