import json

import httpx
import pytest
from conftest import DOMAIN, SDDC
from fastmcp import Client
from fastmcp.client.elicitation import ElicitResult

from vcf_lifecycle.config import BackupSettings
from vcf_lifecycle.server import build_server

VC = "https://vc01.test"
NSX = "https://nsx01.test"
VC_BACKUP = f"{VC}/api/appliance/recovery/backup"
NSX_BACKUPS = f"{NSX}/api/v1/cluster/backups"
DOMAINS = {"elements": [{"id": DOMAIN, "name": "MGMT", "type": "MANAGEMENT", "status": "ACTIVE"}]}
VCENTERS = {
    "elements": [
        {"id": "vc-1", "fqdn": "vc01.test", "version": "9.1.1.0.1", "domain": {"id": DOMAIN}}
    ]
}
NSXS = {
    "elements": [
        {"id": "nsx-1", "vipFqdn": "nsx01.test", "version": "9.1.1.0.2", "domains": [{"id": DOMAIN}]}
    ]
}
SDDC_BACKUP = {
    "backupLocations": [
        {
            "server": "sddc.test",
            "port": 22,
            "protocol": "SFTP",
            "username": "backup",
            "directoryPath": "/nfs/backup/",
        }
    ]
}
PARTS = [
    {"id": "supervisors", "optional": True, "selected_by_default": True},
    {"id": "seat", "optional": True, "selected_by_default": True},
    {"id": "common", "optional": False, "selected_by_default": True},
    {"id": "extra", "optional": True, "selected_by_default": False},
]
NSX_CONFIG = {
    "backup_enabled": True,
    "remote_file_server": {"server": "store.test", "directory_path": "/nsx", "port": 22},
}
OLD = {"backup_id": "b-old", "start_time": 1000, "end_time": 2000, "success": True}
NEW = {"backup_id": "b-new", "start_time": 5000, "end_time": 6000, "success": True}


def settings(password="locpw"):
    return BackupSettings(
        vcenter_username="administrator@vsphere.local",
        vcenter_password="vcpw",
        nsx_password="nsxpw",
        location_password=password,
        insecure=True,
    )


@pytest.fixture
def server(fleet, sddc, avi):
    return build_server(
        fleet,
        sddc_client=sddc,
        avi_client=avi,
        backup_settings=settings(),
        backup_poll_interval=0.001,
        backup_max_poll_failures=3,
    )


def setup(mock, tasks=(), jobs=None, backup=SDDC_BACKUP):
    def get(url, body):
        mock.get(url).mock(return_value=httpx.Response(200, json=body))

    get(f"{SDDC}/domains", DOMAINS)
    get(f"{SDDC}/vcenters", VCENTERS)
    get(f"{SDDC}/nsxt-clusters", NSXS)
    get(f"{SDDC}/tasks", {"elements": list(tasks)})
    get(f"{SDDC}/upgrades", {"elements": []})
    get(f"{SDDC}/system/backup-configuration", backup)
    mock.post(f"{VC}/api/session").mock(return_value=httpx.Response(201, json="sess-1"))
    get(f"{VC_BACKUP}/job/details", jobs or {})
    get(f"{VC_BACKUP}/parts", PARTS)
    get(f"{VC_BACKUP}/schedules", {})
    get(f"{NSX_BACKUPS}/config", NSX_CONFIG)
    get(f"{NSX_BACKUPS}/status", {"operation_type": "none"})
    get(f"{NSX_BACKUPS}/history", {"cluster_backup_statuses": [OLD], "node_backup_statuses": [OLD]})
    return {
        "vc": mock.post(f"{VC_BACKUP}/job").mock(
            return_value=httpx.Response(
                200, json={"id": "20261203-1", "state": "INPROGRESS", "messages": [], "progress": 0}
            )
        ),
        "nsx": mock.post(f"{NSX}/api/v1/cluster", params={"action": "backup_to_remote"}).mock(
            return_value=httpx.Response(200)
        ),
    }


async def call(server, tool, args, action="accept", mode="legacy", seen=None):
    async def handler(message, response_type, params, context):
        if seen is not None:
            seen.append(message)
        if action != "accept":
            return ElicitResult(action=action)
        props = (params.requested_schema or {}).get("properties", {})
        return ElicitResult(action=action, content={"value": True} if props else {})

    async with Client(server, mode=mode, elicitation_handler=handler) as c:
        result = await c.call_tool(tool, args)
        return result.structured_content if tool.endswith(("_wait", "_status")) else (
            result.content[0].text
        )


@pytest.mark.parametrize("mode", ["legacy", "auto"])
async def test_vcenter_backup_defaults_to_sddc_location(mock, server, mode):
    routes = setup(mock)
    seen = []
    text = await call(server, "vcenter_backup", {"domain_id": DOMAIN}, mode=mode, seen=seen)
    assert "Job id: 20261203-1" in text
    body = json.loads(routes["vc"].calls[0].request.content)
    assert body["location_type"] == "SFTP"
    assert body["location"].startswith("sftp://sddc.test:22/nfs/backup/vc01.test/M_9.1.1.0.1_")
    assert body["location_user"] == "backup"
    assert body["location_password"] == "locpw"
    assert body["parts"] == ["supervisors", "seat", "common"]
    assert routes["vc"].calls[0].request.headers["vmware-api-session-id"] == "sess-1"
    if mode == "legacy":
        assert "SDDC Manager appliance itself" in seen[0]
        assert "locpw" not in seen[0]


async def test_vcenter_backup_custom_location_and_parts(mock, server):
    routes = setup(mock)
    seen = []
    await call(
        server,
        "vcenter_backup",
        {
            "domain_id": DOMAIN,
            "location": "nfs://store.test/exports/vc/",
            "parts": ["seat"],
        },
        seen=seen,
    )
    body = json.loads(routes["vc"].calls[0].request.content)
    assert body["location_type"] == "NFS"
    assert body["location"].startswith("nfs://store.test/exports/vc/vc01.test/M_")
    assert "location_user" not in body and "location_password" not in body
    assert body["parts"] == ["common", "seat"]
    assert "SDDC Manager appliance itself" not in seen[0]


@pytest.mark.parametrize(
    ("args", "kw", "expected"),
    [
        ({"location": "ftp:/nohost"}, {}, "not a backup location URL"),
        ({"parts": ["bogus"]}, {}, "no backup part bogus"),
        ({}, {"backup": {"backupLocations": []}}, "no backup location"),
        ({}, {"jobs": {"j-9": {"status": "RUNNING"}}}, "j-9 is still running"),
        ({}, {"tasks": [{"id": "t", "name": "X", "status": "IN_PROGRESS"}]}, "Refused"),
    ],
)
async def test_vcenter_backup_refusals(mock, server, args, kw, expected):
    routes = setup(mock, **kw)
    text = await call(server, "vcenter_backup", {"domain_id": DOMAIN, **args})
    assert expected in text
    assert routes["vc"].call_count == 0


async def test_vcenter_backup_needs_location_password(mock, fleet, sddc, avi):
    server = build_server(fleet, sddc_client=sddc, avi_client=avi, backup_settings=settings(""))
    routes = setup(mock)
    text = await call(server, "vcenter_backup", {"domain_id": DOMAIN})
    assert "VCF_BACKUP_LOCATION_PASSWORD" in text
    assert routes["vc"].call_count == 0


@pytest.mark.parametrize("action", ["decline", "cancel"])
@pytest.mark.parametrize("tool", ["vcenter_backup", "nsx_backup"])
async def test_decline_sends_nothing(mock, server, tool, action):
    routes = setup(mock)
    text = await call(server, tool, {"domain_id": DOMAIN}, action=action)
    assert "Nothing was sent" in text
    assert routes["vc"].call_count == routes["nsx"].call_count == 0


async def test_vcenter_backup_rejected_shows_vapi_message(mock, server):
    routes = setup(mock)
    routes["vc"].mock(
        return_value=httpx.Response(
            400, json={"messages": [{"default_message": "Location is not empty", "id": "x"}]}
        )
    )
    text = await call(server, "vcenter_backup", {"domain_id": DOMAIN})
    assert "vCenter rejected the backup" in text and "Location is not empty" in text


async def test_vcenter_backup_wait(mock, server):
    setup(mock)

    def job(state, progress):
        return httpx.Response(200, json={"id": "j1", "state": state, "progress": progress})

    mock.get(f"{VC_BACKUP}/job/j1").mock(
        side_effect=[job("INPROGRESS", 10), httpx.Response(503), job("SUCCEEDED", 100)]
    )
    details = mock.get(f"{VC_BACKUP}/job/details").mock(
        return_value=httpx.Response(
            200, json={"j1": {"location": "sftp://x/y", "size": 123, "duration": 60}}
        )
    )
    out = await call(server, "vcenter_backup_wait", {"domain_id": DOMAIN, "job_id": "j1"})
    assert out["status"] == "SUCCEEDED"
    assert out["size"] == 123 and out["location"] == "sftp://x/y"
    assert details.calls.last.request.url.params["jobs"] == "j1"


async def test_vcenter_backup_wait_failed(mock, server):
    setup(mock)
    mock.get(f"{VC_BACKUP}/job/j1").mock(
        return_value=httpx.Response(
            200,
            json={"id": "j1", "state": "FAILED", "messages": [{"default_message": "disk full"}]},
        )
    )
    out = await call(server, "vcenter_backup_wait", {"domain_id": DOMAIN, "job_id": "j1"})
    assert out["status"] == "FAILED"
    assert out["messages"] == ["disk full"]


async def test_nsx_backup_and_wait(mock, server):
    routes = setup(mock)
    seen = []
    text = await call(server, "nsx_backup", {"domain_id": DOMAIN}, seen=seen)
    assert "previous_backup_id 'b-old'" in text
    assert routes["nsx"].call_count == 1
    assert "store.test:/nsx" in seen[0]
    assert routes["nsx"].calls[0].request.headers["authorization"].startswith("Basic ")

    mock.get(f"{NSX_BACKUPS}/status").mock(
        side_effect=[
            httpx.Response(200, json={"operation_type": "backup", "current_step": "CLUSTER"}),
            httpx.Response(200, json={"operation_type": "none"}),
        ]
    )
    mock.get(f"{NSX_BACKUPS}/history").mock(
        return_value=httpx.Response(
            200,
            json={"cluster_backup_statuses": [OLD, NEW], "node_backup_statuses": [NEW]},
        )
    )
    out = await call(
        server, "nsx_backup_wait", {"domain_id": DOMAIN, "previous_backup_id": "b-old"}
    )
    assert out["status"] == "SUCCEEDED" and out["backup_id"] == "b-new"


async def test_nsx_backup_wait_reports_failed_node(mock, server):
    setup(mock)
    bad = {**NEW, "success": False, "error_message": "sftp refused"}
    mock.get(f"{NSX_BACKUPS}/history").mock(
        return_value=httpx.Response(
            200, json={"cluster_backup_statuses": [NEW], "node_backup_statuses": [bad]}
        )
    )
    out = await call(
        server, "nsx_backup_wait", {"domain_id": DOMAIN, "previous_backup_id": "b-old"}
    )
    assert out["status"] == "FAILED"
    assert out["errors"] == ["node: sftp refused"]


async def test_nsx_backup_refuses_while_running(mock, server):
    routes = setup(mock)
    mock.get(f"{NSX_BACKUPS}/status").mock(
        return_value=httpx.Response(200, json={"operation_type": "backup"})
    )
    text = await call(server, "nsx_backup", {"domain_id": DOMAIN})
    assert "already running" in text
    assert routes["nsx"].call_count == 0


async def test_backup_status(mock, server):
    setup(
        mock,
        jobs={
            "a": {"status": "SUCCEEDED", "end_time": "2026-01-01T00:00:00Z", "size": 1},
            "b": {"status": "SUCCEEDED", "end_time": "2026-02-01T00:00:00.000Z", "size": 2},
            "c": {"status": "FAILED", "end_time": "2026-03-01T00:00:00Z"},
        },
    )
    out = await call(server, "backup_status", {"domain_id": DOMAIN})
    assert out["errors"] == []
    assert out["sddc_backup_location"]["server"] == "sddc.test"
    assert out["vcenter"]["last_succeeded"]["job_id"] == "b"
    assert out["nsx"]["last_succeeded"]["backup_id"] == "b-old"
    assert out["nsx"]["target"] == {"server": "store.test", "directory": "/nsx"}


async def test_backup_status_lists_failed_reads(mock, server):
    setup(mock)
    mock.post(f"{VC}/api/session").mock(return_value=httpx.Response(401))
    out = await call(server, "backup_status", {"domain_id": DOMAIN})
    assert out["vcenter"] is None
    assert any("login failed: HTTP 401" in e for e in out["errors"])
    assert out["nsx"] is not None
