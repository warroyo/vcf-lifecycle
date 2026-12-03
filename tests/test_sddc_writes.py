import json

import httpx
import pytest
from conftest import BUNDLE, DOMAIN, SDDC

DOMAINS = {"elements": [{"id": DOMAIN, "name": "MGMT", "type": "MANAGEMENT", "status": "ACTIVE"}]}
NO_PLAN = {"domainId": DOMAIN, "targetVersion": "", "patches": [], "isCustomizedBom": False}
# What SDDC Manager returns after a plain plan: it adds its own SDDC_MANAGER patch entry.
SDDC_TARGET = "9.1.2.0.25936686"
PLANNED = {
    **NO_PLAN,
    "targetVersion": "9.1.2.0",
    "targetSddcManagerVersion": SDDC_TARGET,
    "patches": [{"productType": "SDDC_MANAGER", "version": SDDC_TARGET}],
}
FUTURE = {"elements": [{"version": "9.1.2.0", "product": "VCF", "isApplicable": True}]}
UPGRADABLES = {
    "elements": [{"bundleId": BUNDLE, "bundleType": "SDDC_MANAGER", "status": "AVAILABLE"}]
}


def bundle(status="SUCCESSFUL", ctype="SDDC_MANAGER", bid=BUNDLE):
    return {
        "id": bid,
        "type": "SDDC_MANAGER",
        "downloadStatus": status,
        "components": [{"type": ctype, "fromVersion": "1.1.1-12345", "toVersion": "9.1.2.0.25"}],
    }


QUERY = {
    "queryId": "q-1",
    "resources": [
        {
            "resourceName": "sddcm",
            "resourceId": "res-1",
            "resourceType": "SDDC_MANAGER",
            "resourceVersion": "9.1.1.0.1",
            "domain": {"domainId": DOMAIN, "domainName": "MGMT", "domainType": "MANAGEMENT"},
            "checkSets": [{"checkSetId": "cs-1"}, {"checkSetId": "cs-2"}],
        }
    ],
}


def setup(
    mock,
    release=PLANNED,
    tasks=(),
    upgrades=(),
    upgradables=UPGRADABLES,
    bundles=None,
    future=FUTURE,
    query=QUERY,
):
    def get(path, body):
        mock.get(f"{SDDC}{path}").mock(return_value=httpx.Response(200, json=body))

    get("/domains", DOMAINS)
    get(f"/releases/domains/{DOMAIN}", release)
    get(f"/releases/domains/{DOMAIN}/future-releases", future)
    get("/releases", {"elements": [{"version": "9.1.1.0", "product": "VCF"}]})
    get("/tasks", {"elements": list(tasks)})
    get("/upgrades", {"elements": list(upgrades)})
    get(f"/upgradables/domains/{DOMAIN}", upgradables)
    get("/bundles", {"elements": [bundle()] if bundles is None else bundles})
    get("/sddc-managers", {"elements": [{"id": "m", "version": "9.1.1.0.25713928"}]})
    if query is not None:
        mock.post(f"{SDDC}/system/check-sets/queries").mock(
            return_value=httpx.Response(200, json=query)
        )
    return {
        "plan": mock.patch(f"{SDDC}/releases/domains/{DOMAIN}").mock(
            return_value=httpx.Response(200)
        ),
        "download": mock.patch(f"{SDDC}/bundles/{BUNDLE}").mock(
            return_value=httpx.Response(202, json={"id": "task-d"})
        ),
        "precheck": mock.post(f"{SDDC}/system/check-sets").mock(
            return_value=httpx.Response(202, json={"id": "task-p"})
        ),
        "upgrade": mock.post(f"{SDDC}/upgrades").mock(
            return_value=httpx.Response(202, json={"id": "task-u"})
        ),
    }


async def call(make_client, tool, args, **kw):
    async with make_client(**kw) as c:
        return (await c.call_tool(tool, args)).content[0].text


def sent(routes):
    return {k: r.call_count for k, r in routes.items() if r.call_count}


@pytest.mark.parametrize("mode", ["legacy", "auto"])
async def test_plan_sends_target_only(mock, make_client, mode):
    routes = setup(mock, release=NO_PLAN)
    text = await call(
        make_client, "sddc_plan", {"domain_id": DOMAIN, "target_version": "9.1.2.0"}, mode=mode
    )
    assert "Planned" in text
    assert sent(routes) == {"plan": 1}
    assert json.loads(routes["plan"].calls[0].request.content) == {"targetVersion": "9.1.2.0"}


@pytest.mark.parametrize("mode", ["legacy", "auto"])
async def test_download_sends_download_now(mock, make_client, mode):
    routes = setup(mock, bundles=[bundle("PENDING")])
    text = await call(make_client, "sddc_download", {"bundle_id": BUNDLE}, mode=mode)
    assert "task-d" in text
    assert f"sddc_wait_download with bundle id {BUNDLE}" in text
    assert json.loads(routes["download"].calls[0].request.content) == {
        "bundleDownloadSpec": {"downloadNow": True}
    }


@pytest.mark.parametrize("mode", ["legacy", "auto"])
async def test_precheck_runs_selected_check_sets(mock, make_client, mode):
    routes = setup(mock)
    text = await call(make_client, "sddc_precheck", {"domain_id": DOMAIN}, mode=mode)
    assert "task-p" in text and "Run id" in text
    assert json.loads(routes["precheck"].calls[0].request.content) == {
        "queryId": "q-1",
        "resources": [
            {
                "resourceName": "sddcm",
                "resourceId": "res-1",
                "resourceType": "SDDC_MANAGER",
                "domain": {"domainId": DOMAIN, "domainName": "MGMT", "domainType": "MANAGEMENT"},
                "checkSets": [{"checkSetId": "cs-1"}, {"checkSetId": "cs-2"}],
            }
        ],
        "metadata": {"targetVersion": "9.1.2.0.25"},
    }
    assert json.loads(mock.calls.last.request.content)["queryId"] == "q-1"
    query = next(
        c.request for c in mock.calls if c.request.url.path.endswith("/check-sets/queries")
    )
    assert json.loads(query.content) == {
        "checkSetType": "UPGRADE",
        "domains": [
            {
                "domainId": DOMAIN,
                "resources": [
                    {"resourceType": "SDDC_MANAGER", "resourceTargetVersion": "9.1.2.0.25"}
                ],
            }
        ],
    }


@pytest.mark.parametrize("mode", ["legacy", "auto"])
async def test_upgrade_sends_documented_body(mock, make_client, mode):
    routes = setup(mock)
    text = await call(
        make_client, "sddc_upgrade", {"domain_id": DOMAIN, "bundle_id": BUNDLE}, mode=mode
    )
    assert "task-u" in text
    assert json.loads(routes["upgrade"].calls[0].request.content) == {
        "bundleId": BUNDLE,
        "resourceType": "DOMAIN",
        "resourceUpgradeSpecs": [{"resourceId": DOMAIN, "upgradeNow": True}],
    }


CASES = [
    ("sddc_plan", {"domain_id": DOMAIN, "target_version": "9.1.2.0"}, {"release": NO_PLAN}),
    ("sddc_download", {"bundle_id": BUNDLE}, {"bundles": [bundle("PENDING")]}),
    ("sddc_precheck", {"domain_id": DOMAIN}, {}),
    ("sddc_upgrade", {"domain_id": DOMAIN, "bundle_id": BUNDLE}, {}),
]


@pytest.mark.parametrize("mode", ["legacy", "auto"])
@pytest.mark.parametrize("action", ["decline", "cancel"])
@pytest.mark.parametrize(("tool", "args", "kw"), CASES)
async def test_decline_means_no_write(mock, make_client, tool, args, kw, action, mode):
    routes = setup(mock, **kw)
    text = await call(make_client, tool, args, action=action, mode=mode)
    assert "Nothing was sent" in text
    assert sent(routes) == {}


async def test_approval_text_names_domain_component_versions_and_id(mock, server):
    from fastmcp import Client
    from fastmcp.client.elicitation import ElicitResult

    setup(mock)
    seen = []

    async def handler(message, response_type, params, context):
        seen.append(message)
        return ElicitResult(action="decline")

    async with Client(server, mode="legacy", elicitation_handler=handler) as c:
        await c.call_tool("sddc_upgrade", {"domain_id": DOMAIN, "bundle_id": BUNDLE})
    msg = seen[0]
    for part in ("MGMT", DOMAIN, "SDDC Manager", "9.1.1.0.25713928", "9.1.2.0.25", BUNDLE):
        assert part in msg


async def refused(make_client, tool, args):
    text = await call(make_client, tool, args, mode="legacy")
    assert text.startswith("Refused"), text
    return text


UP = {"domain_id": DOMAIN, "bundle_id": BUNDLE}


async def test_upgrade_refuses_running_upgrade(mock, make_client):
    routes = setup(mock, upgrades=[{"id": "u1", "status": "IN_PROGRESS"}])
    assert "upgrade u1" in await refused(make_client, "sddc_upgrade", UP)
    assert sent(routes) == {}


@pytest.mark.parametrize("status", ["IN_PROGRESS", "In Progress", "PENDING"])
async def test_upgrade_refuses_running_task(mock, make_client, status):
    routes = setup(mock, tasks=[{"id": "t1", "name": "x", "status": status}])
    assert "task t1" in await refused(make_client, "sddc_upgrade", UP)
    assert sent(routes) == {}


# /v1/upgrades reports a finished SDDC Manager upgrade as COMPLETED_WITH_SUCCESS (#12).
@pytest.mark.parametrize("upgrade_status", ["COMPLETED_WITH_WARNING", "COMPLETED_WITH_SUCCESS"])
async def test_finished_tasks_do_not_block(mock, make_client, upgrade_status):
    routes = setup(
        mock,
        tasks=[{"id": "t1", "status": "Successful"}, {"id": "t2", "status": "FAILED"}],
        upgrades=[{"id": "u1", "status": upgrade_status}],
    )
    assert "task-u" in await call(make_client, "sddc_upgrade", UP, mode="legacy")
    assert sent(routes) == {"upgrade": 1}


async def test_upgrade_refuses_no_planned_target(mock, make_client):
    routes = setup(mock, release=NO_PLAN)
    assert "no planned target" in await refused(make_client, "sddc_upgrade", UP)
    assert sent(routes) == {}


async def test_upgrade_refuses_bundle_not_upgradable(mock, make_client):
    routes = setup(mock, upgradables={"elements": []})
    assert "not an upgradable" in await refused(make_client, "sddc_upgrade", UP)
    assert sent(routes) == {}


async def test_upgrade_refuses_unavailable_status(mock, make_client):
    ups = {"elements": [{"bundleId": BUNDLE, "status": "PENDING"}]}
    routes = setup(mock, upgradables=ups)
    assert "not AVAILABLE" in await refused(make_client, "sddc_upgrade", UP)
    assert sent(routes) == {}


async def test_upgrade_refuses_not_downloaded(mock, make_client):
    routes = setup(mock, bundles=[bundle("PENDING")])
    assert "not downloaded" in await refused(make_client, "sddc_upgrade", UP)
    assert sent(routes) == {}


@pytest.mark.parametrize("ctype", ["NSX_T_MANAGER", "VCENTER", "HOST"])
async def test_upgrade_refuses_other_components(mock, make_client, ctype):
    routes = setup(mock, bundles=[bundle(ctype=ctype)])
    text = await refused(make_client, "sddc_upgrade", UP)
    assert f"is for {ctype}, not SDDC_MANAGER. Use sddc_upgrade_" in text
    assert sent(routes) == {}


async def test_upgrade_refuses_unknown_domain(mock, make_client):
    routes = setup(mock)
    text = await refused(make_client, "sddc_upgrade", {"domain_id": "nope", "bundle_id": BUNDLE})
    assert "not a domain id" in text
    assert sent(routes) == {}


async def test_plan_refuses_different_existing_target(mock, make_client):
    routes = setup(mock, release={**NO_PLAN, "targetVersion": "9.1.1.5"})
    text = await refused(
        make_client, "sddc_plan", {"domain_id": DOMAIN, "target_version": "9.1.2.0"}
    )
    assert "9.1.1.5" in text and "UI" in text
    assert sent(routes) == {}


async def test_plan_same_target_is_a_no_op(mock, make_client):
    routes = setup(mock, release=PLANNED)
    text = await call(
        make_client, "sddc_plan", {"domain_id": DOMAIN, "target_version": "9.1.2.0"}, mode="legacy"
    )
    assert "already planned" in text
    assert sent(routes) == {}


async def test_plan_refuses_running_upgrade(mock, make_client):
    routes = setup(mock, release=NO_PLAN, upgrades=[{"id": "u1", "status": "IN_PROGRESS"}])
    await refused(make_client, "sddc_plan", {"domain_id": DOMAIN, "target_version": "9.1.2.0"})
    assert sent(routes) == {}


async def test_plan_refuses_version_not_offered(mock, make_client):
    routes = setup(mock, release=NO_PLAN)
    text = await refused(
        make_client, "sddc_plan", {"domain_id": DOMAIN, "target_version": "9.9.9.0"}
    )
    assert "not offered" in text and "9.1.2.0" in text
    assert sent(routes) == {}


async def test_plan_refuses_customized_bom(mock, make_client):
    routes = setup(mock, release={**NO_PLAN, "isCustomizedBom": True})
    await refused(make_client, "sddc_plan", {"domain_id": DOMAIN, "target_version": "9.1.2.0"})
    assert sent(routes) == {}


@pytest.mark.parametrize(
    "patches",
    [
        [{"productType": "NSX_T_MANAGER", "version": "9.1.2.0.1"}],
        [{"productType": "SDDC_MANAGER", "version": "9.1.2.0.99999999"}],
        [
            {"productType": "SDDC_MANAGER", "version": SDDC_TARGET},
            {"productType": "VCENTER", "version": "9.1.2.0.1"},
        ],
    ],
)
async def test_plan_and_upgrade_refuse_custom_patches(mock, make_client, patches):
    routes = setup(mock, release={**PLANNED, "patches": patches})
    assert "custom patches" in await refused(make_client, "sddc_upgrade", UP)
    assert "custom patches" in await refused(
        make_client, "sddc_plan", {"domain_id": DOMAIN, "target_version": "9.1.2.0"}
    )
    assert sent(routes) == {}


async def test_release_ignores_sddc_manager_own_patch_entry(mock, make_client):
    setup(mock, release=PLANNED)
    async with make_client() as c:
        r = await c.call_tool("sddc_release", {"domain_id": DOMAIN})
    assert r.structured_content["has_patches"] is False


@pytest.mark.parametrize("status", ["SUCCESSFUL", "IN_PROGRESS", "SCHEDULED"])
async def test_download_refuses_already_downloaded_or_running(mock, make_client, status):
    routes = setup(mock, bundles=[bundle(status)])
    await refused(make_client, "sddc_download", {"bundle_id": BUNDLE})
    assert sent(routes) == {}


async def test_download_refuses_unknown_bundle(mock, make_client):
    routes = setup(mock)
    await refused(make_client, "sddc_download", {"bundle_id": "nope"})
    assert sent(routes) == {}


async def test_precheck_refuses_without_plan(mock, make_client):
    routes = setup(mock, release=NO_PLAN)
    assert "no planned target" in await refused(make_client, "sddc_precheck", {"domain_id": DOMAIN})
    assert sent(routes) == {}


async def test_precheck_without_check_set_ids_selects_all(mock, make_client):
    # SDDC Manager 9.1 answers the query without checkSets; the UI then sends [{}].
    q = {"queryId": "q", "resources": [{k: v for k, v in QUERY["resources"][0].items() if k != "checkSets"}]}
    routes = setup(mock, query=q)
    text = await call(make_client, "sddc_precheck", {"domain_id": DOMAIN}, mode="legacy")
    assert "task-p" in text and "sddc_wait_precheck" in text, text
    run = json.loads(routes["precheck"].calls[0].request.content)
    assert run["resources"][0]["checkSets"] == [{}]
    assert run["metadata"] == {"targetVersion": "9.1.2.0.25"}


async def test_precheck_refuses_when_no_bundle_is_next(mock, make_client):
    routes = setup(mock, upgradables={"elements": []})
    text = await refused(make_client, "sddc_precheck", {"domain_id": DOMAIN})
    assert "no SDDC_MANAGER bundle" in text
    assert sent(routes) == {}


async def test_unset_host_error_from_write_tool(make_client, server):
    from fastmcp import Client

    from vcf_lifecycle.client import SddcClient
    from vcf_lifecycle.config import SddcSettings
    from vcf_lifecycle.server import build_server

    srv = build_server(sddc_client=SddcClient(SddcSettings(host="")))
    async with Client(srv, mode="legacy") as c:
        text = (await c.call_tool("sddc_precheck", {"domain_id": DOMAIN})).content[0].text
    assert "VCF_SDDC_MANAGER_HOST is not set" in text
