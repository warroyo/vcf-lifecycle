---
name: vcf-upgrade
description: Upgrade VCF 9.x management components through Fleet Lifecycle, SDDC Manager, NSX, vCenter and ESX, one at a time, building and importing the ESX cluster image when needed, following a pasted VCF Upgrade Planner text export. At an Avi Load Balancer step it pauses for the user to check interoperability, then to download and upload the image, and runs the backup, precheck and upgrade. At a vSphere Supervisor step it pauses for the user to check VKS interoperability, then runs vCenter's Supervisor precheck and upgrade. Shows the whole run plan first. Use when asked to plan or run a VCF 9.x upgrade.
---

# VCF upgrade

## Step 0: show the whole plan before doing anything

Use read tools only in this step. Make no write call until the user confirms the plan.

1. **Input.** The user pastes the Upgrade Planner text export. If there is no paste, ask for
   it; do not work out an order yourself. Read it as described in "Reading the export" below:
   the target VCF version, then every phase in the order the export lists them.
2. **Read current state.** Call `fleet_plans` and `fleet_components` for the management
   components. If SDDC Manager settings are configured, call `sddc_versions` (target
   version), `sddc_domains`, `sddc_release` and `sddc_upgradables` (domain and target
   version) for the instance components, and
   `sddc_upgrade_options` when the export has NSX, vCenter or ESX steps, `esx_image_status`
   (domain, the target ESX build) when it has ESX steps, and `supervisor_status`
   (domain) when it has a Supervisor step. If a call fails, show the step as "state unknown" and say why.
3. **Show the plan** as one table, one row per step of the export, in the export's order:

   | # | Component | Current → target | Handled by | Action |
   |---|---|---|---|---|

   - **Handled by**: `Fleet Lifecycle`, `SDDC Manager` (SDDC Manager, NSX, vCenter and ESX),
     `Avi controller` (Avi), `vCenter` (Supervisor), or `Not handled: do it yourself` (anything
     else).
   - **Action**: `Skip (already at target)`, the tool sequence it will run (for example
     `precheck → apply`, or `plan domain → download → precheck → upgrade`),
     `user checks interop → user backs up, downloads, uploads → precheck → upgrade` (Avi),
     `user checks interop → precheck → upgrade` (Supervisor), or `Manual`.
   - Below the table, list: the domains `sddc_plan` will set and to which version, the
     bundles `sddc_download` will fetch, and that every precheck, apply, plan, download
     and upgrade stops for the user's approval.
   - Flag anything that does not line up: a component in the export that Fleet Lifecycle or SDDC
     Manager does not know, a current version in the export header that
     differs from the live one (the live one wins), a current version newer than the target,
     a domain already planned to a different version, or a step after a manual one that
     depends on it.
   - If SDDC Manager reports an Avi cluster but the export has no Avi step, say so and ask
     the user to check that the current Avi version is supported with the target release.
4. **Confirm.** Ask the user to confirm the plan. Start the first row only after they do. If the
   state changes during the run, show the updated table before going on.

## Reading the export

Plans vary: the phases, their order, the versions and the warnings all come from the export
in front of you. Nothing in this skill is a default for them. The export is Jira wiki markup:
the first line (`h2. Change Request Plan: VCF <from> to VCF <target>`) names the target, each
phase starts with `h4. Phase <n>: <title>`, has one or more `*Step <n>: <title>*`, and may
have `*Important Warnings & Notices:*` and numbered `*Execution Procedures:*`.

- Take the target VCF version from the first line. Take each component's versions from its
  phase or step title (`(<current> → <target>)`) and check them against the live state.
  If the text inside a phase names a different version from its title or the first line,
  flag it and ask the user which one is right.
- The header's "Current ... Version" lines can be wrong. Use the live versions and flag the
  difference.
- Map each phase by the component its title names. Titles vary between exports, so match on
  the component, not the exact wording. If a title fits none of these, or fits more than one,
  make it a Manual row and ask the user. One phase is one row, except where noted:

  | Phase names | Row |
  |---|---|
  | the VCF management services fleet lifecycle component | Fleet Lifecycle: VCF_FLEET_LCM, then one row per other component of the Fleet plan that is behind its target and has no phase of its own (the VCF Management Services runtime, VCF Operations and the other VCF management components are here). See "Fleet Lifecycle rows" for their order |
  | another VCF management component with its own phase (for example VCF Automation or VCF Operations) | Fleet Lifecycle, that component from `fleet_components` |
  | Avi Load Balancer | Avi step |
  | SDDC Manager | SDDC Manager, SDDC_MANAGER bundle |
  | NSX Managers (the manager upgrade) | SDDC Manager, `sddc_upgrade_nsx` stage `manager` |
  | vCenter | SDDC Manager, `sddc_upgrade_vcenter` |
  | vSphere Supervisor | Supervisor step, one row per Supervisor on the domain's vCenter |
  | ESX hosts | One row per numbered Execution Procedure, in the export's order. The procedure that upgrades ESX is SDDC Manager `sddc_upgrade_esx`. "Build ESX image in vCenter" is `esx_image_build` and "Importing Images for Lifecycle" is `esx_image_import` (see "ESX image"); every other procedure is Manual. For the build and import rows, show from `esx_image_status` whether the cluster image and an SDDC Manager image are already at the target; if so, offer to mark the row done |
  | NSX finalize (Edges and hosts) | SDDC Manager, `sddc_upgrade_nsx` stage `dataplane` |
  | anything else | Manual; list it back to the user |
  | any phase with numbered Execution Procedures beyond the upgrade itself | Same as ESX: the procedures the tools do not run become Manual rows, in the export's order |

- Before each step, show the export's warnings for that phase with their KB numbers, and ask
  the user to confirm they have read them.

## Order of the run

The order comes only from the export. Never take it from the Fleet plan, the SDDC Manager
sequence, documentation or your own knowledge. Where the export gives no order, ask the user;
do not choose one.

Run the rows in the export's order. Fleet Lifecycle and SDDC Manager rows can alternate (for
example VCF Automation after SDDC Manager); do not group them. Do not reorder. The export puts
the fleet lifecycle component "before any other VCF component"; the server also refuses other
Fleet components until it is at the target.

The server and SDDC Manager enforce their own order too. If a tool refuses because of order,
or the step SDDC Manager offers is not the export's next step, stop and show the user both;
do not work around it or reorder.

## Fleet Lifecycle rows

Order inside the fleet lifecycle phase:
1. VCF_FLEET_LCM first, as the export says.
2. For the other components, the only ordering rules are the dependencies in that phase's
   *Important Warnings & Notices*. Read them from the export each time; do not use a list
   from memory. Quote each one in the step 0 table next to the rows it affects. Apply a rule
   only when its condition holds for the live version (a rule that names a "from" version
   does not apply to a component at another version).
3. If those rules leave more than one possible order, show the components and ask the user
   to choose the order. Do not pick one, and do not use the Fleet plan's order.
4. Never use Fleet's ALL (the export's "Do not use the Upgrade All button").

Per component, strictly in this order:
`vsp_health` -> `fleet_precheck` -> `fleet_wait` -> `fleet_apply` -> `fleet_wait` ->
`fleet_components` (the component must now be at the plan's target version; if not, mark the
row `Failed`, report it and stop) -> `vsp_health` -> report the result and mark the row done.

## SDDC Manager rows

Never call `vsp_health` here; it is for VCF management components only.

1. **Plan the domain.** If the domain is not planned to the export's target version, call
   `sddc_plan` once for it. Never change an existing plan to a different version; stop and
   tell the user. `sddc_plan` creates no task; check it with `sddc_release`.
2. **Find the bundle.** Call `sddc_upgradables` for the domain and target version. It
   returns the next applicable bundle; the order comes from SDDC Manager, do not choose
   another. Only SDDC_MANAGER, NSX_T_MANAGER, VCENTER and HOST bundles are handled; for
   anything else stop and list it back to the user. If the export's next step is not the one
   SDDC Manager offers, stop and ask the user.
3. **Per component, strictly in this order:**
   `sddc_download` (only if the download status is not SUCCESSFUL) -> `sddc_wait_download`
   (with the bundle id) -> `sddc_precheck` (with the component; ESX also needs the
   `cluster_id`) -> `sddc_wait_precheck` (with the run id) -> the component's upgrade tool
   below -> `sddc_wait` -> check the new version -> report the result and mark the row done.
   Go on only when the download ends SUCCESSFUL; anything else, stop and report it.
   The upgrade tools return an SDDC task id; pass it to `sddc_wait`. The upgrade restarts
   SDDC Manager, so `sddc_wait` can take a long while; that is expected.
   `sddc_wait_precheck` returns the findings. Judge the precheck by its `errors` and
   `warnings`, never by its status: a run can end COMPLETED_WITH_SUCCESS with an ERROR. Any
   ERROR means stop and report it. A WARNING: report it and ask the user before the upgrade.
   `sddc_precheck_result` reads the same findings again, with a severity filter.
4. **Which upgrade tool**, after the user answered the questions. Never answer them yourself.

   | Bundle | Tool | Ask the user first |
   |---|---|---|
   | SDDC_MANAGER | `sddc_upgrade` | - |
   | NSX_T_MANAGER, export phase `NSX Local Manager` | `sddc_upgrade_nsx` stage `manager` | NSX backup taken? (see "Backups before NSX and vCenter") |
   | VCENTER | `sddc_upgrade_vcenter` | vCenter backup taken? (see "Backups before NSX and vCenter") Which mechanism of those offered by `sddc_upgrade_options`? For ReducedDowntimeMigration: automatic or own temporary IP? |
   | HOST, once per cluster | `sddc_upgrade_esx` | Which cluster? Which image? Quick Boot? Maintenance window? |
   | NSX_T_MANAGER, export phase `NSX Finalize` | `sddc_upgrade_nsx` stage `dataplane` | Maintenance window for Edge traffic? |

   - Follow the export where it puts a Supervisor step or a manual step between these: run
     the Supervisor step (see "Supervisor step"), or stop at the manual step and wait until
     the user says it is done.
   - vCenter with ReducedDowntimeMigration switches over by itself. A manual or scheduled
     switchover is done in the VCF Operations UI. SDDC Manager may reject logins meanwhile;
     UNKNOWN from `sddc_wait` is not a failure: call `sddc_task` and, if it still runs,
     `sddc_wait` again. Afterwards ask the user to check vCenter and the Supervisor.
   - ESX needs a cluster image with the bundle's exact ESX version in SDDC Manager. If
     `sddc_upgrade_options` lists none, run "ESX image" below for the cluster. Never pick
     another image. The ESX step is done when every cluster of the domain is at the target.
   - If an upgrade tool says the request may have started, do not send it again; look at
     `sddc_upgrades`.

## ESX image

Before `sddc_upgrade_esx` of a cluster, when SDDC Manager has no image at the target ESX build.
One cluster at a time, at the export's build and import rows.

1. `esx_image_status` (domain, target ESX build). Show the cluster's current image: base image,
   vendor add-on, components, hardware support, the hosts' installed ESX, its compliance, and
   any open draft. Report SDDC Manager's depot sync state (`sddc_depot_sync`; it is not
   vLCM's), vLCM's enabled depots (`vlcm_depots`), failed UMDS sync tasks and read `errors`. If `library_images` has an image
   at the target, ask the user whether to import that one (step 7 with `vcenter_image_id`)
   instead of building one.
2. If `target_in_depot` is false: the ESX (HOST) bundle of the target must be downloaded in
   SDDC Manager first. If `esx_bundles` shows it not SUCCESSFUL (the UI calls PENDING
   "Available"), ask to run `sddc_download` with its id -> `sddc_wait_download`. Then ask to run
   `esx_depot_sync` (domain, target) -> `sddc_wait`. Whatever the UMDS sync's status (a
   FAILED sync can still have brought the content in), ask to run `esx_vlcm_sync` (domain,
   target), then call `esx_image_status` again. Only if `target_in_depot` is still false:
   stop and report it, with the UMDS failure if there was one. If the bundle is already
   SUCCESSFUL and only vLCM is behind, `esx_vlcm_sync` alone is enough.
3. If the image has a vendor add-on, components or hardware support, show the versions the
   depot holds of each (`add_on_in_depot`, `components_in_depot`) and ask the user whether to
   keep them or which new versions to use. Never pick an add-on or component version yourself.
   Hardware support (firmware) is always kept; changing it is the user's job in vCenter.
4. Tell the user what the build does: it creates a draft with the new base image, validates it
   and commits it. After the commit every host of the cluster is non-compliant until
   `sddc_upgrade_esx`. Nothing is remediated now.
5. `esx_image_build` (domain, cluster, target, plus `add_on` or `components` only as the user
   said). If it says the validation failed, show the errors and warnings and stop. On warnings
   only, show each one; run it again with `accept_warnings` only after the user explicitly
   accepts them all. If it says the commit may have happened, call `esx_image_status` before
   anything else.
6. `esx_image_wait` with the commit task id. Anything but SUCCEEDED: stop and report it.
7. Ask the user for the image name (suggest `<cluster>-esx-<target>`), then `esx_image_import`
   (domain, name, `cluster_id` or the chosen `vcenter_image_id`, `expected_version` = target)
   -> `sddc_wait`. Then
   `sddc_upgrade_options` must list the image at the target; mark the build and import rows
   done and go on to the ESX upgrade with that image id.

## Backups before NSX and vCenter

Before `sddc_upgrade_nsx` stage `manager` and before `sddc_upgrade_vcenter`:

1. Call `backup_status` for the domain. Show the age of the newest successful backup of the
   component (NSX: `nsx.last_succeeded`; vCenter: `vcenter.last_succeeded`), its location and
   the backup target. If a read is in `errors`, say so.
2. Ask the user: use that backup, take a new one now with the tool, or say they took one
   another way. Do not choose for them, and do not call a backup recent enough yourself.
3. To take one: `nsx_backup` -> `nsx_backup_wait` (with the `previous_backup_id` it returned),
   or `vcenter_backup` -> `vcenter_backup_wait` (with the job id). `vcenter_backup` uses SDDC
   Manager's backup location unless the user gives another `location`; ask before
   choosing parts other than vCenter's defaults. Anything but SUCCEEDED means stop: report
   it and wait for the user. If a backup tool says the request may have started, do not send
   it again; call `backup_status`.
4. If the target is the SDDC Manager appliance itself, the approval says so. Tell the user that
   a backup there is lost with SDDC Manager, and that the NSX precheck reports it as an ERROR;
   it is acceptable in a lab only if they say so.
5. Still ask the explicit "backup taken?" question in the table above before the upgrade.

## Avi step

Run this when the run reaches the Avi row, at the place the export gives it (it can be
anywhere in the run). Do the parts in order. Do not give the manual
steps or call an Avi write tool until the user has confirmed interoperability.

### 1. Read the state

Call `sddc_versions` with the export's target version, again here even if step 0 did it.
- Use the Avi version in the export as the target. If `target_bom.avi` differs from it, stop
  and ask which one is right.
- If the controller **and** every Service Engine group in `avi_status` are at the target, mark
  the row `Skipped`. If only the controller is, an earlier run was controller only: go through
  the parts as usual, but the manual steps are already done and the scope is
  `service_engines`. Ask the user to confirm that.
- Call `avi_status`. If it is not healthy, report it and stop until the user has fixed it.
  If only SDDC Manager reports a problem (for example DEGRADED), report it and ask the user
  before going on.
- If a version is missing or listed in `errors`, show it as unknown.

### 2. Pause: the user checks interoperability

The user does this check, not you. Do not look compatibility up, and do not say whether a
combination is supported. Show:

- The Avi versions, current and target, next to the installed and target vCenter, NSX and
  ESX versions from `sddc_versions`, and the Supervisor versions, current from
  `supervisor_status` and target from the export. If `supervisor_status` fails, tell the user
  to look the Supervisor version up.
- What to check in the Broadcom Interoperability Matrix
  (https://interopmatrix.broadcom.com):
  1. Target Avi with the versions that will be in place right after the Avi step.
  2. Target Avi with the final target versions, and every state between, as the remaining
     steps of the export move vCenter, NSX and the Supervisor.
  3. That current Avi to target Avi is a supported upgrade hop, and which blockers apply, in
     the Avi "Checklist for Upgrade" page in the release notes of the target Avi line.

Then **stop and ask the user to confirm they checked all three and they passed.** Go on only
after an explicit yes given at this step; confirming the run plan in step 0 does not count.
If the user is unsure, has not checked, or found a problem, stop: go no further, and do not
reorder the export yourself.

### 3. Manual: download, upload

Only these two are the user's. Fill in the real versions and FQDN.

1. **Download** the controller upgrade package (`.pkg`) whose version is `avi_target_image`
   from the Broadcom support portal, and compare its checksum with the portal's. The VCF
   depot has only the install OVA (`controller-<version>.ova`); it is not an upgrade image.
2. **Upload** it: Administration > Controller > Software > Upload From Computer. Do not
   start the upgrade there; the tools run it.

Stop and wait until the user says both are done. Start no other step meanwhile.

### 4. Back up, precheck, upgrade, verify

1. `avi_status`: stop if it is not healthy.
2. `avi_images`: find the system image that matches `avi_target_image` and is uploaded. If
   there is none, stop and tell the user. Never pick another image.
3. Ask the user which scope to upgrade. Do not choose for them; `system` is the default:
   - `system`: controllers and all Service Engine groups in one operation.
   - `controller`: controllers only. Service Engine groups stay on the old version until a
     later `service_engines` run. Avi supports at most two image versions at a time, so the
     groups must be upgraded before the next Avi upgrade.
   - `service_engines`: groups only, all that are behind or the ones the user names by uuid
     from `avi_status`. Only when the controller is already at the target.
   Use the same scope (and groups) for precheck, upgrade and wait below. Changing it means a
   new precheck.
4. `avi_backup`. Show the bundle path, its sha256 and the passphrase file path, and tell the
   user to copy both files off this machine, apart from each other. Never read or print the
   passphrase. Anything but `VERIFIED` means stop: report it and wait for the user. A new
   attempt at a failed or later Avi upgrade needs a new backup.
5. `avi_precheck` (image uuid, VCF target version, scope) -> `avi_wait` with the arguments it
   returned. Anything but SUCCEEDED or WARNING means stop and report `checks_not_passed`.
   On WARNING, stop and show every warning (nodes with their tenants, code, details).
   `SYSERR_MC_BACKUP_ERR` is a reminder, satisfied by the verified backup in 4; say so when you ask about it. For any
   other code, do not recommend accepting it. The user either fixes it and has the precheck
   run again, or explicitly accepts it. Ask about each code by name; "go on" is not enough.
6. Tell the user what the scope covers. `system` and `service_engines` can interrupt traffic.
   `system` also blocks virtual service changes until the Service Engines are done.
7. `avi_upgrade` (same arguments, plus `accept_warnings` with exactly the codes the user
   accepted) -> `avi_wait` with the arguments it returned. The
   controllers restart, so errors while waiting are expected. If `avi_upgrade` says the
   request may have started, do not send it again; call `avi_status`.
8. `avi_status` and `sddc_versions`: mark the row `Done` only when `avi_wait` returned
   SUCCEEDED and `avi_status` is healthy with every controller and Service Engine group at
   the target. After a `controller` run (or a run of some groups), list the groups still
   behind and ask: upgrade them now (again from 3 with `service_engines`), or leave them. If
   the user leaves them, mark the row `Done (controller only)` or `Done (some groups)`, say it
   in the final table, and have the user confirm interoperability with the older Service
   Engines before the next step. If SDDC Manager still shows the old version or an unhealthy
   status, report it.
9. Ask the user to check that virtual services and clouds are up and to run the VCF
   configuration drift check, and wait for the answer before the next step.

FAILED or UNKNOWN: mark the row `Failed`, report it and stop. Never roll back or retry.

## Supervisor step

Run this when the run reaches the Supervisor row, at the place the export gives it. The
Supervisor runs on the domain's vCenter, so the vCenter step before it must be done. Never call
`vsp_health` here.

### 1. Read the state and pick the version

Call `supervisor_status` for the domain, without a target first.
- One row per Supervisor. If a Supervisor is already at the export's version, mark its row
  `Skipped`.
- Stop and report it if a Supervisor is not `config_status` RUNNING and `kubernetes_status`
  READY, or its upgrade `state` is not READY. An ERROR state is for the user to resolve in
  vCenter.
- The export names the Supervisor target, often only by Kubernetes minor or VCF release.
  vCenter's versions look like `v1.34.11+vmware.5-vsc9.1.2.0-25946533`: Kubernetes version,
  then `vsc` and the VCF release. Show `available_versions` and match the export to exactly one
  of them. If none or more than one matches (for example a newer Kubernetes minor is also
  offered), ask the user which one. Never pick one yourself, and never use a version that is
  not in `available_versions`.
- Call `supervisor_status` again with that `target_version` and show the compatibility. Report
  `degraded_capabilities` and any `incompatibility_reasons`. INCOMPATIBLE means stop.
- Show `blockers`. A host whose vSphere HA state is not `master` or `connectedToMaster` (often
  left uninitialized by the vCenter upgrade) makes vLCM's host health check fail, and the
  upgrade then stalls at 50% in the host step. Tell the user to run "Reconfigure for vSphere
  HA" on it in vCenter and call `supervisor_status` again. A red host, a host vLCM cannot check
  or a DRS fault: show it and ask the user whether to fix it first.

### 2. Pause: the user checks interoperability

The user does this check, not you. Do not say whether a combination is supported. Show the
current and target Supervisor versions next to the vCenter, ESX and NSX versions from
`sddc_versions` and the Avi version, and ask the user to check in the Broadcom
Interoperability Matrix (https://interopmatrix.broadcom.com):

1. The target Supervisor with the VKS (vSphere Kubernetes Service) version installed on it,
   and with every VKr (Kubernetes release) its VKS clusters run. A Supervisor version can drop
   a VKS version; then VKS is upgraded first, which these tools do not do.
2. The target Supervisor with the vCenter, ESX, NSX and Avi versions in place now and at the
   end of the run.
3. That current to target Supervisor is a supported hop, in the Supervisor release notes.

Then **stop and ask the user to confirm they checked all three and they passed.** Go on only
after an explicit yes at this step. If they are unsure or found a problem, stop.

### 3. Precheck, upgrade, verify

Per Supervisor, strictly in this order:

1. `supervisor_precheck` (domain, supervisor id, target version) ->
   `supervisor_wait_precheck` with the arguments and `since` it returned. If the result has a
   `note`, it may be an earlier run's result: tell the user and ask before going on. Show its
   `host_warnings` as in step 1.
2. Judge the precheck by its `errors`, `warnings` and `unknown`, never by its status alone.
   Any ERROR or unknown condition means stop and report it. On WARNING, show every warning
   (type, description, messages). Do not recommend accepting one. The user either fixes it and
   has the precheck run again, or explicitly accepts it by its type; "go on" is not enough.
3. Tell the user what the upgrade does: the control plane VMs are replaced one at a time, the
   Supervisor components on the ESX hosts are upgraded, and the Supervisor API can be briefly
   unavailable. It can take more than an hour. Ask about a maintenance window.
4. `supervisor_upgrade` (same arguments, plus `accept_warnings` with exactly the types the
   user accepted) -> `supervisor_wait`. If `supervisor_upgrade` says the request may have
   started, do not send it again; call `supervisor_status`. While waiting, report the step and
   percent.
   On STALLED: show the summary, the failed vLCM task messages, `blockers` and one line per
   host (name, Spherelet current and target, compliance, maintenance mode, HA state, overall
   status), then stop for the user. The upgrade is still running and vCenter keeps retrying;
   once the user fixed the cause, call `supervisor_wait` again. Never cancel or retry it.
5. `supervisor_status`: mark the row `Done` only when `supervisor_wait` returned SUCCEEDED and
   the Supervisor is RUNNING and READY at the target. UNHEALTHY, FAILED or UNKNOWN: mark the
   row `Failed`, report it and stop. vCenter can resume a failed Supervisor upgrade; that is
   the user's call, in vCenter. Never retry.
6. Ask the user to check that VKS clusters, Supervisor Services and vSphere Pods are healthy,
   and wait for the answer before the next step.

## Known issues

Issues hit in earlier runs. If you see one again, tell the user it is known, cite the reference
below, and follow the rules here. Do not work around anything else on your own.

### SDDC Manager precheck: "VCF Release <build> not found in LCM Manifest"

Seen on the SDDC_MANAGER precheck for VCF 9.1.1 to 9.1.2, as the only ERROR.
`/var/log/vmware/vcf/lcm/lcm-debug.log` on SDDC Manager shows
`java.lang.RuntimeException: VCF Release 9.1.2.0.25936686 not found in LCM Manifest`, thrown from
`LcmManifestServiceImpl.vmwBomsIdentical` in `CompatibilityPrecheckAction`. The compatibility
check looks the release up by the SDDC Manager build number instead of the VCF release number.
The manifest does contain the release.

- Reference: Broadcom KB 458864 (https://knowledge.broadcom.com/external/article/458864). The
  KB covers 9.1.0 to 9.1.1 only. For 9.1.2 the evidence is one lab report
  (https://cosmin.us/upgrading-vcf-9-1-1-to-vcf-9-1-2-step-by-step/).
- The KB workaround sets `vcf.compatibility.controllers.compatibilityCheckEnabled=false` in
  `/opt/vmware/vcf/lcm/lcm-app/conf/compatibility.flag` and restarts `lcm`. It needs root on
  the appliance. The user decides and applies it; never run it yourself. Offer a Broadcom
  support case as the alternative, since the KB does not cover 9.1.2.
- The precheck can still report the same ERROR after the workaround, while SDDC Manager
  accepts the upgrade. The rule that any precheck ERROR means stop still applies. Run
  `sddc_upgrade` only when the user explicitly tells you to go on despite this specific
  ERROR, and only if it is still the only ERROR.
- After the SDDC Manager upgrade, ask the user to check that the flag is back to `true` and,
  if they had to change it, to restart `lcm` again.

## When the run stops

At the end, or at any stop, show the plan table again with each row marked `Done`,
`Done (controller only)`, `Done (some groups)`, `Skipped`, `Failed`, `Not started` or
`Manual`, so the user sees what is left.

Rules:
- One component at a time. Never start a step while another Fleet, SDDC, Avi, Supervisor or
  backup task is running.
- Stop on any failure (a top-level task status of FAILED, or unhealthy VSP), report it, and
  wait for the user. Never retry on your own.
- Judge success only by the task's top-level status. Failed stages and sub-tasks inside a
  task can recover. For Fleet, that status is the component task's (for example
  `AUTOMATION_PRECHECK_91`), not the `*_PLAN_EXECUTION` task that `fleet_precheck` and
  `fleet_apply` return: Fleet marks the plan execution SUCCEEDED even when the component task
  fails. `fleet_wait` follows the component task and returns its status; trust that.
- COMPLETED_WITH_WARNING is not success: report the warnings and ask the user before
  going on.
- The write tools ask the user for approval each time. If they decline, stop.
