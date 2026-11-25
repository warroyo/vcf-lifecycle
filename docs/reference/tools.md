# Tools

## Read

| Tool | Returns |
| - | - |
| `fleet_components()` | id, type, version of each component |
| `fleet_plans()` | plan id, status, target version, component targets |
| `fleet_plan(plan_id)` | one plan plus its bundles (`/upgrade-plans/{id}/bundles`) |
| `fleet_target_versions()` | `/release-versions/target-versions` |
| `fleet_task(task_id)` | top-level status, current stage, last few stage messages |
| `fleet_tasks(limit=10)` | recent tasks: id, name, status, createTime |
| `vsp_health()` | VSP status and node summary. Run before and after each management step. |

## Write (ask for approval first)

`fleet_precheck(plan_id, component_id)` and `fleet_apply(plan_id, component_id)` send
`POST /upgrade-plans/{planId}?action=precheck|apply` with
`{"componentsFilter":[{"id": component_id}]}` and return the Fleet task id.

Refusals, checked before asking for approval:

1. Any Fleet task is not in a terminal status.
2. `component_id` is not one id listed by `/components` (`ALL` is refused).
3. VCF_FLEET_LCM is not at the plan's target version (skipped for VCF_FLEET_LCM itself).
   If the plan does not list VCF_FLEET_LCM, its release version (for example `9.1.2.0`) is
   compared against the component's version prefix.

Declining or cancelling the approval sends nothing.

## Task

`fleet_wait(task_id)` polls `GET /tasks/{id}` until SUCCEEDED, FAILED or another terminal
status, reporting the current stage as progress. It gives up after 15 consecutive errors
(5xx or connection failures) and returns status `UNKNOWN`. Only the top-level task status
counts; failed stages inside a task can recover.

## Configuration

| Variable | Default | Meaning |
| - | - | - |
| `VCF_FLEET_LCM_HOST` | none | Fleet LCM base URL |
| `VCF_USERNAME` | `admin@vsp.local` | Token request user |
| `VCF_PASSWORD` | none | Token request password |
| `VCF_CA_FILE` | none | CA bundle for TLS verification |
| `VCF_INSECURE` | `false` | `true` skips TLS verification |
