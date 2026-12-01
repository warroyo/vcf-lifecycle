import httpx
from conftest import SDDC
from fastmcp import Client
from fastmcp.skills import SkillsClientExtension

from vcf_lifecycle import guards

CATALOG = {
    "patches": {
        "NSX_ALB": [
            {
                "productVersion": f"32.1.{n}.{build}",
                "artifacts": {"bundles": [{"binaries": [{"fileName": f"controller-{tag}.ova"}]}]},
            }
            for n, build, tag in ((3, "25665611", "32.1.3-9105"), (5, "25903502", "32.1.5-9065"))
        ]
    }
}
ROUTES = {
    "/vcenters": {"elements": [{"version": "9.1.1.0.1"}]},
    "/nsxt-clusters": {"elements": [{"version": "9.1.1.0.2"}]},
    "/hosts": {"elements": [{"esxiVersion": "9.1.1.0.3"}, {"esxiVersion": "9.1.1.0.3"}]},
    "/nsx-alb-clusters": {
        "elements": [{"clusterName": "avi", "version": "32.1.3-9105", "clusterStatus": "DEGRADED"}]
    },
    "/releases": {
        "elements": [
            {
                "version": "9.1.2.0",
                "bom": [
                    {"name": "NSX_ALB", "version": "32.1.5.25903502"},
                    {"name": "VCENTER", "version": "9.1.2.0.9"},
                ],
            }
        ]
    },
    "/product-version-catalogs": CATALOG,
}


async def call(mock, server, **overrides):
    for path, body in ROUTES.items():
        resp = overrides.get(path.strip("/").replace("-", "_"), httpx.Response(200, json=body))
        mock.get(f"{SDDC}{path}").mock(return_value=resp)
    async with Client(server) as c:
        res = await c.call_tool("sddc_versions", {"target_version": "9.1.2.0"})
        return res.structured_content


async def test_versions_and_target_image(mock, server):
    out = await call(mock, server)
    assert out["installed"] == {
        "vcenter": ["9.1.1.0.1"],
        "nsx": ["9.1.1.0.2"],
        "esx": ["9.1.1.0.3"],
    }
    assert out["avi_clusters"][0]["status"] == "DEGRADED"
    assert out["target_bom"]["avi"] == "32.1.5.25903502"
    assert out["avi_target_image"] == "32.1.5-9065"
    assert out["errors"] == []


async def test_failed_reads_are_reported_not_hidden(mock, server):
    out = await call(
        mock,
        server,
        nsx_alb_clusters=httpx.Response(404),
        hosts=httpx.Response(200, text="<html>"),
    )
    assert out["avi_clusters"] == [] and out["installed"]["esx"] == []
    assert any("/nsx-alb-clusters" in e for e in out["errors"])
    assert any("/hosts" in e for e in out["errors"])


async def test_unknown_release_is_an_error(mock, server):
    out = await call(mock, server, releases=httpx.Response(200, json={"elements": []}))
    assert out["avi_target_image"] is None
    assert out["errors"] == ["/releases: no release 9.1.2.0"]


def test_image_tag_needs_an_exact_version():
    assert guards.avi_image_tag(CATALOG, "32.1.3.25665611") == "32.1.3-9105"
    assert guards.avi_image_tag(CATALOG, "32.1.4.1") is None
    assert guards.avi_image_tag({}, "32.1.3.25665611") is None


async def test_skill_pauses_for_the_user_before_avi_work(server):
    async with Client(server, extensions=[SkillsClientExtension()]) as c:
        body = (await c.read_skill("skill://vcf-upgrade/SKILL.md")).files["SKILL.md"]
    text = body.decode() if isinstance(body, bytes) else body
    assert "vkstack" not in text
    avi = text[text.index("## Avi step") :]
    pause = avi.index("stop and ask the user to confirm")
    assert pause < avi.index("avi_precheck")
