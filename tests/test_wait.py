import httpx
from conftest import API


def task(status, stage="stage-a"):
    return httpx.Response(
        200,
        json={
            "id": "t1",
            "name": "OPS_UPGRADE_91",
            "status": status,
            "stages": [
                {
                    "name": stage,
                    "status": "RUNNING",
                    "messages": [{"level": "ERROR", "message": {"defaultMessage": "boom"}}],
                }
            ],
        },
    )


async def wait(make_client, mode="legacy"):
    async with make_client(mode=mode) as c:
        return (await c.call_tool("fleet_wait", {"task_id": "t1"})).structured_content


async def test_wait_succeeds(mock, make_client):
    mock.get(f"{API}/tasks/t1").mock(
        side_effect=[task("RUNNING"), task("RUNNING"), task("SUCCEEDED")]
    )
    out = await wait(make_client)
    assert out["status"] == "SUCCEEDED"


async def test_wait_fails(mock, make_client):
    mock.get(f"{API}/tasks/t1").mock(side_effect=[task("RUNNING"), task("FAILED")])
    out = await wait(make_client)
    assert out["status"] == "FAILED"
    assert out["recent_messages"][0]["message"] == "boom"


async def test_wait_survives_transient_errors(mock, make_client):
    mock.get(f"{API}/tasks/t1").mock(
        side_effect=[
            httpx.Response(503),
            httpx.ConnectError("down"),
            httpx.Response(502),
            task("SUCCEEDED"),
        ]
    )
    out = await wait(make_client)
    assert out["status"] == "SUCCEEDED"


async def test_wait_gives_up(mock, make_client):
    route = mock.get(f"{API}/tasks/t1").mock(return_value=httpx.Response(503))
    out = await wait(make_client)
    assert out["status"] == "UNKNOWN"
    assert route.call_count == 4  # max_poll_failures in the fixture


PLAN_START = "2026-12-02T20:00:00Z"
PLAN_END = "2026-12-02T20:00:05Z"


def plan_task(status="SUCCEEDED", **extra):
    return {
        "id": "t1",
        "name": "FLEET_PRECHECK_PLAN_EXECUTION",
        "status": status,
        "createTime": PLAN_START,
        "endTime": PLAN_END,
        "stages": [],
        **extra,
    }


def component_task(status, tid="c1", created="2026-12-02T20:00:01Z"):
    return {
        "id": tid,
        "name": "AUTOMATION_PRECHECK_91",
        "status": status,
        "createTime": created,
        "parentTaskId": "t1",
        "stages": [
            {
                "name": "vcfa_prechecks",
                "status": status,
                "messages": [
                    {"level": "ERROR", "message": {"defaultMessage": "Native Object Store found"}}
                ],
            }
        ],
    }


OLDER = {
    "id": "old",
    "name": "VSP_COMPONENT_UPGRADE",
    "status": "FAILED",
    "createTime": "2026-12-01T10:00:00Z",
}


async def test_wait_plan_succeeded_component_failed(mock, make_client):
    mock.get(f"{API}/tasks/t1").mock(return_value=httpx.Response(200, json=plan_task()))
    mock.get(f"{API}/tasks").mock(
        return_value=httpx.Response(
            200, json={"elements": [plan_task(), component_task("RUNNING"), OLDER]}
        )
    )
    mock.get(f"{API}/tasks/c1").mock(
        side_effect=[
            httpx.Response(200, json=component_task("RUNNING")),
            httpx.Response(200, json=component_task("FAILED")),
        ]
    )
    out = await wait(make_client)
    assert out["status"] == "FAILED"
    assert out["failed_task"]["id"] == "c1"
    assert out["failed_task"]["name"] == "AUTOMATION_PRECHECK_91"
    assert out["recent_messages"][0]["message"] == "Native Object Store found"
    assert "AUTOMATION_PRECHECK_91" in out["summary"]


async def test_wait_plan_and_component_succeeded(mock, make_client):
    mock.get(f"{API}/tasks/t1").mock(return_value=httpx.Response(200, json=plan_task()))
    mock.get(f"{API}/tasks").mock(
        return_value=httpx.Response(
            200, json={"elements": [plan_task(), component_task("SUCCEEDED"), OLDER]}
        )
    )
    mock.get(f"{API}/tasks/c1").mock(
        return_value=httpx.Response(200, json=component_task("SUCCEEDED"))
    )
    out = await wait(make_client)
    assert out["status"] == "SUCCEEDED"
    assert [t["id"] for t in out["component_tasks"]] == ["c1"]


async def test_wait_uses_linked_child_ids(mock, make_client):
    plan = plan_task(subTasks=[{"id": "c9"}])
    mock.get(f"{API}/tasks/t1").mock(return_value=httpx.Response(200, json=plan))
    tasks_route = mock.get(f"{API}/tasks")
    mock.get(f"{API}/tasks/c9").mock(
        return_value=httpx.Response(200, json=component_task("FAILED", tid="c9"))
    )
    out = await wait(make_client)
    assert out["status"] == "FAILED"
    assert out["failed_task"]["id"] == "c9"
    assert tasks_route.call_count == 0


async def test_wait_uses_parent_reference(mock, make_client):
    child = {
        **component_task("FAILED", tid="c2", created="2026-12-03T00:00:00Z"),
        "parentTaskId": "t1",
    }
    mock.get(f"{API}/tasks/t1").mock(return_value=httpx.Response(200, json=plan_task()))
    mock.get(f"{API}/tasks").mock(
        return_value=httpx.Response(200, json={"elements": [plan_task(), child]})
    )
    mock.get(f"{API}/tasks/c2").mock(return_value=httpx.Response(200, json=child))
    out = await wait(make_client)
    assert out["status"] == "FAILED"
    assert out["failed_task"]["id"] == "c2"


async def test_wait_plan_without_component_task_is_unknown(mock, make_client):
    mock.get(f"{API}/tasks/t1").mock(return_value=httpx.Response(200, json=plan_task()))
    route = mock.get(f"{API}/tasks").mock(
        return_value=httpx.Response(200, json={"elements": [plan_task(), OLDER]})
    )
    out = await wait(make_client)
    assert out["status"] == "UNKNOWN"
    assert route.call_count == 3


async def test_wait_failed_plan_skips_component_lookup(mock, make_client):
    mock.get(f"{API}/tasks/t1").mock(return_value=httpx.Response(200, json=plan_task("FAILED")))
    route = mock.get(f"{API}/tasks")
    out = await wait(make_client)
    assert out["status"] == "FAILED"
    assert route.call_count == 0
