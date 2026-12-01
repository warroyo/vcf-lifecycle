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

## Read (SDDC Manager)

| Tool | Returns |
| - | - |
| `sddc_domains()` | id, name, type, status of each domain |
| `sddc_release(domain_id)` | planned target version (empty when nothing is planned) |
| `sddc_upgrade_sequence(domain_id, target_version)` | the sequences SDDC Manager computes, with each component's order and status |
| `sddc_upgradables(domain_id, target_version)` | next bundle(s): bundle id, component type, from and to version, status, download status (joined from `/bundles`) |
| `sddc_bundles(target_version=None)` | id, type, to version, download status; filtered to bundles ending at the release when given |
| `sddc_upgrades(limit=10)` | upgrade id, status, bundle id, task id |
| `sddc_task(task_id)` | top-level status, current step, last few sub-tasks and error messages |
| `sddc_versions(target_version)` | installed vCenter, NSX and ESX versions, Avi clusters (version, status), the target release's BOM versions, and the Avi controller image version to download; failed reads are listed in `errors` |

| `sddc_precheck_result(run_id, severity=None)` | `GET /v1/system/check-sets/{runId}?includeSummary=true`: status, counts per severity, first 20 ERROR and WARNING items (message and remediation, 300 characters each) |

For SDDC Manager bundles `from_version` is the live version from `/sddc-managers`; the
bundle's own `fromVersion` is a placeholder.

## Read (Avi)

| Tool | Returns |
| - | - |
| `avi_status()` | cluster health, version and state of the controller and each Service Engine group, last precheck and the checks that did not pass |
| `avi_images()` | image uuid, name, type, upload state |

## Write (Avi, ask for approval first)

`avi_precheck(image_uuid, target_version, scope="system", se_group_uuids=None)` and
`avi_upgrade` send `POST /api/upgrade`; `avi_precheck` adds `"prechecks_only": true`.
`target_version` is the VCF release.

| scope | Upgrades | Body |
| - | - | - |
| `system` (default) | controllers and all Service Engine groups | `{"image_uuid", "system": true}` |
| `controller` | controllers only | `{"image_uuid"}` |
| `service_engines` | the groups in `se_group_uuids`, or every group that is behind | `{"image_uuid", "se_group_uuids"}` |

`service_engines` needs the controller at the target version. An empty group list is refused,
because Avi reads such a request as a controller upgrade. Use the same scope for the precheck,
the upgrade and the wait. A `controller` upgrade also accepts a `system` precheck.

`avi_upgrade(..., accept_warnings=None)` sends `"skip_warnings": true`
only when the precheck ended in warnings and `accept_warnings` lists every warning's check code.
The approval prompt shows each one. Avi has one switch for all warnings, so a new warning raised
when the upgrade starts is skipped too. `SYSERR_MC_BACKUP_ERR` is a reminder to
take a backup. Errors cannot be accepted.

Refusals, checked before asking for approval: a Fleet, SDDC Manager or Avi operation is
running; the Avi cluster is unhealthy; the image is unknown, not a system image, not fully
uploaded, or not the Avi version of the VCF release. `avi_upgrade` also refuses when the
controller is already at the target, or the last precheck of that image on the controller or a
Service Engine row failed, is unfinished or has a warning not in `accept_warnings`.
Any failed read refuses.

`avi_wait(operation, image_name, since, scope, se_group_uuids)` returns SUCCEEDED, WARNING, FAILED or UNKNOWN. It
ignores results older than `since`, tolerates 120 consecutive errors (about an hour), and
stops after three rejected logins so it cannot lock the account.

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

## Write (SDDC Manager, ask for approval first)

Each approval names the domain, component, current and target version, and the id involved.
Declining or cancelling sends nothing. Each tool returns the SDDC task id, except
`sddc_plan`, which creates no task.

| Tool | Request | Body |
| - | - | - |
| `sddc_plan(domain_id, target_version)` | `PATCH /v1/releases/domains/{domainId}` | `{"targetVersion": ...}` |
| `sddc_download(bundle_id)` | `PATCH /v1/bundles/{id}` | `{"bundleDownloadSpec": {"downloadNow": true}}` |
| `sddc_precheck(domain_id)` | `POST /v1/system/check-sets/queries`, then `POST /v1/system/check-sets` | query: `{"checkSetType": "UPGRADE", "domains": [{"domainId", "resources": [{"resourceType": "SDDC_MANAGER", "resourceTargetVersion"}]}]}`; run: `queryId`, the SDDC Manager resource with all its offered `checkSets`, `metadata.targetVersion` |
| `sddc_upgrade(domain_id, bundle_id)` | `POST /v1/upgrades` | `{"bundleId", "resourceType": "DOMAIN", "resourceUpgradeSpecs": [{"resourceId": domain_id, "upgradeNow": true}]}` |

`runId` is the id of the Task that `POST /v1/system/check-sets` returns (the spec calls it the
"UUID of the task"), so `sddc_precheck` returns one id to use for both `sddc_wait` and
`sddc_precheck_result`. A SUCCESSFUL task does not mean the checks passed: read the result.
Findings are collected from `validationResult` and `inputValidationErrors` (notifications with
`severity` ERROR, WARNING or INFO; a bare error counts as ERROR) and from
`presentedArtifactsMap`.

Custom patches are never sent. Refusals, checked before asking for approval:

- `sddc_plan`: the domain's plan has custom patches; the domain is already planned to a
  different version (changing a plan is done in the SDDC Manager UI; the same version is a
  no-op); an upgrade or task is running; the version is not in
  `/releases/domains/{id}/future-releases` or is not applicable.
- `sddc_download`: the bundle is unknown, already SUCCESSFUL, or IN_PROGRESS or SCHEDULED.
- `sddc_precheck`: the domain has no planned target, or SDDC Manager offers no check sets
  for the SDDC Manager resource.
- `sddc_upgrade`, in order: an upgrade or task is not in a terminal status; the domain has
  no planned target; the bundle is not in `upgradables` for the domain and target, or is
  not AVAILABLE (this enforces SDDC Manager's order); the bundle is not an SDDC_MANAGER
  bundle ("NSX, vCenter and ESX upgrades are not supported yet"); the bundle's download
  status is not SUCCESSFUL.

Status values are compared case-insensitively with spaces as underscores, because SDDC
Manager returns both `Successful` and `SUCCESSFUL`. Terminal: SUCCESSFUL, FAILED,
CANCELLED, COMPLETED_WITH_WARNING, SKIPPED, TIMED_OUT.

## Task

`fleet_wait(task_id)` polls `GET /tasks/{id}` until SUCCEEDED, FAILED or another terminal
status, reporting the current stage as progress. It gives up after 15 consecutive errors
(5xx or connection failures) and returns status `UNKNOWN`. Only the top-level task status
counts; failed stages inside a task can recover.

`sddc_wait(task_id)` does the same for `GET /v1/tasks/{id}`. It gives up after 60
consecutive errors (connection failures, 5xx, or 401 after a re-login), about 30 minutes,
because the SDDC Manager upgrade restarts SDDC Manager. A 404 or other 4xx ends it at once
with status `UNKNOWN`. For anything but SUCCESSFUL it returns the last sub-tasks and errors.

## Configuration

| Variable | Default | Meaning |
| - | - | - |
| `VCF_FLEET_LCM_HOST` | none | Fleet LCM base URL |
| `VCF_USERNAME` | `admin@vsp.local` | Token request user |
| `VCF_PASSWORD` | none | Token request password |
| `VCF_SDDC_MANAGER_HOST` | none | SDDC Manager base URL |
| `VCF_SDDC_USERNAME` | none | `POST /v1/tokens` user |
| `VCF_SDDC_PASSWORD` | none | `POST /v1/tokens` password |
| `VCF_AVI_HOST` | none | Avi controller base URL |
| `VCF_AVI_USERNAME` | `admin` | Avi login user |
| `VCF_AVI_PASSWORD` | none | Avi login password |
| `VCF_CA_FILE` | none | CA bundle for TLS verification (both APIs) |
| `VCF_INSECURE` | `false` | `true` skips TLS verification (both APIs) |
