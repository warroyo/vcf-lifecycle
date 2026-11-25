"""Read-only smoke test against a live SDDC Manager. Calls only the read tools (login + GET).

Usage: smoke-sddc-readonly.py [domain_id [target_version [task_id]]]
"""

import asyncio
import json
import sys

from fastmcp import Client

from vcf_lifecycle.server import build_server


def rows(result):
    data = result.structured_content
    return data.get("result", data)


async def main(domain_id: str | None) -> None:
    async with Client(build_server()) as c:
        domains = rows(await c.call_tool("sddc_domains", {}))
        print("domains:", [(d["id"], d["name"], d["type"]) for d in domains])
        domain_id = domain_id or domains[0]["id"]
        release = (await c.call_tool("sddc_release", {"domain_id": domain_id})).structured_content
        print("release:", json.dumps(release))
        target = release["target_version"] or (sys.argv[2] if len(sys.argv) > 2 else None)
        if not target:
            print("no planned target; pass a target version as the second argument")
            return
        args = {"domain_id": domain_id, "target_version": target}
        seqs = rows(await c.call_tool("sddc_upgrade_sequence", args))
        for s in seqs:
            print("sequence:", s["sequence_type"], [x["type"] for x in s["components"]])
        print("upgradables:", json.dumps(rows(await c.call_tool("sddc_upgradables", args))))
        bundles = rows(await c.call_tool("sddc_bundles", {"target_version": target}))
        print(
            "bundles:",
            [(b["id"][:8], b["type"], b["to_version"], b["download_status"]) for b in bundles],
        )
        upgrades = rows(await c.call_tool("sddc_upgrades", {"limit": 3}))
        print("upgrades:", upgrades)
        task_id = (
            sys.argv[3] if len(sys.argv) > 3 else (upgrades[0]["taskId"] if upgrades else None)
        )
        if task_id:
            task = (await c.call_tool("sddc_task", {"task_id": task_id})).structured_content
            print("task:", json.dumps(task)[:600])


asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else None))
