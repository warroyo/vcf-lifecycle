---
name: vcf-upgrade
description: Upgrade VCF 9.x management components (Fleet LCM), then the SDDC Manager component, one at a time, following a pasted VCF Upgrade Planner text export. At an Avi Load Balancer step it pauses for the user to check interoperability, then to back up, download and upload the image, and runs the precheck and upgrade. Shows the whole run plan first. Use when asked to plan or run a VCF 9.1 upgrade.
---

# VCF upgrade

## Step 0: show the whole plan before doing anything

Use read tools only in this step. Make no write call until the user confirms the plan.

1. **Input.** The user pastes the Upgrade Planner text export. If there is no paste, ask for
   it; do not work out an order yourself. Extract the target VCF version and every step in
   the order the export lists them.
2. **Read current state.** Call `fleet_plans` and `fleet_components` for the management
   components. If SDDC Manager settings are configured, call `sddc_versions` (target
   version), `sddc_domains`, `sddc_release` and `sddc_upgradables` (domain and target
   version) for the instance components. If a call fails, show the step as "state unknown" and say why.
3. **Show the plan** as one table, one row per step of the export, in the export's order:

   | # | Component | Current → target | Handled by | Action |
   |---|---|---|---|---|

   - **Handled by**: `Fleet LCM` (phase 1), `SDDC Manager` (phase 2, SDDC Manager
     component only), `Avi controller` (Avi), or `Not handled: do it yourself` (NSX,
     vCenter, Supervisor, ESX, anything else).
   - **Action**: `Skip (already at target)`, the tool sequence it will run (for example
     `precheck → apply`, or `plan domain → download → precheck → upgrade`),
     `user checks interop → user backs up, downloads, uploads → precheck → upgrade` (Avi), or `Manual`.
   - Below the table, list: the domains `sddc_plan` will set and to which version, the
     bundles `sddc_download` will fetch, and that every precheck, apply, plan, download
     and upgrade stops for the user's approval.
   - Flag anything that does not line up: a component in the export that Fleet LCM or SDDC
     Manager does not know, a current version newer than the target, a domain already
     planned to a different version, or a step after a manual one that depends on it.
   - If SDDC Manager reports an Avi cluster but the export has no Avi step, say so and ask
     the user to check that the current Avi version is supported with the target release.
4. **Confirm.** Ask the user to confirm the plan. Start phase 1 only after they do. If the
   state changes during the run, show the updated table before going on.

## Phase 1: management components (Fleet LCM)

Run the Fleet LCM rows of the plan, in the plan's order. Do not reorder.

Per component, strictly in this order:
`vsp_health` -> `fleet_precheck` -> `fleet_wait` -> `fleet_apply` -> `fleet_wait` ->
`vsp_health` -> report the result and mark the row done.

## Phase 2: SDDC Manager instance components

Start only after phase 1 is done. Never call `vsp_health` here; it is for Fleet LCM
components only.

1. **Plan the domain.** If the domain is not planned to the export's target version, call
   `sddc_plan` once for it. Never change an existing plan to a different version; stop and
   tell the user. `sddc_plan` creates no task; check it with `sddc_release`.
2. **Find the bundle.** Call `sddc_upgradables` for the domain and target version. It
   returns the next applicable bundle; the order comes from SDDC Manager, do not choose
   another. Only SDDC_MANAGER is handled. If the next component is NSX, vCenter or ESX,
   stop and list it back to the user as not handled yet.
3. **Per component, strictly in this order:**
   `sddc_download` (only if the download status is not SUCCESSFUL) -> `sddc_wait` ->
   `sddc_precheck` -> `sddc_wait` -> `sddc_precheck_result` -> `sddc_upgrade` ->
   `sddc_wait` -> report the result and mark the row done.
   Each write tool returns an SDDC task id; pass it to `sddc_wait`. The upgrade restarts
   SDDC Manager, so `sddc_wait` can take a long while; that is expected.
   A SUCCESSFUL precheck task does not mean the checks passed: call `sddc_precheck_result`
   with the same id. Any ERROR means stop and report it. A WARNING: report it and ask the
   user before `sddc_upgrade`.

## Avi step

Run this when the run reaches the Avi row, at the place the export gives it (it can be
before, between or after the two phases). Do the parts in order. Do not give the manual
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
  ESX versions from `sddc_versions`, and any Supervisor version in the export. Tell the user
  to look up the Supervisor version if they run one and it is not shown.
- What to check in the Broadcom Interoperability Matrix
  (https://interopmatrix.broadcom.com):
  1. Target Avi with the versions that will be in place right after the Avi step.
  2. Target Avi with the final target versions, and every state between, as the remaining
     steps of the export move vCenter, NSX and the Supervisor.
  3. That current Avi to target Avi is a supported upgrade hop, and which blockers apply, in
     the Avi "Checklist for Upgrade" page of the target line (32.1:
     https://techdocs.broadcom.com/us/en/vmware-security-load-balancing/avi-load-balancer/avi-load-balancer/32-1/vmware-avi-load-balancer-release-notes/checklist-for-upgrade-to-32-1-x.html).

Then **stop and ask the user to confirm they checked all three and they passed.** Go on only
after an explicit yes given at this step; confirming the run plan in step 0 does not count.
If the user is unsure, has not checked, or found a problem, stop: go no further, and do not
reorder the export yourself.

### 3. Manual: back up, download, upload

Only these three are the user's. Fill in the real versions and FQDN.

1. **Back up** from the Avi CLI, then copy the file off the controller. Keep the passphrase;
   the backup cannot be restored without it.
   `export configuration type bundle full_system file /tmp/pre-upgrade.tar.gz`
2. **Download** the controller upgrade package (`.pkg`) whose version is `avi_target_image`
   from the Broadcom support portal, and compare its checksum with the portal's. The VCF
   depot has only the install OVA (`controller-<version>.ova`); it is not an upgrade image.
3. **Upload** it: Administration > Controller > Software > Upload From Computer. Do not
   start the upgrade there: a UI upgrade of a 32.1.1 to 32.1.3 controller that was itself
   upgraded to 32.1.x can roll back (https://knowledge.broadcom.com/external/article/456265).

Stop and wait until the user says all three are done. Start no other step meanwhile.

### 4. Precheck, upgrade, verify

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
4. `avi_precheck` (image uuid, VCF target version, scope) -> `avi_wait` with the arguments it
   returned. Anything but SUCCEEDED or WARNING means stop and report `checks_not_passed`.
   On WARNING, stop and show every warning (nodes with their tenants, code, details).
   `SYSERR_MC_BACKUP_ERR` is a reminder, satisfied by the backup in part 3. For any
   other code, do not recommend accepting it. The user either fixes it and has the precheck
   run again, or explicitly accepts it. Ask about each code by name; "go on" is not enough.
5. Tell the user what the scope covers. `system` and `service_engines` can interrupt traffic.
   `system` also blocks virtual service changes until the Service Engines are done.
6. `avi_upgrade` (same arguments, plus `accept_warnings` with exactly the codes the user
   accepted) -> `avi_wait` with the arguments it returned. The
   controllers restart, so errors while waiting are expected. If `avi_upgrade` says the
   request may have started, do not send it again; call `avi_status`.
7. `avi_status` and `sddc_versions`: mark the row `Done` only when `avi_wait` returned
   SUCCEEDED and `avi_status` is healthy with every controller and Service Engine group at
   the target. After a `controller` run (or a run of some groups), list the groups still
   behind and ask: upgrade them now (again from 3 with `service_engines`), or leave them. If
   the user leaves them, mark the row `Done (controller only)` or `Done (some groups)`, say it
   in the final table, and have the user confirm interoperability with the older Service
   Engines before the next step. If SDDC Manager still shows the old version or an unhealthy
   status, report it.
8. Ask the user to check that virtual services and clouds are up and to run the VCF
   configuration drift check, and wait for the answer before the next step.

FAILED or UNKNOWN: mark the row `Failed`, report it and stop. Never roll back or retry.

## When the run stops

At the end, or at any stop, show the plan table again with each row marked `Done`,
`Done (controller only)`, `Done (some groups)`, `Skipped`, `Failed`, `Not started` or
`Manual`, so the user sees what is left.

Rules:
- One component at a time. Never start a step while another Fleet, SDDC or Avi task is running.
- Stop on any failure (a top-level task status of FAILED, or unhealthy VSP), report it, and
  wait for the user. Never retry on your own.
- Judge success only by the task's top-level status. Failed stages and sub-tasks inside a
  task can recover.
- COMPLETED_WITH_WARNING is not success: report the warnings and ask the user before
  going on.
- The write tools ask the user for approval each time. If they decline, stop.
