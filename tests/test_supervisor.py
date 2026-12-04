import json

import httpx
import pytest
from conftest import DOMAIN, SDDC
from fastmcp import Client
from fastmcp.client.elicitation import ElicitResult

from vcf_lifecycle.config import BackupSettings
from vcf_lifecycle.server import build_server

VC = "https://vc01.test"
NS = f"{VC}/api/vcenter/namespace-management"
VIM = f"{VC}/sdk/vim25/9.1.2.0"
CL = "domain-c9"
COLLECTOR = "session[abc]def"
SUP = "sup-1"
CUR = "v1.34.9+vmware.1-vsc9.1.1.0-25712839"
TGT = "v1.34.11+vmware.5-vsc9.1.2.0-25946533"
OTHER = "v1.35.8+vmware.5-vsc9.1.2.0-25946533"
DOMAINS = {"elements": [{"id": DOMAIN, "name": "MGMT", "type": "MANAGEMENT", "status": "ACTIVE"}]}
VCENTERS = {
    "elements": [
        {"id": "vc-1", "fqdn": "vc01.test", "version": "9.1.2.0", "domain": {"id": DOMAIN}}
    ]
}
SUMMARY = {
    "items": [
        {
            "supervisor": SUP,
            "info": {
                "name": "supervisor-01",
                "config_status": "RUNNING",
                "kubernetes_status": "READY",
                "messages": [],
            },
        }
    ]
}
COMPAT = {
    "version": TGT,
    "compatibility": "COMPATIBLE_AND_DEGRADED",
    "capabilities": [
        {"name": "supports_multiple_vds_networks", "status": "SUPPORTED_AND_DEGRADED"},
        {"name": "x", "status": "UNSUPPORTED"},
    ],
}


def upgrade_info(state="READY", current=CUR, **extra):
    return {
        "state": state,
        "current_version": current,
        "available_versions": [OTHER, TGT],
        "messages": [],
        **extra,
    }


def cond(ctype, status="TRUE", severity=None, when="2026-12-03T21:00:00Z"):
    c = {
        "type": ctype,
        "status": status,
        "description": {"default_message": f"{ctype} check"},
        "messages": [{"default_message": f"{ctype} detail"}],
        "last_transition_time": when,
    }
    if severity:
        c["severity"] = severity
    return c


def precheck(status="SUCCEEDED", conditions=None, target=TGT):
    return {
        "precheck_results": [
            {"target_version": target, "status": status, "conditions": conditions or [cond("A")]}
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
        supervisor_poll_interval=0.001,
        supervisor_max_poll_failures=3,
    )


@pytest.fixture
def stall_server(fleet, sddc, avi):
    return build_server(
        fleet,
        sddc_client=sddc,
        avi_client=avi,
        backup_settings=BackupSettings(
            vcenter_username="administrator@vsphere.local", vcenter_password="vcpw", insecure=True
        ),
        supervisor_poll_interval=0.001,
        supervisor_max_poll_failures=3,
        supervisor_stall_seconds=0.0,
    )


def apply_task(key, state, started, completed=None, error=None):
    info = {
        "key": key,
        "descriptionId": "com.vmware.vcIntegrity.lifecycle.ClusterApplySolutionTask",
        "entityName": "MGMT-cl01",
        "state": state,
        "startTime": started,
        "completeTime": completed,
    }
    if error:
        info["error"] = {
            "_typeName": "ExtendedFault",
            "faultMessage": [{"key": "HealthCheckFailed", "message": error}],
        }
    return info


WCP_TASK = {
    "key": "task-1",
    "descriptionId": "com.vmware.wcp.upgrade",
    "entityName": "supervisor-01",
    "state": "running",
    "progress": 50,
    "startTime": "2026-12-03T20:00:00Z",
    "description": {"message": 'Namespaces cluster upgrade is in the "upgrade host" step.'},
}


def setup_vim(
    mock, ha="master", cluster_tasks=(), history=(), drs=(), overall="yellow", scan_error=None
):
    def get(url, body):
        return mock.get(url).mock(return_value=httpx.Response(200, json=body))

    get(f"{NS}/supervisors/{SUP}/topology", [{"zone": "z1", "clusters": [CL]}])
    get(
        f"{NS}/supervisors/{SUP}/conditions",
        [cond("ControlPlaneVMsDeployed"), cond("ComponentsConfigured", "FALSE")],
    )
    get(f"{VIM}/ClusterComputeResource/{CL}/host", [{"type": "HostSystem", "value": "host-1"}])
    get(f"{VIM}/ClusterComputeResource/{CL}/configurationEx", {"dasConfig": {"enabled": True}})
    get(f"{VIM}/ClusterComputeResource/{CL}/drsFault", list(drs))
    get(f"{VIM}/VirtualMachine/vm-9/name", "SupervisorControlPlaneVM (1)")
    get(
        f"{VC}/api/esx/settings/clusters/{CL}/software/compliance",
        {
            "hosts": {
                "host-1": {
                    "status": "NON_COMPLIANT",
                    "impact": "MAINTENANCE_MODE_REQUIRED",
                    "stage_status": "NOT_STAGED",
                    "notifications": {
                        "errors": [{"message": {"default_message": scan_error}}]
                        if scan_error
                        else []
                    },
                    "solutions": {
                        "com.vmware.vsphere-wcp": {
                            "status": "NON_COMPLIANT",
                            "current": {"version": "9.0.1.34.5.0-25606442"},
                            "target": {"version": "9.0.1.35.5.0-25865040"},
                        }
                    },
                }
            }
        },
    )
    get(f"{VIM}/HostSystem/host-1/name", "esx1.test")
    get(
        f"{VIM}/HostSystem/host-1/runtime",
        {"connectionState": "connected", "inMaintenanceMode": False, "dasHostState": {"state": ha}},
    )
    get(f"{VIM}/HostSystem/host-1/overallStatus", overall)
    get(
        f"{VIM}/HostSystem/host-1/configIssue",
        [{"fullFormattedMessage": "Unable to apply DRS resource settings on host esx1.test."}] * 2,
    )
    get(
        f"{VIM}/HostSystem/host-1/triggeredAlarmState",
        [{"alarm": {"value": "alarm-7"}, "overallStatus": "yellow"}],
    )
    get(f"{VIM}/Alarm/alarm-7/info", {"name": "vSphere HA host status"})
    refs = [{"type": "Task", "value": t["key"]} for t in cluster_tasks]
    get(f"{VIM}/ClusterComputeResource/{CL}/recentTask", refs)
    get(f"{VIM}/TaskManager/TaskManager/recentTask", [{"type": "Task", "value": "task-1"}])
    for t in [*cluster_tasks, WCP_TASK]:
        get(f"{VIM}/Task/{t['key']}/info", t)
    routes = {
        "collector": mock.post(f"{VIM}/TaskManager/TaskManager/CreateCollectorForTasks").mock(
            return_value=httpx.Response(
                200, json={"type": "TaskHistoryCollector", "value": COLLECTOR}
            )
        ),
        "next": mock.post(f"{VIM}/TaskHistoryCollector/{COLLECTOR}/ReadNextTasks").mock(
            side_effect=[httpx.Response(200, json=list(history)), httpx.Response(200, json=[])]
        ),
        "destroy": mock.post(f"{VIM}/TaskHistoryCollector/{COLLECTOR}/DestroyCollector").mock(
            return_value=httpx.Response(200)
        ),
    }
    get(f"{VIM}/TaskHistoryCollector/{COLLECTOR}/latestPage", [])
    return routes


def setup(mock, tasks=(), upgrade=None, checks=None, summary=SUMMARY, compat=COMPAT):
    def get(url, body):
        mock.get(url).mock(return_value=httpx.Response(200, json=body))

    get(f"{SDDC}/domains", DOMAINS)
    get(f"{SDDC}/vcenters", VCENTERS)
    get(f"{SDDC}/tasks", {"elements": list(tasks)})
    get(f"{SDDC}/upgrades", {"elements": []})
    mock.post(f"{VC}/api/session").mock(return_value=httpx.Response(201, json="sess-1"))
    get(f"{NS}/supervisors/summaries", summary)
    up = upgrade or upgrade_info()
    get(f"{NS}/software/supervisors/upgrades/{SUP}", up)
    get(f"{NS}/software/supervisors/upgrades", {"supervisors": [{"supervisor": SUP, **up}]})
    if checks is None:
        mock.get(f"{NS}/software/supervisors/{SUP}/prechecks").mock(
            return_value=httpx.Response(
                404, json={"messages": [{"default_message": "results not found"}]}
            )
        )
    else:
        get(f"{NS}/software/supervisors/{SUP}/prechecks", checks)
    setup_vim(mock)
    compat_route = mock.post(
        url__regex=rf"{NS}/software/supervisors/versions/[^/?]+\?.*action=check-compatibility.*"
    ).mock(return_value=httpx.Response(200, json=compat))
    return {
        "compat": compat_route,
        "run": mock.post(
            f"{NS}/software/supervisors/{SUP}/prechecks", params={"action": "run"}
        ).mock(return_value=httpx.Response(204)),
        "job": mock.post(f"{NS}/software/supervisors/upgrades/jobs/{SUP}").mock(
            return_value=httpx.Response(200, json="job-7")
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
        if tool.endswith(("_wait", "_status", "_wait_precheck")):
            return result.structured_content
        return result.content[0].text


ARGS = {"domain_id": DOMAIN, "supervisor_id": SUP, "target_version": TGT}


async def test_status_lists_versions_prechecks_and_compatibility(mock, server):
    routes = setup(mock, checks=precheck("WARNING", [cond("A"), cond("W", "FALSE", "WARNING")]))
    out = await call(server, "supervisor_status", {"domain_id": DOMAIN, "target_version": TGT})
    sup = out["supervisors"][0]
    assert out["vcenter"]["fqdn"] == "vc01.test"
    assert sup["name"] == "supervisor-01" and sup["current_version"] == CUR
    assert sup["available_versions"] == [OTHER, TGT]
    assert sup["prechecks"] == [
        {
            "target_version": TGT,
            "status": "WARNING",
            "errors": 0,
            "warnings": 1,
            "info": 0,
            "unknown": 0,
        }
    ]
    assert sup["compatibility"]["degraded_capabilities"] == ["supports_multiple_vds_networks"]
    req = routes["compat"].calls[0].request
    assert "v1.34.11%2Bvmware.5" in str(req.url) and req.url.params["supervisor"] == SUP
    assert out["errors"] == []


async def test_status_without_prechecks(mock, server):
    setup(mock)
    out = await call(server, "supervisor_status", {"domain_id": DOMAIN})
    assert out["supervisors"][0]["prechecks"] == []
    assert "compatibility" not in out["supervisors"][0]


@pytest.mark.parametrize("mode", ["legacy", "auto"])
async def test_precheck_runs_after_approval(mock, server, mode):
    routes = setup(mock)
    seen = []
    text = await call(server, "supervisor_precheck", ARGS, mode=mode, seen=seen)
    assert "supervisor_wait_precheck" in text and "since" in text
    assert json.loads(routes["run"].calls[0].request.content) == {"target_version": TGT}
    if mode == "legacy":
        assert "supervisor-01" in seen[0] and TGT in seen[0]
        assert "degraded: supports_multiple_vds_networks" in seen[0]


@pytest.mark.parametrize(
    ("kw", "args", "expected"),
    [
        ({}, {"target_version": "v9.9.9"}, "does not offer"),
        ({}, {"supervisor_id": "nope"}, "has no Supervisor 'nope'"),
        ({"upgrade": upgrade_info(current=TGT)}, {}, "already at"),
        ({"upgrade": upgrade_info(state="INPROGRESS")}, {}, "is upgrading"),
        ({"tasks": [{"id": "t", "name": "X", "status": "IN_PROGRESS"}]}, {}, "Refused"),
        (
            {
                "compat": {
                    "compatibility": "INCOMPATIBLE",
                    "incompatibility_reasons": [{"default_message": "ESX too old"}],
                }
            },
            {},
            "ESX too old",
        ),
    ],
)
async def test_precheck_refusals(mock, server, kw, args, expected):
    routes = setup(mock, **kw)
    text = await call(server, "supervisor_precheck", {**ARGS, **args})
    assert expected in text
    assert routes["run"].call_count == 0


async def test_wait_precheck_returns_findings(mock, server):
    setup(
        mock,
        checks=precheck(
            "ERROR",
            [
                cond("A"),
                cond("E", "FALSE", "ERROR"),
                cond("W", "FALSE", "WARNING"),
                cond("N", "FALSE"),
            ],
        ),
    )
    out = await call(
        server, "supervisor_wait_precheck", {**ARGS, "since": "2026-12-03T20:00:00+00:00"}
    )
    assert out["status"] == "ERROR"
    assert [e["type"] for e in out["errors"]] == ["E", "N"]
    assert [w["type"] for w in out["warnings"]] == ["W"]
    assert "note" not in out


async def test_wait_precheck_flags_a_stale_result(mock, server):
    setup(mock, checks=precheck("SUCCEEDED", [cond("A", when="2026-12-01T00:00:00Z")]))
    out = await call(
        server, "supervisor_wait_precheck", {**ARGS, "since": "2026-12-03T20:00:00+00:00"}
    )
    assert out["status"] == "SUCCEEDED"
    assert "earlier run" in out["note"]


async def test_wait_precheck_follows_running(mock, server):
    setup(mock)
    mock.get(f"{NS}/software/supervisors/{SUP}/prechecks").mock(
        side_effect=[
            httpx.Response(200, json=precheck("RUNNING")),
            httpx.Response(503),
            httpx.Response(
                200, json=precheck("SUCCEEDED", [cond("A", when="2026-12-01T00:00:00Z")])
            ),
        ]
    )
    out = await call(
        server, "supervisor_wait_precheck", {**ARGS, "since": "2026-12-03T20:00:00+00:00"}
    )
    assert out["status"] == "SUCCEEDED" and "note" not in out


@pytest.mark.parametrize("mode", ["legacy", "auto"])
async def test_upgrade_after_clean_precheck(mock, server, mode):
    routes = setup(mock, checks=precheck())
    seen = []
    text = await call(server, "supervisor_upgrade", ARGS, mode=mode, seen=seen)
    assert "Job id: job-7" in text
    assert json.loads(routes["job"].calls[0].request.content) == {"desired_version": TGT}
    if mode == "legacy":
        assert "Precheck: SUCCEEDED" in seen[0] and "no rollback" in seen[0]


async def test_upgrade_accepts_listed_warnings(mock, server):
    routes = setup(mock, checks=precheck("WARNING", [cond("W1", "FALSE", "WARNING")]))
    seen = []
    await call(server, "supervisor_upgrade", {**ARGS, "accept_warnings": ["W1"]}, seen=seen)
    assert json.loads(routes["job"].calls[0].request.content) == {
        "desired_version": TGT,
        "ignore_precheck_warnings": True,
    }
    assert "Accepted precheck warnings: W1" in seen[0]


@pytest.mark.parametrize(
    ("kw", "args", "expected"),
    [
        ({}, {}, "no precheck has run"),
        ({"checks": precheck(target=OTHER)}, {}, "no precheck has run"),
        ({"checks": precheck("ERROR", [cond("E", "FALSE", "ERROR")])}, {}, "1 errors"),
        ({"checks": precheck("RUNNING")}, {}, "is RUNNING"),
        ({"checks": precheck("WARNING", [cond("W1", "FALSE", "WARNING")])}, {}, "not accepted: W1"),
        (
            {
                "checks": precheck(
                    "WARNING", [cond("W1", "FALSE", "WARNING"), cond("W2", "FALSE", "WARNING")]
                )
            },
            {"accept_warnings": ["W1"]},
            "not accepted: W2",
        ),
        ({"checks": precheck(), "upgrade": upgrade_info(state="ERROR")}, {}, "not READY"),
        (
            {
                "checks": precheck(),
                "summary": {
                    "items": [
                        {
                            "supervisor": SUP,
                            "info": {"config_status": "ERROR", "kubernetes_status": "READY"},
                        }
                    ]
                },
            },
            {},
            "config_status ERROR",
        ),
    ],
)
async def test_upgrade_refusals(mock, server, kw, args, expected):
    routes = setup(mock, **kw)
    text = await call(server, "supervisor_upgrade", {**ARGS, **args})
    assert expected in text
    assert routes["job"].call_count == 0


@pytest.mark.parametrize("tool", ["supervisor_precheck", "supervisor_upgrade"])
async def test_decline_sends_nothing(mock, server, tool):
    routes = setup(mock, checks=precheck())
    text = await call(server, tool, ARGS, action="decline")
    assert "Nothing was sent" in text
    assert routes["run"].call_count == 0 and routes["job"].call_count == 0


async def test_upgrade_5xx_may_have_started(mock, server):
    routes = setup(mock, checks=precheck())
    routes["job"].mock(return_value=httpx.Response(500))
    text = await call(server, "supervisor_upgrade", ARGS)
    assert "may have" in text and "do not send it again" in text


async def test_wait_succeeds_when_ready_at_target(mock, server):
    setup(mock)
    mock.get(f"{NS}/software/supervisors/upgrades/{SUP}").mock(
        side_effect=[
            httpx.Response(200, json=upgrade_info()),
            httpx.Response(
                200,
                json=upgrade_info(
                    state="INPROGRESS",
                    upgrade_status={
                        "desired_version": TGT,
                        "progress": {"completed": 40, "total": 3},
                    },
                ),
            ),
            httpx.Response(503),
            httpx.Response(200, json=upgrade_info(current=TGT)),
        ]
    )
    out = await call(server, "supervisor_wait", ARGS)
    assert out["status"] == "SUCCEEDED"
    assert out["kubernetes_status"] == "READY"


async def test_wait_reports_failure(mock, server):
    setup(
        mock,
        upgrade=upgrade_info(
            state="ERROR",
            messages=[
                {"severity": "ERROR", "details": {"default_message": "control plane VM failed"}}
            ],
            upgrade_status={
                "desired_version": TGT,
                "components": [cond("ControlPlane", "FALSE", "ERROR")],
            },
        ),
    )
    out = await call(server, "supervisor_wait", ARGS)
    assert out["status"] == "FAILED"
    assert out["messages"] == ["control plane VM failed"]
    assert out["failed_components"][0]["type"] == "ControlPlane"


async def test_wait_unknown_when_nothing_starts(mock, server):
    setup(mock)
    out = await call(server, "supervisor_wait", ARGS)
    assert out["status"] == "UNKNOWN"
    assert "no upgrade started" in out["summary"]


async def test_wait_unhealthy_after_upgrade(mock, server):
    setup(
        mock,
        upgrade=upgrade_info(current=TGT),
        summary={
            "items": [
                {
                    "supervisor": SUP,
                    "info": {"config_status": "CONFIGURING", "kubernetes_status": "READY"},
                }
            ]
        },
    )
    out = await call(server, "supervisor_wait", ARGS)
    assert out["status"] == "UNHEALTHY"


INPROGRESS = upgrade_info(
    state="INPROGRESS",
    upgrade_status={
        "desired_version": TGT,
        "progress": {
            "total": 100,
            "completed": 50,
            "message": {
                "default_message": 'Namespaces cluster upgrade is in the "upgrade host" step.'
            },
        },
        "components": [cond("ManagementImageProxyConfig"), cond("Spherelet", "FALSE", "WARNING")],
        "messages": [],
    },
)
FAILED_APPLY = apply_task(
    "task-9",
    "error",
    "2026-12-03T21:00:00Z",
    "2026-12-03T21:20:00Z",
    "Health Check for 'esx1.test' failed",
)


async def test_status_shows_hosts_and_blockers(mock, server):
    setup(mock)
    setup_vim(
        mock,
        ha="uninitialized",
        drs=[
            {
                "reason": "vmAntiAffinityPolicy",
                "faultsByVm": [
                    {
                        "vm": {"value": "vm-9"},
                        "fault": [
                            {"faultstring": "No host is compatible with the virtual machine."}
                        ],
                    }
                ],
            }
        ],
    )
    out = await call(server, "supervisor_status", {"domain_id": DOMAIN})
    sup = out["supervisors"][0]
    assert [c["type"] for c in sup["conditions_not_ready"]] == ["ComponentsConfigured"]
    host = sup["clusters"][0]["hosts"][0]
    assert host["name"] == "esx1.test" and host["ha_state"] == "uninitialized"
    assert host["spherelet_current"] == "9.0.1.34.5.0-25606442"
    assert host["spherelet_target"] == "9.0.1.35.5.0-25865040"
    assert host["alarms"] == ["vSphere HA host status (yellow)"]
    assert any("Reconfigure for vSphere HA" in b for b in sup["blockers"])
    assert any(
        "vmAntiAffinityPolicy" in b and "SupervisorControlPlaneVM" in b for b in sup["blockers"]
    )
    assert "upgrade_progress" not in sup and "vlcm_tasks" not in sup["clusters"][0]
    assert out["errors"] == []


async def test_status_during_upgrade_reads_progress_and_history(mock, server):
    setup(mock, upgrade=INPROGRESS)
    routes = setup_vim(
        mock, history=[FAILED_APPLY, apply_task("task-10", "running", "2026-12-03T21:30:00Z")]
    )
    out = await call(server, "supervisor_status", {"domain_id": DOMAIN})
    sup = out["supervisors"][0]
    prog = sup["upgrade_progress"]
    assert prog["percent"] == 50 and "upgrade host" in prog["step"]
    assert prog["components"] == {"TRUE": 1, "FALSE": 1}
    assert [c["type"] for c in prog["components_not_ready"]] == ["Spherelet"]
    assert sup["upgrade_task"]["task"] == "task-1"
    cl = sup["clusters"][0]
    assert cl["failed_apply_attempts"] == 1 and len(cl["vlcm_tasks"]) == 2
    assert any("Health Check for 'esx1.test' failed" in b for b in sup["blockers"])
    spec = json.loads(routes["collector"].calls[0].request.content)["filter"]
    assert spec["entity"]["entity"]["value"] == CL
    assert spec["time"]["beginTime"].startswith("2026-12-03T20:00:00")
    assert routes["destroy"].call_count == 1
    assert out["errors"] == []


async def test_wait_precheck_adds_host_warnings(mock, server):
    setup(mock, checks=precheck("SUCCEEDED", [cond("A", when="2026-12-03T21:00:00Z")]))
    setup_vim(mock, ha="uninitialized")
    out = await call(
        server, "supervisor_wait_precheck", {**ARGS, "since": "2026-12-03T20:00:00+00:00"}
    )
    assert any("esx1.test" in w and "HA" in w for w in out["host_warnings"])


async def test_upgrade_approval_lists_host_warnings(mock, server):
    setup(mock, checks=precheck())
    setup_vim(mock, ha="uninitialized")
    seen = []
    await call(server, "supervisor_upgrade", ARGS, seen=seen)
    assert "Host warnings" in seen[0] and "esx1.test" in seen[0]


async def test_wait_stalls_on_failed_apply(mock, server):
    setup(mock, upgrade=INPROGRESS)
    failed = apply_task(
        "task-9",
        "error",
        "2099-01-01T00:00:00Z",
        "2099-01-01T00:10:00Z",
        "Health Check for 'esx1.test' failed",
    )
    setup_vim(mock, cluster_tasks=[failed], history=[failed])
    out = await call(server, "supervisor_wait", ARGS)
    assert out["status"] == "STALLED"
    assert "Health Check" in out["summary"]
    assert out["upgrade_progress"]["percent"] == 50
    assert out["clusters"][0]["hosts"][0]["name"] == "esx1.test"
    assert any("Health Check" in b for b in out["blockers"])


async def test_wait_ignores_apply_failures_before_it_started(mock, server):
    setup(mock)
    old = apply_task(
        "task-8", "error", "2026-01-01T00:00:00Z", "2026-01-01T00:10:00Z", "old failure"
    )
    setup_vim(mock, cluster_tasks=[old])
    mock.get(f"{NS}/software/supervisors/upgrades/{SUP}").mock(
        side_effect=[
            httpx.Response(200, json=INPROGRESS),
            httpx.Response(200, json=upgrade_info(current=TGT)),
        ]
    )
    out = await call(server, "supervisor_wait", ARGS)
    assert out["status"] == "SUCCEEDED"
    assert out["upgrade_progress"]["step"].startswith("Namespaces")


async def test_wait_stalls_when_progress_does_not_move(mock, stall_server):
    setup(mock, upgrade=INPROGRESS)
    setup_vim(mock)
    out = await call(stall_server, "supervisor_wait", ARGS)
    assert out["status"] == "STALLED" and "50%" in out["summary"]
    assert out["upgrade_task"]["task"] == "task-1"


async def test_status_flags_red_host_and_scan_error(mock, server):
    setup(mock)
    setup_vim(
        mock, overall="red", scan_error="An unknown error occurred while performing the operation."
    )
    out = await call(server, "supervisor_status", {"domain_id": DOMAIN})
    host = out["supervisors"][0]["clusters"][0]["hosts"][0]
    assert host["config_issues"] == ["Unable to apply DRS resource settings on host esx1.test."]
    blockers = out["supervisors"][0]["blockers"]
    assert any("overall status is red: Unable to apply DRS" in b for b in blockers)
    assert any("vLCM cannot check host esx1.test" in b and "unknown error" in b for b in blockers)
