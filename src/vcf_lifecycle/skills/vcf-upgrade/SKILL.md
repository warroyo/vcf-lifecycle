---
name: vcf-upgrade
description: Upgrade VCF 9.x management components (Fleet LCM) one at a time, starting from a pasted VCF Upgrade Planner text export or a target VCF version. Use when asked to plan or run a VCF 9.1 management upgrade.
---

# VCF management upgrade

1. **Input.** The user pastes the Upgrade Planner text export. Extract the target VCF
   version and the listed management components. If there is no paste, ask for it or for
   the target version. Only Fleet LCM (management) components are in scope. Anything else in
   the plan (Avi, SDDC Manager, NSX, vCenter, Supervisor, ESX) is not handled by this
   server: list those back to the user as not handled.
2. **Map.** Call `fleet_plans` and `fleet_components` to find the plan and the component
   ids. Skip components already at the target version.
3. **Order.** Sequence the remaining components as in `references/upgrade-order.md`.
4. **Per component, strictly in this order:**
   `vsp_health` -> `fleet_precheck` -> `fleet_wait` -> `fleet_apply` -> `fleet_wait` ->
   `vsp_health` -> report the result to the user.

Rules:
- One component at a time. Never start a step while another Fleet task is running.
- Stop on any failure (a top-level task status of FAILED, or unhealthy VSP), report it, and
  wait for the user. Never retry on your own.
- Judge success only by the task's top-level status. Failed stages inside a task can recover.
- The write tools ask the user for approval each time. If they decline, stop.
