import json

import httpx
import pytest
from conftest import API, COMPONENTS, IDLE_TASKS, PLAN


def setup(mock, tasks=IDLE_TASKS, components=COMPONENTS, plan=PLAN):
    mock.get(f"{API}/tasks").mock(return_value=httpx.Response(200, json=tasks))
    mock.get(f"{API}/components").mock(return_value=httpx.Response(200, json=components))
    mock.get(f"{API}/upgrade-plans/plan-1").mock(return_value=httpx.Response(200, json=plan))
    return mock.post(f"{API}/upgrade-plans/plan-1").mock(
        return_value=httpx.Response(202, json={"id": "task-9"})
    )


async def call(make_client, tool, component_id, **kw):
    async with make_client(**kw) as c:
        r = await c.call_tool(tool, {"plan_id": "plan-1", "component_id": component_id})
    return r.content[0].text


@pytest.mark.parametrize("mode", ["legacy", "auto"])
@pytest.mark.parametrize("tool", ["fleet_precheck", "fleet_apply"])
async def test_posts_exactly_one_filter(mock, make_client, tool, mode):
    post = setup(mock)
    text = await call(make_client, tool, "ops-1", mode=mode)
    assert "task-9" in text
    assert post.call_count == 1
    req = post.calls[0].request
    assert req.url.params["action"] == tool.removeprefix("fleet_")
    assert json.loads(req.content) == {"componentsFilter": [{"id": "ops-1"}]}


@pytest.mark.parametrize("mode", ["legacy", "auto"])
@pytest.mark.parametrize("action", ["decline", "cancel"])
async def test_decline_means_no_post(mock, make_client, action, mode):
    post = setup(mock)
    text = await call(make_client, "fleet_apply", "ops-1", action=action, mode=mode)
    assert "Nothing was sent" in text
    assert post.call_count == 0


async def test_guard_running_task(mock, make_client):
    post = setup(
        mock, tasks={"elements": [{"id": "t1", "name": "OPS_UPGRADE_91", "status": "RUNNING"}]}
    )
    text = await call(make_client, "fleet_apply", "ops-1", mode="legacy")
    assert text.startswith("Refused") and "RUNNING" in text
    assert post.call_count == 0


@pytest.mark.parametrize("cid", ["ALL", "all", "nope", "ops-1,vsp-1", ""])
async def test_guard_component_id(mock, make_client, cid):
    post = setup(mock)
    text = await call(make_client, "fleet_apply", cid, mode="legacy")
    assert text.startswith("Refused")
    assert post.call_count == 0


async def test_guard_fleet_lcm_not_at_target(mock, make_client):
    comps = {
        "components": [
            {"id": "lcm-1", "componentType": "VCF_FLEET_LCM", "version": "9.1.1.0.1"},
            {"id": "ops-1", "componentType": "OPS", "version": "9.1.1.0.50"},
        ]
    }
    post = setup(mock, components=comps)
    text = await call(make_client, "fleet_precheck", "ops-1", mode="legacy")
    assert text.startswith("Refused") and "VCF_FLEET_LCM" in text
    assert post.call_count == 0


async def test_fleet_lcm_itself_allowed_when_behind(mock, make_client):
    comps = {
        "components": [
            {"id": "lcm-1", "componentType": "VCF_FLEET_LCM", "version": "9.1.1.0.1"},
        ]
    }
    post = setup(mock, components=comps)
    text = await call(make_client, "fleet_precheck", "lcm-1", mode="legacy")
    assert "task-9" in text and post.call_count == 1


async def test_fleet_lcm_fallback_to_release_version(mock, make_client):
    plan = {"id": "plan-1", "spec": {"desiredSoftware": {"version": "9.1.2.0", "components": []}}}
    post = setup(mock, plan=plan)
    text = await call(make_client, "fleet_precheck", "ops-1", mode="legacy")
    assert "task-9" in text and post.call_count == 1
