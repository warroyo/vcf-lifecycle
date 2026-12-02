import httpx
from conftest import API, COMPONENTS, SDDC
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
    "sddc_domains",
    "sddc_release",
    "sddc_upgrade_sequence",
    "sddc_upgradables",
    "sddc_bundles",
    "sddc_upgrades",
    "sddc_task",
    "sddc_versions",
    "sddc_precheck_result",
    "sddc_plan",
    "sddc_download",
    "sddc_precheck",
    "sddc_upgrade",
    "sddc_upgrade_options",
    "sddc_upgrade_nsx",
    "sddc_upgrade_vcenter",
    "sddc_upgrade_esx",
    "sddc_wait",
    "avi_status",
    "avi_images",
    "avi_backup",
    "avi_precheck",
    "avi_upgrade",
    "avi_wait",
}


async def test_lists_tools_and_skills(server):
    async with Client(server, extensions=[SkillsClientExtension()]) as c:
        assert EXPECTED <= {t.name for t in await c.list_tools()}
        skills = await c.list_skills()
        assert any("vcf-upgrade" in str(s.uri) for s in skills)
        skill = await c.read_skill("skill://vcf-upgrade/SKILL.md")
        body = skill.files["SKILL.md"]
        assert "Do not reorder" in (body.decode() if isinstance(body, bytes) else body)


async def test_skill_is_also_a_prompt(server):
    async with Client(server) as c:
        assert "vcf-upgrade" in {p.name for p in await c.list_prompts()}
        bare = (await c.get_prompt("vcf-upgrade")).messages[0].content.text
        assert "Do not reorder" in bare and not bare.startswith("---")
        assert "## Upgrade Planner export" not in bare
        filled = await c.get_prompt("vcf-upgrade", {"planner_export": "Target: 9.1.0.0"})
        assert filled.messages[0].content.text.endswith("Target: 9.1.0.0\n```")


def test_install_skill_links_the_packaged_skill(tmp_path):
    from vcf_lifecycle.server import SKILL_FILE, install_skill

    install_skill(tmp_path / "skills")
    install_skill(tmp_path / "skills")  # a second run replaces the link
    link = tmp_path / "skills" / "vcf-upgrade"
    assert link.is_symlink() and link.resolve() == SKILL_FILE.parent.resolve()
    assert (link / "SKILL.md").read_text() == SKILL_FILE.read_text()


def test_install_skill_keeps_a_real_folder(tmp_path):
    import pytest

    from vcf_lifecycle.server import install_skill

    (tmp_path / "vcf-upgrade").mkdir()
    with pytest.raises(SystemExit):
        install_skill(tmp_path)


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


async def test_sddc_read_tools(mock, server):
    mock.get(f"{SDDC}/domains").mock(
        return_value=httpx.Response(200, json={"elements": [{"id": "d", "name": "MGMT"}]})
    )
    mock.get(f"{SDDC}/bundles").mock(
        return_value=httpx.Response(
            200,
            json={
                "elements": [
                    {
                        "id": "b1",
                        "downloadStatus": "PENDING",
                        "components": [{"type": "SDDC_MANAGER", "toVersion": "9.1.2.0.25"}],
                    },
                    {
                        "id": "b2",
                        "downloadStatus": "PENDING",
                        "components": [{"type": "HOST", "toVersion": "8.0.3-1"}],
                    },
                ]
            },
        )
    )
    mock.get(f"{SDDC}/upgradables/domains/d").mock(
        return_value=httpx.Response(
            200,
            json={"elements": [{"bundleId": "b1", "status": "AVAILABLE"}]},
        )
    )
    mock.get(f"{SDDC}/sddc-managers").mock(
        return_value=httpx.Response(200, json={"elements": [{"version": "9.1.1.0.1"}]})
    )
    async with Client(server) as c:
        assert (await c.call_tool("sddc_domains", {})).data[0]["name"] == "MGMT"
        bundles = (await c.call_tool("sddc_bundles", {"target_version": "9.1.2.0"})).data
        assert [b["id"] for b in bundles] == ["b1"]
        up = (
            await c.call_tool("sddc_upgradables", {"domain_id": "d", "target_version": "9.1.2.0"})
        ).data[0]
        assert up["component"] == "SDDC_MANAGER"
        assert (up["from_version"], up["to_version"]) == ("9.1.1.0.1", "9.1.2.0.25")
        assert up["download_status"] == "PENDING"


async def test_fleet_tools_work_without_sddc_settings(mock, fleet):
    from vcf_lifecycle.server import build_server

    mock.get(f"{API}/components").mock(return_value=httpx.Response(200, json=COMPONENTS))
    async with Client(build_server(fleet)) as c:
        assert len((await c.call_tool("fleet_components", {})).data) == 3
