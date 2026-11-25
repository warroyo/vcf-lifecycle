import httpx
from conftest import API, COMPONENTS
from fastmcp import Client
from fastmcp.skills import SkillsClientExtension

EXPECTED = {
    "fleet_components",
    "fleet_plans",
    "fleet_plan",
    "fleet_target_versions",
    "fleet_task",
    "fleet_tasks",
    "vsp_health",
    "fleet_precheck",
    "fleet_apply",
    "fleet_wait",
}


async def test_lists_tools_and_skills(server):
    async with Client(server, extensions=[SkillsClientExtension()]) as c:
        assert EXPECTED <= {t.name for t in await c.list_tools()}
        skills = await c.list_skills()
        assert any("vcf-upgrade" in str(s.uri) for s in skills)
        skill = await c.read_skill("skill://vcf-upgrade/SKILL.md")
        body = skill.files["SKILL.md"]
        assert "Do not reorder" in (body.decode() if isinstance(body, bytes) else body)


async def test_read_tools(mock, server):
    mock.get(f"{API}/components").mock(return_value=httpx.Response(200, json=COMPONENTS))
    mock.get(f"{API}/components/vsp-1/status").mock(
        return_value=httpx.Response(200, json={"id": "vsp-1", "status": "Running"})
    )
    mock.get(f"{API}/components/vsp-1/nodes").mock(
        return_value=httpx.Response(200, json={"nodes": [{"name": "n1", "nodeType": "worker"}]})
    )
    async with Client(server) as c:
        comps = (await c.call_tool("fleet_components", {})).data
        assert {x["type"] for x in comps} == {"VCF_FLEET_LCM", "OPS", "VSP"}
        h = (await c.call_tool("vsp_health", {})).structured_content
        assert h["healthy"] and h["node_count"] == 1
