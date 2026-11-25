---
name: vcf-upgrade
description: Upgrade VCF 9.x management components (Fleet LCM), then the SDDC Manager component, one at a time, following a pasted VCF Upgrade Planner text export. Shows the whole run plan first. Use when asked to plan or run a VCF 9.1 upgrade.
---

# VCF upgrade

## Step 0: show the whole plan before doing anything

Use read tools only in this step. Make no write call until the user confirms the plan.

1. **Input.** The user pastes the Upgrade Planner text export. If there is no paste, ask for
   it; do not work out an order yourself. Extract the target VCF version and every step in
   the order the export lists them.
2. **Read current state.** Call `fleet_plans` and `fleet_components` for the management
   components. If SDDC Manager settings are configured, call `sddc_domains`, `sddc_release`
   and `sddc_upgradables` (domain and target version) for the instance components. If a
   call fails, show the step as "state unknown" and say why.
3. **Show the plan** as one table, one row per step of the export, in the export's order:

   | # | Component | Current → target | Handled by | Action |
   |---|---|---|---|---|

   - **Handled by**: `Fleet LCM` (phase 1), `SDDC Manager` (phase 2, SDDC Manager
     component only), or `Not handled: do it yourself` (Avi, NSX, vCenter, Supervisor,
     ESX, anything else).
   - **Action**: `Skip (already at target)`, the tool sequence it will run (for example
     `precheck → apply`, or `plan domain → download → precheck → upgrade`), or `Manual`.
   - Below the table, list: the domains `sddc_plan` will set and to which version, the
     bundles `sddc_download` will fetch, and that every precheck, apply, plan, download
     and upgrade stops for the user's approval.
   - Flag anything that does not line up: a component in the export that Fleet LCM or SDDC
     Manager does not know, a current version newer than the target, a domain already
     planned to a different version, or a step after a manual one that depends on it.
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

## When the run stops

At the end, or at any stop, show the plan table again with each row marked `Done`,
`Skipped`, `Failed`, `Not started` or `Manual`, so the user sees what is left.

Rules:
- One component at a time. Never start a step while another Fleet or SDDC task is running.
- Stop on any failure (a top-level task status of FAILED, or unhealthy VSP), report it, and
  wait for the user. Never retry on your own.
- Judge success only by the task's top-level status. Failed stages and sub-tasks inside a
  task can recover.
- COMPLETED_WITH_WARNING is not success: report the warnings and ask the user before
  going on.
- The write tools ask the user for approval each time. If they decline, stop.
