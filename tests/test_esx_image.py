import json

import httpx
import pytest
from conftest import DOMAIN, SDDC
from fastmcp import Client
from fastmcp.client.elicitation import ElicitResult

from vcf_lifecycle.config import BackupSettings
from vcf_lifecycle.server import build_server

VC = "https://vc01.test"
ES = f"{VC}/api/esx/settings"
MOID = "domain-c9"
SW = f"{ES}/clusters/{MOID}/software"
DRAFTS = f"{SW}/drafts"
CUR = "9.1.1.0.25714478"
TGT = "9.1.2.0.25946735"
DOMAINS = {"elements": [{"id": DOMAIN, "name": "MGMT", "type": "MANAGEMENT", "status": "ACTIVE"}]}
VCENTERS = {
    "elements": [
        {"id": "vc-1", "fqdn": "vc01.test", "version": "9.1.2.0", "domain": {"id": DOMAIN}}
    ]
}
CLUSTER = {
    "id": "cl-1",
    "name": "MGMT-cl01",
    "status": "ACTIVE",
    "isImageBased": True,
    "domain": {"id": DOMAIN},
    "hosts": [{"id": "h1"}],
}
SOFTWARE = {
    "base_image": {"version": CUR},
    "components": {},
    "solutions": {"com.vmware.vsphere-wcp": {"version": "9.0.1.34.5.0-25606442"}},
}
VENDOR = {
    **SOFTWARE,
    "add_on": {"name": "DEL-ESXi", "version": "910.A00"},
    "components": {"nvme-drv": "1.0"},
}
LIBRARY = {
    "name": "esx-912-lib",
    "repositoryImageId": {"vCenterImageId": "img-77", "vCenterId": "vc-1"},
    "repositoryImageSoftware": {"baseImage": {"version": TGT}, "components": []},
}
SDDC_DEPOT = "https://sddcm.test/vmware/vcf/umds/patch-store/hostupdate/index.xml"
ONLINE = {
    "vcf-main": {
        "description": "vSphere ESXi patches via VCF Depot",
        "ownerdata": "fleet_esx_depot",
        "location": "http://localhost:1080/depot/PROD/COMP/ESX_HOST/main/vmw-depot-index.xml",
        "enabled": False,
    },
    "sddc": {
        "description": "SDDC Manager Unified Depot",
        "ownerdata": "sddc_manager_esx_depot",
        "location": SDDC_DEPOT,
        "enabled": True,
    },
}
QUERY_RUNNING = {
    "errors": [],
    "queryInfo": {"queryId": "q-1", "completed": False, "processing": True},
}
QUERY_DONE = {
    "errors": [],
    "queryInfo": {"queryId": "q-1", "completed": True},
    "result": {"elements": [LIBRARY]},
}
PERSONALITIES = {
    "elements": [
        {
            "personalityId": "p-1",
            "personalityName": "old",
            "softwareInfo": {"baseImage": {"version": CUR}},
        }
    ]
}


@pytest.fixture
def server(fleet, sddc, avi):
    return build_server(
        fleet,
        sddc_client=sddc,
        avi_client=avi,
        backup_settings=BackupSettings(
            vcenter_username="administrator@vsphere.local", vcenter_password="vcpw", insecure=True
        ),
        esx_poll_interval=0.001,
        esx_max_poll_failures=3,
    )


def setup(
    mock,
    tasks=(),
    software=SOFTWARE,
    bases=(CUR,),
    drafts=None,
    validate=None,
    cluster=CLUSTER,
    query=None,
    esx_bundle="SUCCESSFUL",
):
    def get(url, body, **kw):
        mock.get(url, **kw).mock(return_value=httpx.Response(200, json=body))

    get(f"{SDDC}/domains", DOMAINS)
    get(f"{SDDC}/vcenters", VCENTERS)
    get(f"{SDDC}/clusters", {"elements": [cluster]})
    get(f"{SDDC}/tasks", {"elements": list(tasks)})
    get(f"{SDDC}/upgrades", {"elements": []})
    get(f"{SDDC}/personalities", PERSONALITIES)
    get(
        f"{SDDC}/bundles",
        {
            "elements": [
                {
                    "id": "b-esx",
                    "version": "9.1.2-25946735",
                    "downloadStatus": esx_bundle,
                    "components": [{"type": "HOST", "toVersion": TGT}],
                },
                {
                    "id": "b-vc",
                    "version": "9.1.2-25946533",
                    "downloadStatus": "SUCCESSFUL",
                    "components": [{"type": "VCENTER", "toVersion": "9.1.2.0.25946533"}],
                },
            ]
        },
    )
    get(f"{SDDC}/hosts", {"elements": [{"id": "h1", "fqdn": "esx1.test", "esxiVersion": CUR}]})
    mock.post(f"{VC}/api/session").mock(return_value=httpx.Response(201, json="sess-1"))
    get(f"{VC}/api/vcenter/cluster", [{"cluster": MOID, "name": "MGMT-cl01"}])
    get(SW, software)
    get(DRAFTS, drafts or {})
    get(f"{ES}/depot-content/base-images", [{"version": b} for b in bases])
    get(
        f"{ES}/depot-content/add-ons",
        [{"name": "DEL-ESXi", "versions": [{"version": "910.A00"}, {"version": "912.A00"}]}],
    )
    get(f"{ES}/depot-content/components", [{"name": "nvme-drv", "versions": [{"version": "1.0"}]}])
    get(f"{ES}/depots/online", ONLINE)
    get(
        f"{ES}/depots/sync-schedule",
        {"schedule": {"type": "DAILY", "hour": 20, "minute": 40}, "enabled": True},
    )
    get(
        f"{VC}/api/cis/tasks/sync-1",
        {"status": "SUCCEEDED", "start_time": "t0", "end_time": "t1"},
    )
    get(
        f"{SDDC}/clusters/cl-1/image-compliance",
        {
            "status": "COMPLIANT",
            "clusterImage": {"name": "img-911"},
            "imageComplianceDetails": [],
            "timestamp": "2026-12-03T20:00:00Z",
        },
    )
    get(
        f"{SDDC}/system/settings/depot/depot-sync-info",
        {"syncStatus": "SUCCEEDED", "lastSyncCompletionTimestamp": "2026-12-03T19:00:00Z"},
    )
    queries = mock.post(f"{SDDC}/vcenters/repository-images/queries").mock(
        return_value=httpx.Response(202, json=query or QUERY_RUNNING)
    )
    get(f"{SDDC}/vcenters/repository-images/queries/q-1", QUERY_DONE)
    get(
        f"{VC}/api/cis/tasks/val-1",
        validate or {"status": "SUCCEEDED", "result": {"notifications": {}}},
    )
    get(
        f"{VC}/api/cis/tasks/com-1",
        {"status": "SUCCEEDED", "service": "s", "operation": "commit", "result": "7"},
    )
    return {
        "create": mock.post(DRAFTS).mock(return_value=httpx.Response(200, json="d-1")),
        "base": mock.put(f"{DRAFTS}/d-1/software/base-image").mock(
            return_value=httpx.Response(204)
        ),
        "add_on": mock.put(f"{DRAFTS}/d-1/software/add-on").mock(return_value=httpx.Response(204)),
        "components": mock.patch(f"{DRAFTS}/d-1/software/components").mock(
            return_value=httpx.Response(204)
        ),
        "validate": mock.post(f"{DRAFTS}/d-1", params={"action": "validate"}).mock(
            return_value=httpx.Response(202, json="val-1")
        ),
        "commit": mock.post(f"{DRAFTS}/d-1", params={"action": "commit"}).mock(
            return_value=httpx.Response(202, json="com-1")
        ),
        "delete": mock.delete(f"{DRAFTS}/d-1").mock(return_value=httpx.Response(204)),
        "sync": mock.patch(f"{SDDC}/system/host-bundle-depot").mock(
            return_value=httpx.Response(202, json={"id": "task-5", "status": "IN_PROGRESS"})
        ),
        "queries": queries,
        "vlcm_sync": mock.post(f"{ES}/depots", params={"action": "sync"}).mock(
            return_value=httpx.Response(202, json="sync-1")
        ),
        "import": mock.post(f"{SDDC}/personalities").mock(
            return_value=httpx.Response(202, json={"id": "task-9", "status": "IN_PROGRESS"})
        ),
    }


async def call(server, tool, args, action="accept", seen=None):
    async def handler(message, response_type, params, context):
        if seen is not None:
            seen.append(message)
        if action != "accept":
            return ElicitResult(action=action)
        props = (params.requested_schema or {}).get("properties", {})
        return ElicitResult(action=action, content={"value": True} if props else {})

    async with Client(server, elicitation_handler=handler) as c:
        result = await c.call_tool(tool, args)
        if tool.endswith(("_wait", "_status")):
            return result.structured_content
        return result.content[0].text


BUILD = {"domain_id": DOMAIN, "cluster_id": "cl-1", "target_version": TGT}


async def test_status_reads_sddc_manager_first(mock, server):
    failed = {
        "id": "u1",
        "name": "Downloading Esx metadata, vibs and vendor add-ons",
        "type": "UMDS_SYNC",
        "status": "FAILED",
        "errors": [{"message": "Failed to execute UMDS command"}],
    }
    routes = setup(mock, tasks=[failed], software=VENDOR)
    out = await call(server, "esx_image_status", {"domain_id": DOMAIN, "target_version": TGT})
    row = out["clusters"][0]
    assert row["hosts"] == {"esx1.test": CUR}
    assert row["compliance"]["status"] == "COMPLIANT" and row["compliance"]["image"] == "img-911"
    assert row["vcenter_cluster"] == MOID
    assert row["image"]["base_image"] == CUR
    assert row["image"]["add_on"] == {"name": "DEL-ESXi", "version": "910.A00"}
    assert row["at_target"] is False
    assert row["add_on_in_depot"] == ["910.A00", "912.A00"]
    assert row["components_in_depot"] == {"nvme-drv": ["1.0"]}
    assert row["drafts"] == []
    assert out["target_in_depot"] is False
    assert out["sddc_depot_sync"]["syncStatus"] == "SUCCEEDED"
    assert out["umds_sync_failures"][0]["errors"] == ["Failed to execute UMDS command"]
    assert "esx_vlcm_sync" in out["umds_sync_note"]
    assert [d["id"] for d in out["vlcm_depots"]] == ["sddc", "vcf-main"]
    assert out["vlcm_depots"][0] == {
        "id": "sddc",
        "location": SDDC_DEPOT,
        "enabled": True,
        "description": "SDDC Manager Unified Depot",
        "owner": "sddc_manager_esx_depot",
    }
    assert out["vlcm_sync_schedule"]["schedule"]["type"] == "DAILY"
    assert out["sddc_images"][0]["at_target"] is False
    lib = out["library_images"][0]
    assert lib["vcenter_image_id"] == "img-77" and lib["at_target"] is True
    assert json.loads(routes["queries"].calls[0].request.content) == {"vCenterIds": ["vc-1"]}
    assert out["errors"] == []


async def test_status_compliance_not_computed_and_9_1_query_status(mock, server):
    setup(
        mock,
        query={
            "errors": [],
            "queryInfo": {"status": "COMPLETED", "queryId": "q-2"},
            "result": {"elements": [LIBRARY]},
        },
    )
    mock.get(f"{SDDC}/clusters/cl-1/image-compliance").mock(
        return_value=httpx.Response(404, json={"errorCode": "CLUSTER_IMAGE_COMPLIANCE_NOT_FOUND"})
    )
    out = await call(server, "esx_image_status", {"domain_id": DOMAIN, "target_version": TGT})
    assert out["clusters"][0]["compliance"] == {"status": "NOT_COMPUTED"}
    assert out["library_images"][0]["name"] == "esx-912-lib"
    assert out["errors"] == []


async def test_build_sets_base_image_validates_and_commits(mock, server):
    routes = setup(mock, bases=(CUR, TGT))
    seen = []
    text = await call(server, "esx_image_build", BUILD, seen=seen)
    assert "com-1" in text and "esx_image_wait" in text
    assert json.loads(routes["base"].calls[0].request.content) == {"version": TGT}
    assert routes["add_on"].call_count == 0 and routes["components"].call_count == 0
    assert routes["validate"].calls[0].request.url.params["vmw-task"] == "true"
    assert routes["commit"].call_count == 1 and routes["delete"].call_count == 0
    assert "NON-COMPLIANT" in seen[0] and f"{CUR} -> {TGT}" in seen[0]


async def test_build_with_new_add_on(mock, server):
    routes = setup(mock, bases=(CUR, TGT), software=VENDOR)
    args = {**BUILD, "add_on": {"name": "DEL-ESXi", "version": "912.A00"}}
    await call(server, "esx_image_build", args)
    assert json.loads(routes["add_on"].calls[0].request.content) == {
        "name": "DEL-ESXi",
        "version": "912.A00",
    }


async def test_build_deletes_draft_when_validation_fails(mock, server):
    bad = {
        "status": "SUCCEEDED",
        "result": {
            "notifications": {"errors": [{"message": {"default_message": "add-on not compatible"}}]}
        },
    }
    routes = setup(mock, bases=(CUR, TGT), validate=bad)
    text = await call(server, "esx_image_build", BUILD)
    assert "not committed" in text and "add-on not compatible" in text
    assert routes["delete"].call_count == 1 and routes["commit"].call_count == 0


async def test_build_warnings_need_acceptance(mock, server):
    warn = {
        "status": "SUCCEEDED",
        "result": {"notifications": {"warnings": [{"message": {"default_message": "w1"}}]}},
    }
    routes = setup(mock, bases=(CUR, TGT), validate=warn)
    text = await call(server, "esx_image_build", BUILD)
    assert "accept_warnings" in text and routes["commit"].call_count == 0
    text = await call(server, "esx_image_build", {**BUILD, "accept_warnings": True})
    assert routes["commit"].call_count == 1 and "w1" in text


@pytest.mark.parametrize(
    ("kw", "args", "expected"),
    [
        ({}, {}, "not in vCenter's depot"),
        (
            {"bases": (CUR, TGT), "software": {**SOFTWARE, "base_image": {"version": TGT}}},
            {},
            "already has",
        ),
        (
            {"bases": (CUR, TGT), "drafts": {"d-0": {"metadata": {"owner": "bob"}}}},
            {},
            "open image draft",
        ),
        ({"bases": (CUR, TGT)}, {"add_on": {"name": "DEL-ESXi", "version": "999"}}, "no add-on"),
        ({"bases": (CUR, TGT)}, {"components": {"x": "1"}}, "does not have these components"),
        (
            {"bases": (CUR, TGT), "tasks": [{"id": "t", "name": "X", "status": "IN_PROGRESS"}]},
            {},
            "Refused",
        ),
        (
            {"bases": (CUR, TGT), "cluster": {**CLUSTER, "isImageBased": False}},
            {},
            "not image based",
        ),
        ({"bases": (CUR, TGT)}, {"cluster_id": "nope"}, "not a cluster id"),
    ],
)
async def test_build_refusals(mock, server, kw, args, expected):
    routes = setup(mock, **kw)
    text = await call(server, "esx_image_build", {**BUILD, **args})
    assert expected in text
    assert routes["create"].call_count == 0


async def test_build_declined_sends_nothing(mock, server):
    routes = setup(mock, bases=(CUR, TGT))
    text = await call(server, "esx_image_build", BUILD, action="decline")
    assert "not started" in text and routes["create"].call_count == 0


async def test_depot_sync_runs_sddc_umds_sync(mock, server):
    routes = setup(mock)
    seen = []
    text = await call(
        server, "esx_depot_sync", {"domain_id": DOMAIN, "target_version": TGT}, seen=seen
    )
    assert "task-5" in text and "sddc_wait" in text and "esx_vlcm_sync" in text
    assert json.loads(routes["sync"].calls[0].request.content) == {"action": "SYNC"}
    assert "UMDS" in seen[0] and "SUCCEEDED" in seen[0]


async def test_vlcm_sync_runs_task_and_reports_depot(mock, server):
    routes = setup(mock)
    # The base image list is read before the approval and again after the sync.
    route = mock.get(f"{ES}/depot-content/base-images")
    route.mock(
        side_effect=lambda _: httpx.Response(
            200,
            json=[{"version": CUR}]
            + ([{"version": TGT}] if routes["vlcm_sync"].call_count else []),
        )
    )
    seen = []
    text = await call(
        server, "esx_vlcm_sync", {"domain_id": DOMAIN, "target_version": TGT}, seen=seen
    )
    assert routes["vlcm_sync"].call_count == 1
    req = routes["vlcm_sync"].calls[0].request
    assert req.url.params["vmw-task"] == "true"
    assert "finished SUCCEEDED" in text and "target_in_depot: true" in text
    assert f"ESX {TGT} is not in vLCM's depot" in seen[0] and SDDC_DEPOT in seen[0]


async def test_vlcm_sync_target_still_missing(mock, server):
    setup(mock)
    text = await call(server, "esx_vlcm_sync", {"domain_id": DOMAIN, "target_version": TGT})
    assert "target_in_depot: false" in text and CUR in text


async def test_vlcm_sync_declined_sends_nothing(mock, server):
    routes = setup(mock)
    text = await call(server, "esx_vlcm_sync", {"domain_id": DOMAIN}, action="decline")
    assert "not started" in text and routes["vlcm_sync"].call_count == 0


async def test_depot_sync_already_running(mock, server):
    routes = setup(mock)
    routes["sync"].mock(return_value=httpx.Response(409, json={"errorCode": "SYNC_RUNNING"}))
    text = await call(server, "esx_depot_sync", {"domain_id": DOMAIN})
    assert "already running" in text


async def test_depot_sync_refused_when_target_present(mock, server):
    routes = setup(mock, bases=(CUR, TGT))
    text = await call(server, "esx_depot_sync", {"domain_id": DOMAIN, "target_version": TGT})
    assert "already in vCenter's depot" in text and routes["sync"].call_count == 0


async def test_status_shows_esx_bundle(mock, server):
    setup(mock, esx_bundle="PENDING")
    out = await call(server, "esx_image_status", {"domain_id": DOMAIN, "target_version": TGT})
    assert out["esx_bundles"] == [
        {"id": "b-esx", "version": "9.1.2-25946735", "download_status": "PENDING"}
    ]


@pytest.mark.parametrize(
    ("status", "expect"),
    [("PENDING", "sddc_download"), ("IN_PROGRESS", "sddc_wait_download")],
)
async def test_depot_sync_refused_until_bundle_downloaded(mock, server, status, expect):
    routes = setup(mock, esx_bundle=status)
    text = await call(server, "esx_depot_sync", {"domain_id": DOMAIN, "target_version": TGT})
    assert text.startswith("Refused") and "b-esx" in text and expect in text
    assert routes["sync"].call_count == 0


async def test_wait_returns_task_result(mock, server):
    setup(mock)
    out = await call(server, "esx_image_wait", {"domain_id": DOMAIN, "task_id": "com-1"})
    assert out["status"] == "SUCCEEDED" and out["result"] == "7"


async def test_wait_reports_failure(mock, server):
    setup(mock)
    mock.get(f"{VC}/api/cis/tasks/bad").mock(
        return_value=httpx.Response(
            200,
            json={
                "status": "FAILED",
                "error": {"messages": [{"default_message": "depot unreachable"}]},
            },
        )
    )
    out = await call(server, "esx_image_wait", {"domain_id": DOMAIN, "task_id": "bad"})
    assert out["status"] == "FAILED" and out["errors"] == ["depot unreachable"]


async def test_import_cluster_image_through_sddc_manager(mock, server):
    routes = setup(mock, software={**SOFTWARE, "base_image": {"version": TGT}})
    args = {"domain_id": DOMAIN, "cluster_id": "cl-1", "name": "esx-912", "expected_version": TGT}
    text = await call(server, "esx_image_import", args)
    assert "task-9" in text and "sddc_wait" in text
    assert json.loads(routes["import"].calls[0].request.content) == {
        "name": "esx-912",
        "uploadMode": "REFERRED",
        "uploadSpecReferredMode": {"vCenterId": "vc-1", "clusterId": "cl-1"},
    }


async def test_import_library_image(mock, server):
    routes = setup(mock, query=QUERY_DONE)
    args = {
        "domain_id": DOMAIN,
        "vcenter_image_id": "img-77",
        "name": "esx-912",
        "expected_version": TGT,
    }
    text = await call(server, "esx_image_import", args)
    assert "task-9" in text
    assert json.loads(routes["import"].calls[0].request.content)["uploadSpecReferredMode"] == {
        "vCenterId": "vc-1",
        "vCenterImageId": "img-77",
    }


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        ({"cluster_id": "cl-1", "name": "esx-912", "expected_version": TGT}, f"has ESX {CUR}"),
        ({"cluster_id": "cl-1", "name": "old"}, "already has a cluster image named"),
        ({"name": "x"}, "exactly one of"),
        ({"cluster_id": "cl-1", "vcenter_image_id": "img-77", "name": "x"}, "exactly one of"),
        ({"vcenter_image_id": "nope", "name": "x"}, "has no image 'nope'"),
        ({"cluster_id": "cl-1", "name": " "}, "give the image a name"),
    ],
)
async def test_import_refusals(mock, server, args, expected):
    routes = setup(mock)
    text = await call(server, "esx_image_import", {"domain_id": DOMAIN, **args})
    assert expected in text and routes["import"].call_count == 0
