"""FastMCP server: read tools, approval-gated write tools, and a polling task."""

from __future__ import annotations

import asyncio
import os
import sys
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
from .client import AviClient, FleetClient, FleetError, SddcClient
from .config import AviSettings, SddcSettings, Settings
from .sddc import register_sddc
from .sddc_components import register_sddc_components

INSTRUCTIONS = (
    "Drives VMware Cloud Foundation 9.1 upgrades one component at a time: VCF management components "
    "through the Fleet Lifecycle API, SDDC Manager, NSX, vCenter and ESX through the SDDC Manager "
    "API, and Avi through its controller API. The `vcf-upgrade` skill is the workflow: follow it. "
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

        Tolerates transient 5xx and connection errors while Fleet's own pods restart.
        """
        c = fleet()
        failures = 0
        while True:
            try:
                t = await c.task(task_id)
                failures = 0
            except (FleetError, httpx.TransportError) as e:
                if isinstance(e, FleetError) and "HTTP 4" in str(e) and "HTTP 401" not in str(e):
                    return {"task_id": task_id, "status": "UNKNOWN", "error": str(e)}
                failures += 1
                await progress.set_message(
                    f"Fleet API unavailable ({failures}/{max_poll_failures})"
                )
                if failures >= max_poll_failures:
                    return {
                        "task_id": task_id,
                        "status": "UNKNOWN",
                        "error": f"gave up after {failures} consecutive errors: {e}",
                    }
                await asyncio.sleep(poll_interval)
                continue
            status = t.get("status")
            if guards.is_terminal(status):
                await progress.set_message(f"{t.get('name')}: {status}")
                out = {**_brief_task(t), "summary": f"{t.get('name')} finished {status}."}
                if status != "SUCCEEDED":
                    out["recent_messages"] = _stage_messages(t)
                return out
            await progress.set_message(f"{t.get('name')}: {status} - {_current_stage(t)}")
            await asyncio.sleep(poll_interval)

    register_sddc(mcp, sddc, sddc_poll_interval, sddc_max_poll_failures)

    register_sddc_components(mcp, sddc)

    register_avi(mcp, avi, sddc, current_fleet_tasks, avi_poll_interval, avi_max_poll_failures)

    return mcp


mcp = build_server()


def install_skill(skills_dir: Path) -> str:
    """Link the packaged vcf-upgrade skill into an Agent Skills folder, so it follows upgrades."""
    source = SKILL_FILE.parent
    link = skills_dir.expanduser() / source.name
    if link.exists() and not link.is_symlink():
        raise SystemExit(f"{link} exists and is not a link; remove it first.")
    link.parent.mkdir(parents=True, exist_ok=True)
    link.unlink(missing_ok=True)
    link.symlink_to(source, target_is_directory=True)
    return f"Linked {link} -> {source}"


def main() -> None:
    args = sys.argv[1:]
    if args[:1] == ["install-skill"]:
        print(install_skill(Path(args[1] if len(args) > 1 else "~/.agents/skills")))
        return
    if args:
        raise SystemExit("usage: vcf-lifecycle [install-skill [SKILLS_DIR]]")
    mcp.run()


if __name__ == "__main__":
    main()
