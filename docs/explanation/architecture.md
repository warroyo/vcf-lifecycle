# Architecture

The server talks to three APIs: Fleet LCM, SDDC Manager and the Avi controller. With no host
set for SDDC Manager or Avi, those tools return a clear error and the other tools keep working.

## Approvals and refusals

Every write tool checks the live state first and refuses when the call is not safe to send.
Only then does it ask for approval through MCP elicitation. Accept sends the call. Decline or
Esc sends nothing. There are no retry or cancel tools.

![Claude Code asking for approval before applying the VCF_SDDC_LCM upgrade](../images/approval-prompt.png)

The refusals of each tool are in [tools](../reference/tools.md).

## Waiting

`fleet_wait`, `sddc_wait` and `avi_wait` run as MCP tasks, so the session stays free while an
upgrade runs. Claude Code shows each one in `/tasks` with the current stage:

![Claude Code showing fleet_wait as a running MCP task during a Fleet precheck](../images/fleet-wait-task.png)

The waits tolerate errors, because an upgrade can restart the API they poll. Task state is
kept in memory with a 24 hour TTL (`FASTMCP_DOCKET_EXECUTION_TTL` defaults to `PT24H`). A
server restart loses running waits; start the wait again with the same arguments.

## Fleet LCM

`fleet_precheck` and `fleet_apply` each act on exactly one component. Components run in the
order your Upgrade Planner export lists them. VCF_FLEET_LCM must be at the plan's target
before any other component runs.

## SDDC Manager

After the management components, the skill moves to the SDDC Manager instance. It covers the
SDDC Manager component only. `sddc_plan` sets a domain's target release, without custom
patches. `sddc_upgrade` runs only the bundle SDDC Manager says is next. The upgrade restarts
SDDC Manager, so `sddc_wait` tolerates connection errors, 5xx and 401 for about 30 minutes
before giving up.

## Avi Load Balancer

SDDC Manager does not upgrade Avi, and the VCF depot carries only the install OVA. So the
skill pauses twice before it touches the controller:

1. For you to check the versions in the Broadcom Interoperability Matrix. The server does not
   check compatibility itself.
2. For you to back up the configuration, download the `.pkg` from the Broadcom support portal
   and upload it to the controller.

You then choose the scope: the whole system, the controllers only, or Service Engine groups
once the controllers are done. Warnings from the precheck block the upgrade unless you accept
each one by its check code. Errors cannot be accepted.

Reads and a system precheck have run on a live 32.1.3 controller. The upgrade itself, and the
controller and Service Engine scopes, have only run against mocked HTTP.
