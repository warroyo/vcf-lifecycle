"""Read-only smoke test against a live Fleet Lifecycle. Calls only the read tools (GET + token)."""

import asyncio
import json

from fastmcp import Client

from vcf_lifecycle.server import build_server


async def main() -> None:
    async with Client(build_server()) as c:
        comps = (await c.call_tool("fleet_components", {})).structured_content
        print("components:", json.dumps(comps.get("result", comps))[:700])
        plans = (await c.call_tool("fleet_plans", {})).structured_content
        plans = plans.get("result", plans)
        print("plans:", [(p["id"], p["status"], p["target_version"]) for p in plans])
        if plans:
            plan = (await c.call_tool("fleet_plan", {"plan_id": plans[0]["id"]})).structured_content
            print("plan bundles:", len(plan["bundles"]))
        tv = (await c.call_tool("fleet_target_versions", {})).structured_content
        print("target versions:", [e["version"] for e in tv.get("result", tv)])
        tasks = (await c.call_tool("fleet_tasks", {"limit": 3})).structured_content
        tasks = tasks.get("result", tasks)
        for t in tasks:
            print("task:", t["id"], t["name"], t["status"], t["createTime"])
        if tasks:
            detail = (
                await c.call_tool("fleet_task", {"task_id": tasks[0]["id"]})
            ).structured_content
            print("task detail:", detail["status"], "|", detail["current_stage"])
        print("vsp_health:", json.dumps((await c.call_tool("vsp_health", {})).structured_content))


asyncio.run(main())
