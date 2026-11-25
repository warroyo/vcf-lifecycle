---
name: vcf-upgrade
description: Upgrade VCF 9.x management components (Fleet LCM), then the SDDC Manager component, one at a time, following a pasted VCF Upgrade Planner text export. Use when asked to plan or run a VCF 9.1 upgrade.
---

# VCF upgrade

## Phase 1: management components (Fleet LCM)

1. **Input.** The user pastes the Upgrade Planner text export. If there is no paste, ask for
   it; do not work out an order yourself. Extract the target VCF version and the steps in
   the order the export lists them. Fleet LCM (management) components are phase 1; the
   SDDC Manager component is phase 2. Anything else in the plan (Avi, NSX, vCenter,
   Supervisor, ESX) is not handled by this server: list those back to the user as not
   handled yet.
2. **Map.** Call `fleet_plans` and `fleet_components` to find the plan and the component
   ids. Skip components already at the target version.
3. **Order.** Run the components in the order the export lists them. Do not reorder.
4. **Per component, strictly in this order:**
   `vsp_health` -> `fleet_precheck` -> `fleet_wait` -> `fleet_apply` -> `fleet_wait` ->
   `vsp_health` -> report the result to the user.

## Phase 2: SDDC Manager instance components

Start only after phase 1 is done. Never call `vsp_health` here; it is for Fleet LCM
components only.

1. **Plan.** Call `sddc_domains`, then `sddc_release` for each domain. If the domain is not
   planned to the export's target version, call `sddc_plan` once for it. Never change an
   existing plan to a different version; stop and tell the user.
2. **Find the bundle.** Call `sddc_upgradables` for the domain and target version. It
   returns the next applicable bundle; the order comes from SDDC Manager, do not choose
   another. Only SDDC_MANAGER is handled. If the next component is NSX, vCenter or ESX,
   stop and list it back to the user as not handled yet.
3. **Per component, strictly in this order:**
   `sddc_download` (only if the download status is not SUCCESSFUL) -> `sddc_wait` ->
   `sddc_precheck` -> `sddc_wait` -> `sddc_precheck_result` -> `sddc_upgrade` -> `sddc_wait` -> report the result
   to the user. Each write tool returns an SDDC task id; pass it to `sddc_wait`. The
   upgrade restarts SDDC Manager, so `sddc_wait` can take a long while; that is expected.
   A SUCCESSFUL precheck task does not mean the checks passed: call `sddc_precheck_result`
   with the same id. Any ERROR means stop and report it. A WARNING: report it and ask the
   user before `sddc_upgrade`.
   `sddc_plan` creates no task, so there is nothing to wait for; check it with `sddc_release`.

Rules:
- One component at a time. Never start a step while another Fleet or SDDC task is running.
- Stop on any failure (a top-level task status of FAILED, or unhealthy VSP), report it, and
  wait for the user. Never retry on your own.
- Judge success only by the task's top-level status. Failed stages and sub-tasks inside a
  task can recover.
- COMPLETED_WITH_WARNING is not success: report the warnings and ask the user before
  going on.
- The write tools ask the user for approval each time. If they decline, stop.
