# Tools

## Tools by component

| Component | Upgraded through | Tools |
| - | - | - |
| Fleet Lifecycle (`VCF_FLEET_LCM`), always first | Fleet Lifecycle | `fleet_precheck`, `fleet_apply`, `fleet_wait` |
| Other VCF management components: the VCF Management Services runtime (`VSP`), VCF Operations, VCF Automation and the others in the Fleet plan, one at a time | Fleet Lifecycle | `vsp_health`, `fleet_precheck`, `fleet_apply`, `fleet_wait` |
| SDDC Manager | SDDC Manager | `sddc_precheck`, `sddc_upgrade`, `sddc_wait` |
| NSX Managers | SDDC Manager | `nsx_backup`, `nsx_backup_wait`, `sddc_precheck`, `sddc_upgrade_nsx` stage `manager`, `sddc_wait` |
| vCenter | SDDC Manager | `vcenter_backup`, `vcenter_backup_wait`, `sddc_precheck`, `sddc_upgrade_vcenter`, `sddc_wait` |
| ESX cluster image, before the ESX upgrade | SDDC Manager; vCenter only for the build | `esx_image_status`, `esx_depot_sync`, `esx_vlcm_sync`, `esx_image_build`, `esx_image_wait`, `esx_image_import`, `sddc_wait` |
| ESX, one image-based cluster at a time | SDDC Manager | `sddc_precheck`, `sddc_upgrade_esx`, `sddc_wait` |
| NSX Edges and finalize | SDDC Manager | `sddc_upgrade_nsx` stage `dataplane`, `sddc_wait` |
| Avi Load Balancer | Avi controller | `avi_backup`, `avi_precheck`, `avi_upgrade`, `avi_wait` |
| vSphere Supervisor, one Supervisor at a time | vCenter | `supervisor_status`, `supervisor_precheck`, `supervisor_wait_precheck`, `supervisor_upgrade`, `supervisor_wait` |

Not supported: the optimized maintenance window, a manual or scheduled vCenter switchover,
custom patches (custom BOM), clusters without an image, remediating a cluster outside SDDC
Manager's ESX upgrade, and VKS or Supervisor Service
upgrades.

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
| `sddc_upgrade_options(domain_id, target_version)` | NSX and vCenter instances, vCenter upgrade mechanisms, clusters with ESX versions, cluster images; failed reads are listed in `errors` |
| `sddc_precheck_result(run_id, severity=None)` | `GET /v1/system/check-sets/{runId}` (without `includeSummary`, which drops `validationResult`): status, counts per severity, first 20 ERROR and WARNING items (message and remediation, 300 characters each) |

For SDDC Manager bundles `from_version` is the live version from `/sddc-managers`; the
bundle's own `fromVersion` is a placeholder.

## Read (backups)

| Tool | Returns |
| - | - |
| `backup_status(domain_id)` | SDDC Manager's backup location (`GET /v1/system/backup-configuration`, no password); the domain's vCenter with its schedule count, running backup jobs and newest successful job (end time, age in hours, location, size) from `GET /api/appliance/recovery/backup/job/details`; the domain's NSX with its backup target, current operation and newest successful cluster backup with its age, from `/api/v1/cluster/backups/{config,status,history}`. Failed reads are listed in `errors` |

## Read (Supervisor)

| Tool | Returns |
| - | - |
| `supervisor_status(domain_id, target_version=None)` | the domain's vCenter, and for each Supervisor on it: name, `config_status`, `kubernetes_status`, upgrade `state` (READY, INPROGRESS, ERROR), current, desired and available versions, last upgrade date, and the precheck results per target version with counts of errors, warnings, info and unknown conditions. With `target_version`, also vCenter's compatibility check of that version (COMPATIBLE, COMPATIBLE_AND_DEGRADED or INCOMPATIBLE, with reasons and degraded capabilities). Also the Supervisor conditions that are not TRUE (`/supervisors/{supervisor}/conditions`) and, per Supervisor cluster (`/supervisors/{supervisor}/topology`), one row per host: Spherelet solution version current and target, vLCM compliance and its errors (`/api/esx/settings/clusters/{cluster}/software/compliance`), maintenance mode, vSphere HA state, overall status, configuration issues and triggered alarms (VI JSON API), plus DRS faults. `blockers` lists, in plain sentences: hosts that are not connected, are red, cannot be checked by vLCM or whose HA agent is not `master` or `connectedToMaster`, failed vLCM solution applies and DRS faults. During an upgrade also `upgrade_progress` (step, percent, component counts by status and the components that are not TRUE), the `com.vmware.wcp.upgrade` task, and the cluster's vLCM and maintenance mode tasks since that task started (`vlcm_tasks`, the last 20, from a task history collector that is destroyed after the read) with `failed_apply_attempts`. Failed reads are listed in `errors` |

Supervisor versions are vCenter's own strings, for example
`v1.34.11+vmware.5-vsc9.1.2.0-25946533`: the Kubernetes version, then `vsc` and the VCF
release.

## Read (ESX images)

| Tool | Returns |
| - | - |
| `esx_image_status(domain_id, target_version)` | From SDDC Manager: each image-based cluster's hosts with their installed ESX (`/v1/clusters`, `/v1/hosts`) and its image compliance (`GET /v1/clusters/{id}/image-compliance`; `NOT_COMPUTED` while SDDC Manager answers 404), SDDC Manager's cluster images (`/v1/personalities`) and vCenter's image library (`POST /v1/vcenters/repository-images/queries`) with whether each is at the target, the target's ESX (HOST) bundle with its download status (`/v1/bundles`, as `esx_bundles`), SDDC Manager's own depot sync state (`/v1/system/settings/depot/depot-sync-info`, as `sddc_depot_sync`; it says nothing about vLCM's depots) and the last five failed UMDS sync tasks, with `umds_sync_note` when there are any. From vCenter, because SDDC Manager has no read of them: each cluster's desired image (`/api/esx/settings/clusters/{cluster}/software`: base image, vendor add-on, components, hardware support, solutions) with whether it is at `target_version`, whether the target base image is in the vLCM depot with the newest five there, the depot versions of each add-on and component, open image drafts, vLCM's online depots (`GET /api/esx/settings/depots/online`, as `vlcm_depots`: `id`, `location`, `enabled`, `description`, `owner`, enabled first) and vLCM's scheduled depot sync (`GET /api/esx/settings/depots/sync-schedule`, as `vlcm_sync_schedule`; vCenter exposes no last sync time). Failed reads are listed in `errors` |

`target_version` is the ESX build, as vCenter and SDDC Manager write it, for example
`9.1.2.0.25946735`.

## Read (Avi)

| Tool | Returns |
| - | - |
| `avi_status()` | cluster health, version, tenant and state of the controller and each Service Engine group in every tenant, last precheck and the checks that did not pass |
| `avi_images()` | image uuid, name, type, upload state |

## Write (Avi, ask for approval first)

`avi_backup()` sends `POST /api/configuration/export?full_system=true` with `bundle_mode` and a
generated passphrase, and downloads the bundle.

- Files are mode 600: the bundle, a `.sha256` next to it, and the passphrase in a separate
  folder (see [configuration](configuration.md)). The passphrase is never returned or shown.
- VERIFIED means: `avi_config.json` matches the checksum in the bundle's manifest; the backup's
  version is the controller's; Avi's export and reference reports have no errors; the stored
  passphrase opens the exported files; and the counts of tenants, clouds, Service Engine
  groups, virtual services, VsVips, pools and certificates match the controller. It does not
  prove that a restore works.
- Refuses when the Avi user is not a superuser, an Avi operation is running or the cluster is
  unhealthy. Nothing is deleted on the controller, and old backups are kept.
- Avi restores a backup only on the same base version.

`avi_precheck(image_uuid, target_version, scope="system", se_group_uuids=None)` and
`avi_upgrade` send `POST /api/upgrade`; `avi_precheck` adds `"prechecks_only": true`.
`target_version` is the VCF release.

| scope | Upgrades | Body |
| - | - | - |
| `system` (default) | controllers and all Service Engine groups | `{"image_uuid", "system": true}` |
| `controller` | controllers only | `{"image_uuid"}` |
| `service_engines` | the groups in `se_group_uuids`, or every group that is behind | `{"image_uuid", "se_group_uuids"}` |

Reads send `X-Avi-Tenant: *`, so groups in every tenant are checked; the POST uses `admin`.
`system` and `service_engines` refuse, and their waits return UNKNOWN, unless the login answer
says the Avi user is a superuser, because other users may not see every tenant.

`service_engines` needs the controller at the target version. An empty group list is refused,
because Avi reads such a request as a controller upgrade. The precheck, upgrade
and wait use the same scope. A `controller` upgrade also accepts a `system` precheck.

`avi_upgrade(..., accept_warnings=None)` sends `"skip_warnings": true`
only when the precheck ended in warnings and `accept_warnings` lists every warning's check code. The approval prompt shows each one. Avi has one switch for all warnings, so a new warning raised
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

## Write (Supervisor, ask for approval first)

The domain's vCenter is looked up in SDDC Manager (`/v1/vcenters`) and logged in to with
`VCF_VCENTER_USERNAME` (see [configuration](configuration.md)). All paths are under
`/api/vcenter/namespace-management/software/supervisors`.

| Tool | Request | Body |
| - | - | - |
| `supervisor_precheck(domain_id, supervisor_id, target_version)` | `POST /{supervisor}/prechecks?action=run` | `{"target_version"}` |
| `supervisor_upgrade(domain_id, supervisor_id, target_version, accept_warnings=None)` | `POST /upgrades/jobs/{supervisor}` | `{"desired_version"}`, plus `"ignore_precheck_warnings": true` when the precheck has warnings and all are accepted |

Both first send `POST /versions/{version}?action=check-compatibility&supervisor=<id>`, which
changes nothing. The approval names the domain, vCenter, Supervisor, current and target version,
the compatibility and any degraded capabilities.

Refusals, checked before asking for approval:

- Both: an SDDC Manager task or upgrade is running; the Supervisor is not on the domain's
  vCenter; it is already at the target; the target is not in its `available_versions`; vCenter
  reports the target INCOMPATIBLE.
- `supervisor_precheck`: the Supervisor is upgrading (state INPROGRESS).
- `supervisor_upgrade`: the state is not READY, or the Supervisor is not `config_status`
  RUNNING and `kubernetes_status` READY; no precheck result exists for the target; the result
  is not SUCCEEDED or WARNING, or has an ERROR or UNKNOWN condition; a warning's condition type
  is not in `accept_warnings`.

A 4xx answer means the request was rejected. After any other failed POST the precheck or
upgrade may have started, and the tool says so.

`supervisor_wait_precheck(domain_id, supervisor_id, target_version, since=None)` polls
`GET /{supervisor}/prechecks` until the result for the target is no longer RUNNING. It returns
the status (SUCCEEDED, WARNING, ERROR or UNKNOWN) and the conditions that did not pass, as
`errors`, `warnings`, `info` and `unknown`. A FALSE condition without a severity counts as an
error. `since` is the time `supervisor_precheck` returned. When no condition changed after it
and the run was never seen RUNNING, the wait waits up to 10 polls for a newer result, then
returns the one it has with a `note` that it may be from an earlier run.

`supervisor_wait(domain_id, supervisor_id, target_version)` polls `GET /upgrades/{supervisor}`:

| Supervisor | Result |
| - | - |
| INPROGRESS | keeps waiting; progress shows the percentage and step |
| INPROGRESS, and a vLCM `ClusterApplySolutionTask` on a Supervisor cluster failed after the wait started (read from the cluster's recent tasks each poll) | STALLED, with the failed applies |
| INPROGRESS at the same step and percent for 2 hours | STALLED |
| READY at the target | SUCCEEDED, or UNHEALTHY unless the Supervisor is then RUNNING and READY |
| ERROR | FAILED, with the messages and the control plane components that did not pass |
| READY at another version | UNKNOWN: after the upgrade ran, or after 10 polls when it never started |

It tolerates 120 consecutive errors (about an hour). Every result has the last
`upgrade_progress`. A STALLED result also has the WCP upgrade task, the hosts, the vLCM tasks
since the upgrade started and `blockers`, as `supervisor_status` shows them. vCenter keeps
retrying a failed apply while the upgrade stays INPROGRESS, so STALLED does not mean the
upgrade stopped: it means it will not finish until the cause is fixed.

`supervisor_wait_precheck` also returns `host_warnings`: the host blockers above, which vCenter's
precheck does not check. `supervisor_upgrade` lists them in its approval.

## Write (ESX images, ask for approval first)

Everything SDDC Manager's API can do goes through SDDC Manager. SDDC Manager 9.1 has no
operation that composes an image and no read of a cluster's desired image
(`/v1/upgradables/domains/{id}/clusters` returns no `softwareInfo`), and no sync of vLCM's
depots, so `esx_image_build`, `esx_vlcm_sync`, and `esx_image_import` for its version check,
use vCenter (`/api/esx/settings`,
logged in to with `VCF_VCENTER_USERNAME`); the SDDC Manager cluster is matched to the vCenter
cluster by name (`GET /api/vcenter/cluster?names=`).

| Tool | Through | Requests |
| - | - | - |
| `esx_depot_sync(domain_id, target_version=None)` | SDDC Manager | `PATCH /v1/system/host-bundle-depot` `{"action": "SYNC"}` (UMDS sync) |
| `esx_vlcm_sync(domain_id, target_version=None)` | vCenter | `POST /api/esx/settings/depots?action=sync&vmw-task=true` `{}`; then `GET /api/cis/tasks/{task}` until it ends |
| `esx_image_build(domain_id, cluster_id, target_version, add_on=None, components=None, accept_warnings=False)` | vCenter | `POST /clusters/{cluster}/software/drafts`; `PUT .../drafts/{draft}/software/base-image` `{"version"}`; with `add_on`, `PUT .../software/add-on` `{"name", "version"}`; with `components`, `PATCH .../software/components` `{"components_to_set"}`; `POST .../drafts/{draft}?action=validate&vmw-task=true`; then `POST .../drafts/{draft}?action=commit&vmw-task=true` `{"message"}`, or `DELETE .../drafts/{draft}` |
| `esx_image_import(domain_id, name, cluster_id=None, vcenter_image_id=None, expected_version=None)` | SDDC Manager | `POST /v1/personalities` `{"name", "uploadMode": "REFERRED", "uploadSpecReferredMode": {"vCenterId", "clusterId"}}`, or `{"vCenterId", "vCenterImageId"}` for an image of vCenter's image library |

`esx_depot_sync` runs SDDC Manager's UMDS sync of its ESX host bundle depot, which vCenter's
vLCM depot is served from. The ESX (HOST) bundle of the target is downloaded first. It returns
an SDDC task id for `sddc_wait`; a 409 means a sync is already running. The UMDS sync fills
SDDC Manager's patch store only: vLCM reads several depots and does not see the new content
until its own sync, so follow it with `esx_vlcm_sync` whatever its status. A UMDS sync can end
FAILED and still have updated the patch store (a VVS compatibility bundle 404 alone does not
stop the ESX metadata download; the real messages are only in UMDS's command output on SDDC
Manager), so `sddc_wait` adds a `next` hint to a failed UMDS task and `esx_image_status` an
`umds_sync_note`.

`esx_vlcm_sync` is the vSphere Client's Lifecycle Manager > Actions > Sync Updates. It waits for
the vCenter task inside the call (up to 90 polls) and returns its status, start and end times,
errors and warnings, the newest five base images in the depot and, with `target_version`,
whether the target is now there (`target_in_depot: true|false`). It changes no image or host.

`esx_image_build` keeps the cluster's add-on, components, solutions and hardware support, and
replaces only the base image, unless the user names a new add-on or components. It waits for
the validation inside the call (up to 90 polls, about 15 minutes). It commits only when the
validation SUCCEEDED with no errors, and with no warnings unless `accept_warnings`; otherwise,
or when any request before the commit fails, it deletes the draft and the image is unchanged.
The commit changes the cluster's desired image, so the hosts are non-compliant until
`sddc_upgrade_esx` remediates them. The approval says so. Nothing here remediates.

`esx_image_import` reads the cluster's desired image from vCenter, or a library image from
SDDC Manager's repository images query. It sends exactly one source with `vCenterId`:
`clusterId` (the SDDC Manager cluster id) or `vCenterImageId`. SDDC Manager 9.1.2 accepts a
REFERRED spec only when exactly one of `clusterId`, `clusterMorId` and `vCenterImageId` is set,
and rejects more than one with `PERSONALITY_UPLOAD_SPEC_INVALID_DATA`.

Refusals, checked before asking for approval:

- All but `esx_vlcm_sync`: an SDDC Manager task or upgrade is running.
- `esx_depot_sync`: `target_version` is already in vCenter's depot, or its ESX (HOST) bundle is not downloaded yet (download it with `sddc_download`, follow it with `sddc_wait_download`).
- `esx_image_build`: the cluster is not in the domain, not image based or not ACTIVE; vCenter
  does not have exactly one cluster of that name; its image already has the target; the target
  is not in the depot; the cluster has an open draft (the user commits or discards it in
  vCenter); a named add-on or component version is not in the depot.
- `esx_image_import`: not exactly one of `cluster_id` and `vcenter_image_id`; the cluster is
  not in the domain or not image based; the library has no such image; the name is empty or
  already used; the image is not at `expected_version`.

`esx_image_wait(domain_id, task_id)` polls `GET /api/cis/tasks/{task}` for the commit of
`esx_image_build` and returns SUCCEEDED, FAILED or UNKNOWN with the task's `errors`, `warnings`
and `info`. It tolerates 60 consecutive errors. SDDC Manager tasks (`esx_depot_sync`,
`esx_image_import`) are followed with `sddc_wait`.

## Write (vCenter and NSX backups, ask for approval first)

The vCenter and NSX of a domain are looked up in SDDC Manager (`/v1/vcenters`,
`/v1/nsxt-clusters`). Their logins are in [configuration](configuration.md). The approval names
the domain, the host, its version and the full target. When the target server is the SDDC Manager
appliance itself, it adds a warning: the NSX precheck reports this as an ERROR ("Storing NSX-T
backups on the SDDC Manager appliance creates a single point of failure").

`vcenter_backup(domain_id, location=None, location_user=None, parts=None)` sends
`POST /api/appliance/recovery/backup/job` with `parts`, `location_type`, `location`,
`location_user`, `location_password` and `comment`, and returns the job id.

- The target is SDDC Manager's backup location, `<protocol>://<server>:<port><directoryPath>`
  with its user, unless `location` is a URL such as `sftp://server:22/path` or
  `nfs://server/export`. Each backup goes in a new folder,
  `<location>/<vCenter FQDN>/M_<version>_<UTC timestamp>`.
- The location password is `VCF_BACKUP_LOCATION_PASSWORD`. It is sent to vCenter only, never
  returned or shown. Without a user, no login is sent.
- `parts` defaults to the parts vCenter selects by default (`GET .../backup/parts`), for
  example `common`, `seat` and `supervisors`. Given parts are checked against that list, and the
  required ones are always added.
- Refuses when an SDDC Manager task or upgrade is running, a vCenter backup job is running,
  SDDC Manager has no backup location and none was given, the URL or a part is unknown, or the
  location needs a password that is not set.

`vcenter_backup_wait(domain_id, job_id)` polls `GET /api/appliance/recovery/backup/job/{id}`
until the state is SUCCEEDED or FAILED, then adds location, size and duration from
`job/details`. It tolerates 20 consecutive errors and returns UNKNOWN after that.

`nsx_backup(domain_id)` sends `POST /api/v1/cluster?action=backup_to_remote` to the NSX VIP,
which backs up to the target configured in NSX (SDDC Manager sets it). It refuses when an SDDC
Manager task or upgrade is running, NSX has no backup target, or a backup or restore is
running. It returns the id of the newest backup before it started.

`nsx_backup_wait(domain_id, previous_backup_id)` polls `/api/v1/cluster/backups/status` until
no operation runs, then reads the history: SUCCEEDED when the newest cluster backup is not
`previous_backup_id` and it and its node backup succeeded. If no new backup appears after 10
idle polls it returns UNKNOWN.

## Write (Fleet, ask for approval first)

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
`sddc_plan`, which creates no task. Follow a download with `sddc_wait_download` and the bundle
id, not with `sddc_wait`: SDDC Manager answers `GET /v1/tasks/{id}` with 404 for the download
task.

| Tool | Request | Body |
| - | - | - |
| `sddc_plan(domain_id, target_version)` | `PATCH /v1/releases/domains/{domainId}` | `{"targetVersion": ...}` |
| `sddc_download(bundle_id)` | `PATCH /v1/bundles/{id}` | `{"bundleDownloadSpec": {"downloadNow": true}}` |
| `sddc_precheck(domain_id, component="SDDC_MANAGER", cluster_id=None)` | `POST /v1/system/check-sets/queries`, then `POST /v1/system/check-sets` | query: `{"checkSetType": "UPGRADE", "domains": [{"domainId", "resources": [{"resourceType", "resourceId", "resourceTargetVersion": <build>}]}]}`; run: `queryId`, the resources with their `checkSets` (or `[{}]` when the query returned none), `metadata.targetVersion`: the planned VCF release (for example `9.1.2.0`), except SDDC_MANAGER, which sends its build |
| `sddc_upgrade(domain_id, bundle_id)` | `POST /v1/upgrades` | `{"bundleId", "resourceType": "DOMAIN", "resourceUpgradeSpecs": [{"resourceId": domain_id, "upgradeNow": true}]}` |

| `sddc_upgrade_nsx(domain_id, bundle_id, stage)` | `POST /v1/upgrades` | as above, plus `nsxtUpgradeUserInputSpecs: [{"nsxtId": <VIP FQDN>, "nsxtUpgradeOptions": {"isMpUpgrade", "isDatapathApplianceUpgrade"}}]`; `stage` `manager` or `dataplane` sets exactly one flag |
| `sddc_upgrade_vcenter(domain_id, bundle_id, mechanism, temporary_ip, subnet_mask, gateway)` | `POST /v1/upgrades` | as above, plus `vcenterUpgradeUserInputSpecs: [{"resourceId": <vCenter id>, "upgradeMechanism", "temporaryNetwork", "switchoverType": "AUTOMATIC"}]` (no `switchoverType` for `InPlace`) |
| `sddc_upgrade_esx(domain_id, bundle_id, cluster_id, image_id, quick_boot=False)` | `POST /v1/upgrades` | `{"bundleId", "resourceType": "CLUSTER", "resourceUpgradeSpecs": [{"resourceId": cluster_id, "upgradeNow": true, "personalitySpec": {"personalityId": image_id}}]}` |

`sddc_precheck` does what the VCF Operations UI does on 9.1 (read from a browser capture of its
Run Prechecks button):

- The target is the component's **build** from its next bundle in `upgradables` (for example
  `9.1.2.0.25936686`), not the VCF release (`9.1.2.0`). The tool refuses a component that has
  no bundle there: SDDC Manager prechecks the component it offers next.
- SDDC_MANAGER is queried by type alone. NSX, VCENTER and ESX are first looked up with a query
  without resources, then picked by their inventory ids; ESX is checked per cluster.
- SDDC Manager 9.1 answers the query without `checkSets`. The run then sends
  `"checkSets": [{}]`, which selects every check. Check-set ids are sent when the query
  returns them.

The run id that `POST /v1/system/check-sets` returns is not an SDDC task:
`GET /v1/tasks/{id}` answers 404. Follow it with `sddc_wait_precheck`, which polls
`GET /v1/system/check-sets/{id}` until the status is no longer IN_PROGRESS and returns the
findings.

The run's status does not mean the checks passed: a run has been seen to end
`COMPLETED_WITH_SUCCESS` with an ERROR in `validationResult`. Findings are collected from
`validationResult` and `inputValidationErrors` (notifications with `severity` ERROR, WARNING or
INFO; a bare error counts as ERROR) and from `presentedArtifactsMap`. If the
`validation-domain-summary` counts more failed validations than were parsed, or the status is
COMPLETED_WITH_FAILURE with no parsed ERROR, an extra ERROR item says so.

Custom patches are never sent. Refusals, checked before asking for approval:

- `sddc_plan`: the domain's plan has custom patches (the SDDC_MANAGER entry that SDDC
  Manager adds itself, at `targetSddcManagerVersion`, does not count); the domain is already planned to a
  different version (changing a plan is done in the SDDC Manager UI; the same version is a
  no-op); an upgrade or task is running; the version is not in
  `/releases/domains/{id}/future-releases` or is not applicable.
- `sddc_download`: the bundle is unknown, already SUCCESSFUL, or IN_PROGRESS or SCHEDULED.
- `sddc_precheck`: the domain has no planned target; `upgradables` has no bundle for the
  component; the query returns no resource for it.
- `sddc_upgrade`, in order: an upgrade or task is not in a terminal status; the domain has
  no planned target; the bundle is not in `upgradables` for the domain and target, or is
  not AVAILABLE (this enforces SDDC Manager's order); the bundle is not an SDDC_MANAGER
  bundle; the bundle's download status is not SUCCESSFUL.
- `sddc_upgrade_nsx`, `sddc_upgrade_vcenter`, `sddc_upgrade_esx`: the same checks for their own
  bundle type, and: the domain is planned for the optimized maintenance window; the step is not
  in SDDC Manager's `SEQUENTIAL` order, is already `SUCCESS`, or an earlier step is not
  `SUCCESS`.
  - NSX and vCenter: the domain does not have exactly one instance.
  - vCenter: the mechanism is not offered, or the temporary network is incomplete or invalid.
  - ESX: the cluster is not in the domain, not ACTIVE or not image based; the image does not hold
    the bundle's exact ESX version; not every host could be read; every host is at the target.

A 4xx answer means the request was rejected. After any other failed POST of these three tools the
upgrade may have started, and the tool says so.

Status values are compared case-insensitively with spaces as underscores, because SDDC
Manager returns both `Successful` and `SUCCESSFUL`. Terminal: SUCCESSFUL, FAILED,
CANCELLED, COMPLETED_WITH_WARNING, SKIPPED, TIMED_OUT.

## Task

`fleet_wait(task_id)` polls `GET /tasks/{id}` until SUCCEEDED, FAILED or another terminal
status, reporting the current stage as progress. It gives up after 15 consecutive errors
(5xx or connection failures) and returns status `UNKNOWN`. Only the top-level task status
counts; failed stages inside a task can recover.

The task id from `fleet_precheck` and `fleet_apply` is a plan execution
(`FLEET_PRECHECK_PLAN_EXECUTION`, `FLEET_UPGRADE_PLAN_EXECUTION`). It only starts a component
task (for example `AUTOMATION_PRECHECK_91` or `VSP_COMPONENT_UPGRADE`) and Fleet marks it
SUCCEEDED even when that component task fails. So when a plan execution succeeds,
`fleet_wait` finds the component task, waits for it, and returns its status. Fleet lists the
component task in the plan task's `subTasks`, and the component task names the plan task in
its `parentTaskId`; `fleet_wait` uses both. The result lists them in `component_tasks`; a
failed one is in `failed_task`, with its last messages in `recent_messages`. If no component
task turns up, the status is `UNKNOWN`.

`GET /tasks` (and so `fleet_tasks`) lists component tasks but not plan executions; read a
plan execution with `fleet_task` and its id.

`sddc_wait(task_id)` does the same for `GET /v1/tasks/{id}`. It gives up after 240
consecutive errors (connection failures or 5xx), about 2 hours, or 60 rejected logins (401 after
a re-login), because an upgrade can restart SDDC Manager or the vCenter it logs in through. A 404 or other 4xx ends it at once
with status `UNKNOWN`. For anything but SUCCESSFUL it returns the last sub-tasks and errors.

`sddc_wait_download(bundle_id)` follows a download that `sddc_download` started. It polls
`GET /v1/bundles/{id}` until `downloadStatus` is terminal (SUCCESSFUL, FAILED, CANCELLED and
the others above) and tolerates errors as `sddc_wait` does. `sddc_wait_precheck(run_id)` does the
same for a precheck run (see above). A bundle still PENDING after 10
polls (about 5 minutes) ends it with status PENDING: the download did not start.
