import json

import httpx
import pytest
from conftest import BUNDLE, DOMAIN, SDDC
from test_sddc_writes import PLANNED, bundle, call, sent, setup

NSX_FQDN = "nsx.test"
STEPS = ["SDDC_MANAGER_VCF", "NSX_T_MANAGER", "VCENTER", "ESX_HOST", "NSX_T_DATAPLANE"]
VERSION = "9.1.2.0.25"
ROUTE = {"domain_id": DOMAIN, "bundle_id": BUNDLE}
# tool -> (bundle type, its step, arguments)
NSX = ("sddc_upgrade_nsx", "NSX_T_MANAGER", "NSX_T_MANAGER", {**ROUTE, "stage": "manager"})
EDGE = ("sddc_upgrade_nsx", "NSX_T_MANAGER", "NSX_T_DATAPLANE", {**ROUTE, "stage": "dataplane"})
RDU = ("sddc_upgrade_vcenter", "VCENTER", "VCENTER",
       {**ROUTE, "mechanism": "ReducedDowntimeMigration"})
INPLACE = (*RDU[:3], {**ROUTE, "mechanism": "InPlace"})
ESX = ("sddc_upgrade_esx", "HOST", "ESX_HOST", {**ROUTE, "cluster_id": "cl-1", "image_id": "img-1"})
ALL = [NSX, EDGE, RDU, INPLACE, ESX]


def sequence(step, **status):
    """SDDC Manager's answer when `step` is next."""
    done = STEPS.index(step)
    return [
        {"sequenceType": "OPTIMIZED_MAINTENANCE_WINDOW", "components": []},
        {
            "sequenceType": "SEQUENTIAL",
            "components": [
                {
                    "type": t,
                    "applicabilityOrder": i + 1,
                    "applicabilityStatus": status.get(t, "SUCCESS" if i < done else "AVAILABLE"),
                }
                for i, t in enumerate(STEPS)
            ],
        },
    ]


CLUSTER = {
    "id": "cl-1", "name": "cl01", "status": "ACTIVE", "isImageBased": True,
    "domain": {"id": DOMAIN}, "hosts": [{"id": "h1"}, {"id": "h2"}],
}
HOSTS = [
    {"id": "h1", "fqdn": "esx1", "esxiVersion": VERSION, "status": "ASSIGNED"},
    {"id": "h2", "fqdn": "esx2", "esxiVersion": "9.1.1.0.1", "status": "ASSIGNED"},
]


def prepare(mock, case, *, clusters=(CLUSTER,), hosts=HOSTS, esx=VERSION, vcenters=1, nsx=1,
            mechanisms=("InPlace", "ReducedDowntimeMigration"), seq=None, up=None, **kw):
    _, ctype, step, _ = case
    routes = setup(
        mock,
        bundles=[bundle(ctype=ctype)],
        **{"upgradables": up or {"elements": [{"bundleId": BUNDLE, "status": "AVAILABLE"}]}, **kw},
    )

    def get(path, body):
        mock.get(f"{SDDC}{path}").mock(return_value=httpx.Response(200, json=body))

    get(f"/upgradables/domains/{DOMAIN}/upgrade-sequences", seq or sequence(step))
    get(
        f"/upgradables/domains/{DOMAIN}/vcenter-upgrade-mechanisms",
        {"targetVersionUpgradeMechanisms": [
            {"targetVersion": "9.1.2.0", "upgradeMechanisms": list(mechanisms),
             "metadata": {"isWorkloadManagementImpacted": True}}]},
    )
    get("/nsxt-clusters", {"elements": [
        {"id": f"nsx-{i}", "vipFqdn": NSX_FQDN, "version": "9.1.1.0.2",
         "domains": [{"id": DOMAIN, "name": "MGMT"}, {"id": "d2", "name": "WLD"}]}
        for i in range(nsx)]})
    get("/vcenters", {"elements": [
        {"id": f"vc-{i}", "fqdn": "vc.test", "version": "9.1.1.0.3", "domain": {"id": DOMAIN}}
        for i in range(vcenters)]})
    get("/clusters", {"elements": list(clusters)})
    get("/hosts", {"elements": list(hosts)})
    get("/personalities", {"elements": [
        {"personalityId": "img-1", "personalityName": "image",
         "softwareInfo": {"baseImage": {"version": esx}}}]})
    return routes


async def run(mock, make_client, case, extra=None, action="accept", **kw):
    routes = prepare(mock, case, **kw)
    text = await call(make_client, case[0], {**case[3], **(extra or {})}, action=action)
    return text, routes


def body(routes):
    return json.loads(routes["upgrade"].calls[0].request.content)


DOMAIN_BODY = {
    "bundleId": BUNDLE,
    "resourceType": "DOMAIN",
    "resourceUpgradeSpecs": [{"resourceId": DOMAIN, "upgradeNow": True}],
}


@pytest.mark.parametrize("case,manager", [(NSX, True), (EDGE, False)])
async def test_nsx_sets_exactly_one_flag(mock, make_client, case, manager):
    text, routes = await run(mock, make_client, case)
    assert "task-u" in text and sent(routes) == {"upgrade": 1}
    options = {"isMpUpgrade": manager, "isDatapathApplianceUpgrade": not manager}
    assert body(routes) == {
        **DOMAIN_BODY,
        "nsxtUpgradeUserInputSpecs": [{"nsxtId": NSX_FQDN, "nsxtUpgradeOptions": options}],
    }


@pytest.mark.parametrize(
    "case,extra,spec",
    [
        (RDU, {}, {"temporaryNetwork": {"networkMode": "AUTOMATIC"}, "switchoverType": "AUTOMATIC"}),
        (
            RDU,
            {"temporary_ip": "10.0.0.9", "subnet_mask": "255.255.255.0", "gateway": "10.0.0.1"},
            {
                "temporaryNetwork": {"networkMode": "STATIC", "ipAddress": "10.0.0.9",
                                     "subnetMask": "255.255.255.0", "gateway": "10.0.0.1"},
                "switchoverType": "AUTOMATIC",
            },
        ),
        (INPLACE, {}, {}),
    ],
)
async def test_vcenter_body(mock, make_client, case, extra, spec):
    _, routes = await run(mock, make_client, case, extra)
    mechanism = case[3]["mechanism"]
    assert body(routes) == {
        **DOMAIN_BODY,
        "vcenterUpgradeUserInputSpecs": [
            {"resourceId": "vc-0", "upgradeMechanism": mechanism, **spec}
        ],
    }


@pytest.mark.parametrize("quick", [False, True])
async def test_esx_body(mock, make_client, quick):
    _, routes = await run(mock, make_client, ESX, {"quick_boot": quick})
    spec = {"resourceId": "cl-1", "upgradeNow": True, "personalitySpec": {"personalityId": "img-1"}}
    if quick:
        spec["esxUpgradeOptionsSpec"] = {"enableQuickboot": True}
    assert body(routes) == {
        "bundleId": BUNDLE, "resourceType": "CLUSTER", "resourceUpgradeSpecs": [spec]
    }


@pytest.mark.parametrize("case", ALL)
@pytest.mark.parametrize("action", ["decline", "cancel"])
async def test_no_approval_sends_nothing(mock, make_client, case, action):
    text, routes = await run(mock, make_client, case, action=action)
    assert "Nothing was sent" in text and sent(routes) == {}


@pytest.mark.parametrize("case", ALL)
@pytest.mark.parametrize(
    "kw,why",
    [
        ({"release": {**PLANNED, "targetVersion": ""}}, "no planned target"),
        ({"release": {**PLANNED, "patches": [{}]}}, "custom"),
        (
            {"release": {**PLANNED, "upgradeSequence": {"optimizedMaintenanceWindow": True}}},
            "optimized",
        ),
        ({"tasks": [{"id": "t", "status": "IN_PROGRESS"}]}, "IN_PROGRESS"),
        ({"upgrades": [{"id": "u", "status": "SCHEDULED"}]}, "SCHEDULED"),
        ({"up": {"elements": [{"bundleId": "other", "status": "AVAILABLE"}]}}, "not an upgradable"),
        ({"up": {"elements": [{"bundleId": BUNDLE, "status": "PENDING"}]}}, "not AVAILABLE"),
        ({"seq": [{"sequenceType": "SEQUENTIAL", "components": []}]}, "not in SDDC Manager's"),
    ],
)
async def test_shared_refusals(mock, make_client, case, kw, why):
    text, routes = await run(mock, make_client, case, **kw)
    assert text.startswith("Refused") and why in text, text
    assert sent(routes) == {}


@pytest.mark.parametrize("case", ALL)
async def test_steps_run_in_order_and_once(mock, make_client, case):
    step = case[2]
    before = STEPS[STEPS.index(step) - 1]
    for status, why in (
        ({before: "PENDING"}, f"{before} comes before"),
        ({before: "FAILED"}, f"{before} comes before"),
        ({before: None}, "unknown"),
        ({step: "SUCCESS"}, "already done"),
    ):
        text, routes = await run(mock, make_client, case, seq=sequence(step, **status))
        assert text.startswith("Refused") and why in text, text
        assert sent(routes) == {}


async def test_each_tool_takes_only_its_bundle(mock, make_client):
    for case in (NSX, RDU, ESX):
        wrong = ("", "SDDC_MANAGER", case[2], {})
        routes = prepare(mock, wrong)
        text = await call(make_client, case[0], case[3])
        assert "Use sddc_upgrade." in text and sent(routes) == {}


@pytest.mark.parametrize(
    "case,extra,kw,why",
    [
        (NSX, {}, {"nsx": 0}, "found 0"),
        (NSX, {}, {"nsx": 2}, "found 2"),
        (RDU, {}, {"vcenters": 2}, "found 2"),
        (RDU, {}, {"mechanisms": ["InPlace"]}, "does not offer"),
        (RDU, {"temporary_ip": "10.0.0.9"}, {}, "or none of them"),
        (RDU, {"temporary_ip": "x", "subnet_mask": "255.0.0.0", "gateway": "10.0.0.1"}, {}, "valid"),
        (
            RDU,
            {"temporary_ip": "10.0.0.9", "subnet_mask": "255.255.255.0", "gateway": "10.0.1.1"},
            {},
            "does not fit",
        ),
        (INPLACE, {"temporary_ip": "10.0.0.9"}, {}, "no temporary address"),
        (ESX, {"cluster_id": "nope"}, {}, "not a cluster id"),
        (ESX, {}, {"clusters": [{**CLUSTER, "domain": {"id": "d2"}}]}, "not a cluster id"),
        (ESX, {}, {"clusters": [{**CLUSTER, "isImageBased": False}]}, "image based"),
        (ESX, {}, {"clusters": [{**CLUSTER, "status": "ERROR"}]}, "ACTIVE"),
        (ESX, {"image_id": "nope"}, {}, "not a cluster image"),
        (ESX, {}, {"esx": "9.1.1.0.1"}, "has ESX 9.1.1.0.1"),
        (ESX, {}, {"hosts": HOSTS[:1]}, "read 1 of 2"),
        (ESX, {}, {"hosts": [{**h, "esxiVersion": VERSION} for h in HOSTS]}, "every host"),
        (
            ESX,
            {},
            {"up": {"elements": [{"bundleId": BUNDLE, "status": "AVAILABLE",
                                  "resource": {"resourceId": "cl-2", "type": "CLUSTER"}}]}},
            "does not offer this bundle to cluster",
        ),
    ],
)
async def test_component_refusals(mock, make_client, case, extra, kw, why):
    text, routes = await run(mock, make_client, case, extra, **kw)
    assert text.startswith("Refused") and why in text, text
    assert sent(routes) == {}


async def test_failed_read_sends_nothing(mock, make_client):
    routes = prepare(mock, NSX)
    mock.get(f"{SDDC}/nsxt-clusters").mock(side_effect=httpx.ConnectError("down"))
    assert "not started" in await call(make_client, NSX[0], NSX[3])
    assert sent(routes) == {}


@pytest.mark.parametrize(
    "answer,why",
    [
        (
            {"return_value": httpx.Response(400, json={"errorCode": "BAD_SPEC", "message": "bad"})},
            "rejected the NSX manager upgrade in domain MGMT: POST /upgrades failed: HTTP 400 BAD_SPEC: bad",
        ),
        ({"return_value": httpx.Response(502)}, "may have started"),
        ({"side_effect": httpx.ReadTimeout("slow")}, "may have started"),
    ],
)
async def test_failed_post_says_if_it_may_have_started(mock, make_client, answer, why):
    prepare(mock, NSX)
    post = mock.post(f"{SDDC}/upgrades").mock(**answer)
    assert why in (await call(make_client, NSX[0], NSX[3])).replace("\n", " ")
    assert post.call_count == 1


async def test_options_lists_what_the_user_chooses_from(mock, make_client):
    prepare(mock, ESX)
    async with make_client() as c:
        out = (
            await c.call_tool(
                "sddc_upgrade_options", {"domain_id": DOMAIN, "target_version": "9.1.2.0"}
            )
        ).structured_content
    assert out["errors"] == []
    assert out["nsx"][0]["domains"] == ["MGMT", "WLD"]
    assert out["clusters"][0]["esx_versions"] == ["9.1.1.0.1", VERSION]
    assert out["images"] == [{"id": "img-1", "name": "image", "esx_version": VERSION}]


# ---- precheck --------------------------------------------------------------------------


def checks(*pairs):
    return [
        {"resourceName": i, "resourceId": i, "resourceType": t, "resourceVersion": "1",
         "checkSets": [{"checkSetId": f"cs-{i}"}]}
        for t, i in pairs
    ]


OFFERED = checks(("VCENTER", "vc-0"), ("NSX_T_MANAGER", "nsx-0"), ("CLUSTER", "cl-1"),
                 ("CLUSTER", "cl-2"))


@pytest.mark.parametrize(
    "case,args,rtype,rid",
    [
        (NSX, {"component": "NSX"}, "NSX_T_MANAGER", "nsx-0"),
        (RDU, {"component": "VCENTER"}, "VCENTER", "vc-0"),
        (ESX, {"component": "ESX", "cluster_id": "cl-1"}, "CLUSTER", "cl-1"),
    ],
)
@pytest.mark.parametrize("ids", [True, False])
async def test_precheck_finds_the_resource_by_its_id(mock, make_client, case, args, rtype, rid, ids):
    offered = OFFERED if ids else [{k: v for k, v in r.items() if k != "checkSets"} for r in OFFERED]
    routes = prepare(mock, case, query={"queryId": "q", "resources": offered})
    text = await call(make_client, "sddc_precheck", {"domain_id": DOMAIN, **args})
    assert "task-p" in text, text
    queries = [json.loads(x.request.content)["domains"][0]
               for x in mock.calls if x.request.url.path.endswith("check-sets/queries")]
    # The target is the component's build from its bundle, not the VCF release.
    assert queries[-1]["resources"] == [
        {"resourceType": rtype, "resourceId": rid, "resourceTargetVersion": VERSION}
    ]
    run = json.loads(routes["precheck"].calls[0].request.content)
    assert [(r["resourceType"], r["resourceId"]) for r in run["resources"]] == [(rtype, rid)]
    assert run["resources"][0]["checkSets"] == ([{"checkSetId": f"cs-{rid}"}] if ids else [{}])
    # metadata.targetVersion is the VCF release; the build would fail with HTTP 500 (#11).
    assert run["metadata"] == {"targetVersion": "9.1.2.0"}


async def test_precheck_refuses_a_component_that_is_not_next(mock, make_client):
    routes = prepare(mock, ESX, query={"queryId": "q", "resources": OFFERED})
    text = await call(make_client, "sddc_precheck", {"domain_id": DOMAIN, "component": "VCENTER"})
    assert text.startswith("Refused") and "no VCENTER bundle" in text and sent(routes) == {}


@pytest.mark.parametrize(
    "args,why",
    [
        ({"component": "ESX"}, "give cluster_id"),
        ({"component": "ESX", "cluster_id": "nope"}, "not a cluster id"),
        ({"component": "NSX"}, "Resource types offered: VCENTER"),
    ],
)
async def test_precheck_refusals(mock, make_client, args, why):
    case = NSX if args["component"] == "NSX" else ESX
    routes = prepare(mock, case, query={"queryId": "q", "resources": OFFERED[:1]})
    text = await call(make_client, "sddc_precheck", {"domain_id": DOMAIN, **args})
    assert text.startswith("Refused") and why in text and sent(routes) == {}
