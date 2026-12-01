import json

import httpx
import pytest
from conftest import API, AVI, SDDC

from vcf_lifecycle.client import AviClient, AviError
from vcf_lifecycle.config import AviSettings

IMG = "image-1"
NAME = "32.1.5-9065-20261120.010203"
OLD = "32.1.3-9105-20260901.010203"
UP = {
    "cluster_state": {"state": "CLUSTER_UP_NO_HA"},
    "node_states": [{"name": "n1", "state": "CLUSTER_ACTIVE"}],
}


def st(state, secs):
    return {"state": state, "last_changed_time": {"secs": secs, "usecs": 0}}


def ctrl(
    state="UPGRADE_FSM_COMPLETED", secs=1, version=OLD, pre="UPGRADE_PRE_CHECK_SUCCESS", psecs=1
):
    row = {
        "name": "cluster",
        "node_type": "NODE_CONTROLLER_CLUSTER",
        "version": version,
        "state": st(state, secs),
    }
    if pre:
        row["upgrade_readiness"] = {
            "state": st(pre, psecs),
            "image_ref": f"{AVI}/api/image/{IMG}",
            "checks": []
            if pre == "UPGRADE_PRE_CHECK_SUCCESS"
            else [{"state": pre, "description": "bad disk"}],
        }
    return row


def seg(state="UPGRADE_FSM_COMPLETED", version=OLD):
    return {
        "name": "seg",
        "uuid": "seg-1",
        "node_type": "NODE_SE_GROUP",
        "version": version,
        "state": st(state, 1),
        "upgrade_readiness": {
            "state": st("UPGRADE_PRE_CHECK_SUCCESS", 1),
            "image_ref": f"{AVI}/api/image/{IMG}",
            "checks": [],
        },
    }


def results(*rows):
    return httpx.Response(200, json={"count": len(rows), "results": list(rows)})


def image(**kw):
    base = {
        "uuid": IMG,
        "name": NAME,
        "type": "IMAGE_TYPE_SYSTEM",
        "img_state": {"state": "IMAGE_FSM_COMPLETED"},
    }
    return {**base, **kw}


def setup(
    mock, rows=None, runtime=UP, images=None, sddc_tasks=(), fleet_tasks=(), tag="32.1.5-9065"
):
    def get(url, body):
        mock.get(url).mock(return_value=httpx.Response(200, json=body))

    get(f"{SDDC}/tasks", {"elements": list(sddc_tasks)})
    get(f"{SDDC}/upgrades", {"elements": []})
    get(f"{API}/tasks", {"elements": list(fleet_tasks)})
    bom = [{"name": "NSX_ALB", "version": "32.1.5.2"}]
    get(f"{SDDC}/releases", {"elements": [{"version": "9.1.2.0", "bom": bom}]})
    binaries = [{"fileName": f"controller-{tag}.ova"}]
    entry = {"productVersion": "32.1.5.2", "artifacts": {"bundles": [{"binaries": binaries}]}}
    get(f"{SDDC}/product-version-catalogs", {"patches": {"NSX_ALB": [entry]}})
    get(f"{AVI}/api/cluster/runtime", runtime)
    get(f"{AVI}/api/image", {"results": [image()] if images is None else images})
    mock.get(f"{AVI}/api/upgradestatusinfo").mock(
        return_value=results(*(rows if rows is not None else [ctrl(), seg()]))
    )
    return mock.post(f"{AVI}/api/upgrade").mock(
        return_value=httpx.Response(200, json={"status_code": "SYSERR_STARTED"})
    )


async def run(make_client, tool, action="accept", **kw):
    args = {"image_uuid": IMG, "target_version": "9.1.2.0", **kw}
    async with make_client(action) as c:
        return (await c.call_tool(tool, args)).content[0].text


async def test_precheck_body_can_never_start_an_upgrade(mock, make_client):
    post = setup(mock, rows=[ctrl(pre=None), seg()])
    out = await run(make_client, "avi_precheck")
    assert json.loads(post.calls[0].request.content) == {
        "image_uuid": IMG,
        "system": True,
        "prechecks_only": True,
    }
    assert "avi_wait(operation='precheck'" in out


async def test_upgrade_body_and_headers(mock, make_client):
    post = setup(mock)
    out = await run(make_client, "avi_upgrade")
    req = post.calls[0].request
    assert json.loads(req.content) == {"image_uuid": IMG, "system": True}
    assert req.headers["x-csrftoken"] == "csrf"
    assert req.headers["x-avi-version"] == "32.1.3"
    assert "since='1.0'" in out


@pytest.mark.parametrize("tool", ["avi_precheck", "avi_upgrade"])
@pytest.mark.parametrize("action", ["decline", "cancel"])
async def test_no_approval_sends_nothing(mock, make_client, tool, action):
    post = setup(mock)
    assert "Nothing was sent" in await run(make_client, tool, action)
    assert not post.called


COMPROMISED = {**UP, "cluster_state": {"state": "CLUSTER_UP_HA_COMPROMISED"}}
RUNNING = [{"id": "t", "name": "x", "status": "IN_PROGRESS"}]


@pytest.mark.parametrize(
    "kw,text",
    [
        ({"runtime": COMPROMISED}, "CLUSTER_UP_HA_COMPROMISED"),
        ({"rows": [ctrl("UPGRADE_FSM_IN_PROGRESS")]}, "UPGRADE_FSM_IN_PROGRESS"),
        ({"rows": [ctrl(), seg("UPGRADE_FSM_SE_UPGRADE_IN_PROGRESS")]}, "SE_UPGRADE_IN_PROGRESS"),
        ({"rows": [seg()]}, "did not report"),
        ({"images": []}, "not an image uuid"),
        ({"images": [image(type="IMAGE_TYPE_PATCH")]}, "not a system image"),
        ({"images": [image(name=OLD)]}, "is not 32.1.5-9065"),
        ({"images": [image(img_state={"state": "IMAGE_FSM_STARTED"})]}, "upload is"),
        ({"sddc_tasks": RUNNING}, "SDDC Manager task"),
        ({"fleet_tasks": RUNNING}, "Fleet task"),
    ],
)
@pytest.mark.parametrize("tool", ["avi_precheck", "avi_upgrade"])
async def test_refusals(mock, make_client, tool, kw, text):
    post = setup(mock, **kw)
    out = await run(make_client, tool)
    assert "Refused" in out and text in out
    assert not post.called


@pytest.mark.parametrize(
    "row,text",
    [
        (ctrl(pre=None), "not for this image"),
        (ctrl(pre="UPGRADE_PRE_CHECK_ERROR"), "UPGRADE_PRE_CHECK_ERROR"),
        (ctrl(pre="UPGRADE_PRE_CHECK_IN_PROGRESS"), "UPGRADE_PRE_CHECK_IN_PROGRESS"),
        (ctrl(version=NAME), "already at"),
    ],
)
async def test_upgrade_needs_a_successful_precheck(mock, make_client, row, text):
    post = setup(mock, rows=[row, seg()])
    assert text in await run(make_client, "avi_upgrade")
    assert not post.called


async def test_unknown_release_and_failed_reads_refuse(mock, make_client):
    post = setup(mock)
    assert "lists no Avi image" in await run(make_client, "avi_upgrade", target_version="9.9")
    mock.get(f"{AVI}/api/cluster/runtime").mock(return_value=httpx.Response(503))
    assert "a check failed" in await run(make_client, "avi_upgrade")
    assert not post.called


async def test_ambiguous_post_says_do_not_resend(mock, make_client):
    post = setup(mock)
    post.mock(side_effect=httpx.ReadTimeout("slow"))
    assert "do not send it again" in await run(make_client, "avi_upgrade")
    assert post.call_count == 1


async def wait(mock, make_client, operation, *responses, since="1.0"):
    mock.get(f"{AVI}/api/upgradestatusinfo").mock(side_effect=list(responses))
    args = {"operation": operation, "image_name": NAME, "since": since}
    async with make_client(mode="legacy") as c:
        return (await c.call_tool("avi_wait", args)).structured_content


@pytest.mark.parametrize(
    "state,status",
    [("SUCCESS", "SUCCEEDED"), ("WARNING", "WARNING"), ("ERROR", "FAILED")],
)
async def test_wait_precheck_ignores_the_old_result(mock, make_client, state, status):
    out = await wait(
        mock,
        make_client,
        "precheck",
        results(ctrl(psecs=1)),
        results(ctrl(pre="UPGRADE_PRE_CHECK_IN_PROGRESS", psecs=2)),
        results(ctrl(pre=f"UPGRADE_PRE_CHECK_{state}", psecs=3)),
    )
    assert out["status"] == status
    expected = [] if state == "SUCCESS" else ["bad disk"]
    assert [c["description"] for c in out["checks_not_passed"]] == expected


async def test_wait_upgrade_survives_restart_and_waits_for_service_engines(mock, make_client):
    out = await wait(
        mock,
        make_client,
        "upgrade",
        results(ctrl(), seg()),
        results(ctrl("UPGRADE_FSM_IN_PROGRESS", 2), seg()),
        httpx.ConnectError("down"),
        httpx.Response(503),
        results(ctrl(secs=3, version=NAME), seg()),
        results(ctrl(secs=3, version=NAME), seg("UPGRADE_FSM_IN_PROGRESS")),
        results(ctrl(secs=3, version=NAME), seg(version=NAME)),
    )
    assert out["status"] == "SUCCEEDED"


@pytest.mark.parametrize(
    "rows",
    [
        [ctrl("UPGRADE_FSM_ABORTED", 2)],
        [ctrl(secs=2, version=OLD)],  # completed, but rolled back
        [ctrl(secs=2, version=NAME), seg("UPGRADE_FSM_SUSPENDED")],
    ],
)
async def test_wait_upgrade_failures(mock, make_client, rows):
    assert (await wait(mock, make_client, "upgrade", results(*rows)))["status"] == "FAILED"


async def test_wait_gives_up_when_nothing_starts(mock, make_client):
    out = await wait(mock, make_client, "upgrade", *[results(ctrl())] * 25)
    assert out["status"] == "UNKNOWN"


async def test_wait_stops_on_rejected_logins(mock, make_client):
    login = mock.post(f"{AVI}/login").mock(return_value=httpx.Response(401))
    out = await wait(mock, make_client, "upgrade")
    assert out["status"] == "UNKNOWN"
    assert login.call_count == 3


async def test_status_reports_unhealthy(mock, make_client):
    setup(mock, runtime=COMPROMISED)
    async with make_client() as c:
        out = (await c.call_tool("avi_status", {})).structured_content
    assert out["healthy"] is False and "COMPROMISED" in out["problem"]


async def test_unset_host_is_a_clear_error():
    with pytest.raises(AviError, match="VCF_AVI_HOST is not set"):
        await AviClient(AviSettings(host="")).images()


async def test_images_follow_pages(mock, avi):
    mock.get(f"{AVI}/api/image").mock(
        side_effect=[
            httpx.Response(200, json={"results": [{"uuid": "a"}], "next": "x"}),
            httpx.Response(200, json={"results": [{"uuid": "b"}]}),
        ]
    )
    assert [i["uuid"] for i in await avi.images()] == ["a", "b"]


# Shape read from a live 32.1.3 controller that was never upgraded.
def fresh(node_type="NODE_CONTROLLER_CLUSTER", **kw):
    return {
        "name": "cluster-0-1",
        "node_type": node_type,
        "version": "32.1.3-9105-20260805.110009",
        "state": st("UPGRADE_FSM_INIT", 1789492405),
        "progress": 0,
        **kw,
    }


async def test_precheck_allowed_on_a_controller_that_was_never_upgraded(mock, make_client):
    rows = [fresh(), fresh("NODE_SE_GROUP"), fresh("NODE_SE_TYPE", patch_version="")]
    post = setup(mock, rows=rows)
    assert "Avi precheck requested" in await run(make_client, "avi_precheck")
    assert post.call_count == 1


@pytest.mark.parametrize(
    "started", [{"upgrade_ops": "UPGRADE"}, {"start_time": "2026-12-01 17:00:00"}, {"progress": 3}]
)
async def test_init_with_an_operation_recorded_counts_as_running(mock, make_client, started):
    post = setup(mock, rows=[fresh(**started), fresh("NODE_SE_GROUP")])
    assert "UPGRADE_FSM_INIT" in await run(make_client, "avi_precheck")
    assert post.call_count == 0


BACKUP, VS = "SYSERR_MC_BACKUP_ERR", "SYSERR_MC_UPGRADE_VS_DISRUPTED_ERR"


# Shape read from a live 32.1.3 controller after a precheck: each row has its own checks.
def ready(node_type, name, *codes, state="WARNING", check="WARNING", start="17:52:07", end="17:52:45"):
    return fresh(
        node_type,
        name=name,
        upgrade_readiness={
            "state": st(f"UPGRADE_PRE_CHECK_{state}", 5),
            "image_ref": f"{AVI}/api/image/{IMG}",
            "start_time": f"2026-12-01 {start}",
            "end_time": f"2026-12-01 {end}",
            "checks": [
                {"check_code": c, "state": f"UPGRADE_PRE_CHECK_{check}", "details": [f"{c} text"]}
                for c in codes
            ],
        },
    )


def warned():
    return [
        ready("NODE_CONTROLLER_CLUSTER", "cluster-0-1", BACKUP),
        ready("NODE_SE_GROUP", "Default-Group", BACKUP, VS),
        ready("NODE_SE_TYPE", "se-1", state="SUCCESS"),
    ]


@pytest.mark.parametrize(
    "accept,missing", [([], BACKUP), ([BACKUP], VS), ([VS], BACKUP), (["all"], BACKUP)]
)
async def test_every_warning_must_be_accepted(mock, make_client, accept, missing):
    post = setup(mock, rows=warned())
    out = await run(make_client, "avi_upgrade", accept_warnings=accept)
    assert out.startswith("Refused") and missing in out
    assert not post.called


async def test_accepted_warnings_are_skipped(mock, make_client):
    post = setup(mock, rows=warned())
    await run(make_client, "avi_upgrade", accept_warnings=[BACKUP, VS])
    assert json.loads(post.calls[0].request.content) == {
        "image_uuid": IMG, "system": True, "skip_warnings": True
    }


async def test_declined_warnings_send_nothing(mock, make_client):
    post = setup(mock, rows=warned())
    out = await run(make_client, "avi_upgrade", action="decline", accept_warnings=[BACKUP, VS])
    assert "Nothing was sent" in out and not post.called


async def test_accepting_codes_without_warnings_skips_nothing(mock, make_client):
    rows = [ready("NODE_CONTROLLER_CLUSTER", "c", state="SUCCESS")]
    post = setup(mock, rows=rows)
    await run(make_client, "avi_upgrade", accept_warnings=[BACKUP])
    assert "skip_warnings" not in json.loads(post.calls[0].request.content)


@pytest.mark.parametrize(
    "group",
    [
        ready("NODE_SE_GROUP", "g", VS, state="ERROR", check="ERROR"),
        ready("NODE_SE_GROUP", "g", state="IN_PROGRESS"),
        ready("NODE_SE_GROUP", "g", state="SUCCESS", end="09:00:00", start="08:59:00"),
    ],
)
async def test_a_service_engine_group_can_block_the_upgrade(mock, make_client, group):
    post = setup(mock, rows=[ready("NODE_CONTROLLER_CLUSTER", "c", state="SUCCESS"), group])
    out = await run(make_client, "avi_upgrade", accept_warnings=[VS])
    assert out.startswith("Refused") and not post.called


async def test_status_lists_warnings_of_every_row(mock, make_client):
    setup(mock, rows=warned())
    async with make_client() as c:
        out = (await c.call_tool("avi_status", {})).structured_content
    assert [(len(k["nodes"]), k["code"]) for k in out["precheck"]["not_passed"]] == [
        (2, BACKUP), (1, VS)
    ]


async def test_wait_precheck_reports_the_worst_row(mock, make_client):
    cl = ready("NODE_CONTROLLER_CLUSTER", "c", state="SUCCESS")
    old = ready("NODE_SE_GROUP", "g", state="SUCCESS", start="08:00:00", end="08:01:00")
    bad = ready("NODE_SE_GROUP", "g", VS, state="ERROR", check="ERROR")
    out = await wait(mock, make_client, "precheck", results(cl, old), results(cl, bad))
    assert out["status"] == "FAILED" and out["checks_not_passed"][0]["code"] == VS


# ---- scopes ----------------------------------------------------------------------------


def group(uuid, version=OLD, **kw):
    return {**ready("NODE_SE_GROUP", "Default-Group", state="SUCCESS"), "uuid": uuid,
            "version": version, **kw}


def upgraded(*groups, end="2026-12-01 10:00:00"):
    cl = ready("NODE_CONTROLLER_CLUSTER", "c", state="SUCCESS")
    return [{**cl, "version": NAME, "end_time": end, "state": st("UPGRADE_FSM_COMPLETED", 9)}, *groups]


def body(post):
    return json.loads(post.calls[0].request.content)


@pytest.mark.parametrize("tool", ["avi_precheck", "avi_upgrade"])
async def test_controller_scope_sends_no_system_flag_or_groups(mock, make_client, tool):
    rows = [ready("NODE_CONTROLLER_CLUSTER", "c", state="SUCCESS"), group("g1")]
    post = setup(mock, rows=rows)
    out = await run(make_client, tool, scope="controller")
    assert "scope='controller', se_group_uuids=None" in out
    extra = {"prechecks_only": True} if tool == "avi_precheck" else {}
    assert body(post) == {"image_uuid": IMG, **extra}


async def test_controller_scope_ignores_service_engine_warnings(mock, make_client):
    post = setup(mock, rows=[ready("NODE_CONTROLLER_CLUSTER", "c", state="SUCCESS"), *warned()[1:]])
    await run(make_client, "avi_upgrade", scope="controller")
    assert body(post) == {"image_uuid": IMG}


@pytest.mark.parametrize("uuids,sent", [(None, ["g1", "g2"]), (["g2"], ["g2"])])
@pytest.mark.parametrize("tool", ["avi_precheck", "avi_upgrade"])
async def test_service_engine_scope_lists_the_groups(mock, make_client, tool, uuids, sent):
    post = setup(mock, rows=upgraded(group("g1"), group("g2"), group("g3", version=NAME)))
    args = {} if uuids is None else {"se_group_uuids": uuids}
    out = await run(make_client, tool, scope="service_engines", **args)
    assert f"se_group_uuids={sent!r}" in out
    extra = {"prechecks_only": True} if tool == "avi_precheck" else {}
    assert body(post) == {"image_uuid": IMG, "se_group_uuids": sent, **extra}


@pytest.mark.parametrize("tool", ["avi_precheck", "avi_upgrade"])
@pytest.mark.parametrize(
    "rows,kw,text",
    [
        (upgraded(group("g1")), {"se_group_uuids": []}, "empty"),
        (upgraded(group("g1")), {"se_group_uuids": ["nope"]}, "not a Service Engine group"),
        (upgraded(group("g1"), group("g2", NAME)), {"se_group_uuids": ["g2"]}, "already at"),
        (upgraded(group("g1", NAME)), {}, "every Service Engine group is already"),
        (upgraded(), {}, "every Service Engine group is already"),
        ([ctrl(), group("g1")], {}, "Upgrade the controller before"),
        ([ctrl(), group("g1")], {"scope": "controller", "se_group_uuids": ["g1"]}, "only for scope"),
        ([ctrl(), group("g1")], {"scope": "system", "se_group_uuids": ["g1"]}, "only for scope"),
    ],
)
async def test_scope_refusals_send_nothing(mock, make_client, tool, rows, kw, text):
    post = setup(mock, rows=rows)
    out = await run(make_client, tool, **{"scope": "service_engines", **kw})
    assert "Refused" in out and text in out
    assert not post.called


async def test_controller_precheck_does_not_allow_a_system_upgrade(mock, make_client):
    rows = [ready("NODE_CONTROLLER_CLUSTER", "c", state="SUCCESS"), fresh("NODE_SE_GROUP")]
    post = setup(mock, rows=rows)
    assert "scope system first" in await run(make_client, "avi_upgrade")
    assert not post.called


async def test_group_precheck_from_before_the_controller_upgrade_is_old(mock, make_client):
    post = setup(mock, rows=upgraded(group("g1"), end="2026-12-01 18:30:00"))
    assert "is old" in await run(make_client, "avi_upgrade", scope="service_engines")
    assert not post.called


async def test_only_chosen_groups_gate_the_upgrade(mock, make_client):
    bad = {**ready("NODE_SE_GROUP", "x", VS, state="ERROR", check="ERROR"), "uuid": "g2"}
    post = setup(mock, rows=upgraded(group("g1"), {**bad, "version": OLD}))
    await run(make_client, "avi_upgrade", scope="service_engines", se_group_uuids=["g1"])
    assert body(post)["se_group_uuids"] == ["g1"]


async def scoped_wait(mock, make_client, scope, since, uuids, operation, *responses):
    mock.get(f"{AVI}/api/upgradestatusinfo").mock(side_effect=list(responses))
    args = {"operation": operation, "image_name": NAME, "since": since, "scope": scope,
            "se_group_uuids": uuids}
    async with make_client(mode="legacy") as c:
        return (await c.call_tool("avi_wait", args)).structured_content


async def test_wait_controller_scope_does_not_wait_for_groups(mock, make_client):
    out = await scoped_wait(
        mock, make_client, "controller", "1.0", None, "upgrade",
        results(ctrl("UPGRADE_FSM_IN_PROGRESS", 2), seg()),
        results(ctrl(secs=3, version=NAME), seg()),
    )
    assert out["status"] == "SUCCEEDED"


def moving(uuid, state, secs, version):
    return group(uuid, version, state=st(f"UPGRADE_FSM_{state}", secs), progress=50)


@pytest.mark.parametrize(
    "last,status",
    [
        (moving("g2", "COMPLETED", 8, NAME), "SUCCEEDED"),
        (moving("g2", "SUSPENDED", 8, OLD), "FAILED"),
        (moving("g2", "COMPLETED", 8, OLD), "FAILED"),
    ],
)
async def test_wait_service_engine_scope_needs_every_chosen_group(mock, make_client, last, status):
    g1, other = moving("g1", "COMPLETED", 7, NAME), moving("g3", "ERROR", 8, OLD)
    out = await scoped_wait(
        mock, make_client, "service_engines", "1.0|1.0", ["g1", "g2"], "upgrade",
        results(*upgraded(g1, moving("g2", "IN_PROGRESS", 7, OLD), other)),
        results(*upgraded(g1, last, other)),
    )
    assert out["status"] == status


async def test_wait_service_engine_precheck_needs_every_group_to_be_rechecked(mock, make_client):
    def r(uuid, secs, state="SUCCESS"):
        g = group(uuid)
        g["upgrade_readiness"] = {**g["upgrade_readiness"], "state": st(f"UPGRADE_PRE_CHECK_{state}", secs)}
        return g

    out = await scoped_wait(
        mock, make_client, "service_engines", "5.0|5.0", ["g1", "g2"], "precheck",
        results(*upgraded(r("g1", 6), r("g2", 5))),
        results(*upgraded(r("g1", 6), r("g2", 7, "ERROR"))),
    )
    assert out["status"] == "FAILED"


async def test_wait_service_engine_scope_needs_groups(mock, make_client):
    out = await scoped_wait(mock, make_client, "service_engines", "", None, "upgrade")
    assert out["status"] == "UNKNOWN" and "se_group_uuids" in out["error"]


# ---- tenants ---------------------------------------------------------------------------


def as_user(mock, superuser):
    mock.post(f"{AVI}/login").mock(
        return_value=httpx.Response(200, json={"user": {"is_superuser": superuser}})
    )


async def test_reads_cover_all_tenants_and_the_write_stays_in_admin(mock, make_client):
    post = setup(mock)
    await run(make_client, "avi_upgrade")
    gets = [
        c.request
        for c in mock.calls
        if c.request.method == "GET" and str(c.request.url).startswith(f"{AVI}/api/")
    ]
    assert {r.url.path for r in gets} == {
        "/api/upgradestatusinfo", "/api/image", "/api/cluster/runtime"
    }
    assert {r.headers["X-Avi-Tenant"] for r in gets} == {"*"}
    assert post.calls[0].request.headers["X-Avi-Tenant"] == "admin"


@pytest.mark.parametrize("tool", ["avi_precheck", "avi_upgrade"])
@pytest.mark.parametrize("superuser", [False, None])
async def test_scopes_with_groups_need_to_see_all_tenants(mock, make_client, tool, superuser):
    as_user(mock, superuser)
    post = setup(mock)
    for scope in ("system", "service_engines"):
        out = await run(make_client, tool, scope=scope)
        assert "not a superuser" in out
    assert not post.called
    assert "requested" in await run(make_client, tool, scope="controller")


async def test_a_group_of_another_tenant_blocks_a_system_upgrade(mock, make_client):
    hidden = ready("NODE_SE_GROUP", "g", VS)
    hidden = {**hidden, "uuid": "g9", "tenant_ref": f"{AVI}/api/tenant/tenant-9"}
    post = setup(mock, rows=[ready("NODE_CONTROLLER_CLUSTER", "c", state="SUCCESS"), hidden])
    out = await run(make_client, "avi_upgrade")
    assert VS in out and not post.called


async def test_status_names_the_tenant(mock, make_client):
    row = {**ready("NODE_SE_GROUP", "g", VS), "uuid": "g9", "tenant_ref": f"{AVI}/api/tenant/tenant-9"}
    setup(mock, rows=[ctrl(), row])
    async with make_client() as c:
        out = (await c.call_tool("avi_status", {})).structured_content
    assert out["all_tenants_visible"] is True
    assert out["upgrade_status"][1]["tenant"] == "acme"
    assert out["precheck"]["not_passed"][0]["nodes"] == ["g (g9) in tenant acme"]


async def test_wait_does_not_report_success_when_tenants_may_be_hidden(mock, make_client):
    as_user(mock, False)
    rows = results(ctrl(secs=2, version=NAME), seg(version=NAME))
    out = await wait(mock, make_client, "upgrade", rows)
    assert out["status"] == "UNKNOWN" and "superuser" in out["error"]
