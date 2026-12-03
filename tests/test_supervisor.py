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
SUP = "sup-1"
CUR = "v1.34.9+vmware.1-vsc9.1.1.0-25712839"
TGT = "v1.34.11+vmware.5-vsc9.1.2.0-25946533"
OTHER = "v1.35.8+vmware.5-vsc9.1.2.0-25946533"
DOMAINS = {"elements": [{"id": DOMAIN, "name": "MGMT", "type": "MANAGEMENT", "status": "ACTIVE"}]}
VCENTERS = {
    "elements": [{"id": "vc-1", "fqdn": "vc01.test", "version": "9.1.2.0", "domain": {"id": DOMAIN}}]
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
        {"target_version": TGT, "status": "WARNING", "errors": 0, "warnings": 1, "info": 0, "unknown": 0}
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
            {"compat": {"compatibility": "INCOMPATIBLE", "incompatibility_reasons": [{"default_message": "ESX too old"}]}},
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
            [cond("A"), cond("E", "FALSE", "ERROR"), cond("W", "FALSE", "WARNING"), cond("N", "FALSE")],
        ),
    )
    out = await call(server, "supervisor_wait_precheck", {**ARGS, "since": "2026-12-03T20:00:00+00:00"})
    assert out["status"] == "ERROR"
    assert [e["type"] for e in out["errors"]] == ["E", "N"]
    assert [w["type"] for w in out["warnings"]] == ["W"]
    assert "note" not in out


async def test_wait_precheck_flags_a_stale_result(mock, server):
    setup(mock, checks=precheck("SUCCEEDED", [cond("A", when="2026-12-01T00:00:00Z")]))
    out = await call(server, "supervisor_wait_precheck", {**ARGS, "since": "2026-12-03T20:00:00+00:00"})
    assert out["status"] == "SUCCEEDED"
    assert "earlier run" in out["note"]


async def test_wait_precheck_follows_running(mock, server):
    setup(mock)
    mock.get(f"{NS}/software/supervisors/{SUP}/prechecks").mock(
        side_effect=[
            httpx.Response(200, json=precheck("RUNNING")),
            httpx.Response(503),
            httpx.Response(200, json=precheck("SUCCEEDED", [cond("A", when="2026-12-01T00:00:00Z")])),
        ]
    )
    out = await call(server, "supervisor_wait_precheck", {**ARGS, "since": "2026-12-03T20:00:00+00:00"})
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
            {"checks": precheck("WARNING", [cond("W1", "FALSE", "WARNING"), cond("W2", "FALSE", "WARNING")])},
            {"accept_warnings": ["W1"]},
            "not accepted: W2",
        ),
        ({"checks": precheck(), "upgrade": upgrade_info(state="ERROR")}, {}, "not READY"),
        (
            {
                "checks": precheck(),
                "summary": {
                    "items": [{"supervisor": SUP, "info": {"config_status": "ERROR", "kubernetes_status": "READY"}}]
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
                    upgrade_status={"desired_version": TGT, "progress": {"completed": 40, "total": 3}},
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
            messages=[{"severity": "ERROR", "details": {"default_message": "control plane VM failed"}}],
            upgrade_status={"desired_version": TGT, "components": [cond("ControlPlane", "FALSE", "ERROR")]},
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
        summary={"items": [{"supervisor": SUP, "info": {"config_status": "CONFIGURING", "kubernetes_status": "READY"}}]},
    )
    out = await call(server, "supervisor_wait", ARGS)
    assert out["status"] == "UNHEALTHY"
