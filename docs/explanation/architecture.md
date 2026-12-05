# Architecture

The server talks to four upgrade APIs: Fleet Lifecycle, SDDC Manager, the Avi controller and
vCenter (for the Supervisor). For backups it also talks to the vCenter and NSX Manager of a
domain. It reads the vCenter and NSX hosts from SDDC Manager. With no host set for SDDC Manager or Avi, those tools return a clear error and the
other tools keep working.

## Approvals and refusals

Every write tool checks the live state first and refuses when the call is not safe to send.
Only then does it ask for approval through MCP elicitation. Accept sends the call. Decline or
Esc sends nothing. There are no retry or cancel tools.

![Claude Code asking for approval before applying the VCF_SDDC_LCM upgrade](../images/approval-prompt.png)

The refusals of each tool are in [tools](../reference/tools.md).

## Waiting

`fleet_wait`, `sddc_wait`, `sddc_wait_download`, `sddc_wait_precheck`, `avi_wait`,
`vcenter_backup_wait`, `nsx_backup_wait`, `supervisor_wait_precheck` and `supervisor_wait` run as MCP tasks when the agent supports them, so the
session stays free while an upgrade runs. Claude Code shows each one in `/tasks` with the
current stage:

![Claude Code showing fleet_wait as a running MCP task during a Fleet precheck](../images/fleet-wait-task.png)

An agent without MCP task support runs a wait as an ordinary tool call that lasts until the
upgrade ends, so its tool timeout must be long enough
([register with your agent](../how-to/register-with-your-agent.md)).

The waits tolerate errors, because an upgrade can restart the API they poll. Task state is
kept in memory with a 24 hour TTL (`FASTMCP_DOCKET_EXECUTION_TTL` defaults to `PT24H`). A
server restart loses running waits; start the wait again with the same arguments.

## Fleet Lifecycle

`fleet_precheck` and `fleet_apply` each act on exactly one component. Components run in the
order your Upgrade Planner export lists them. VCF_FLEET_LCM must be at the plan's target
before any other Fleet component runs.

## SDDC Manager

The skill runs the SDDC Manager instance rows where the export puts them: SDDC Manager, NSX
Managers, vCenter, ESX, then NSX Edges and finalize. `sddc_plan` sets a domain's target release, without custom
patches. `sddc_upgrade` runs only the bundle SDDC Manager says is next. The upgrade restarts
SDDC Manager, so `sddc_wait` tolerates connection errors and 5xx for about 2 hours before
giving up.

NSX, vCenter and ESX follow the sequential order SDDC Manager computes; a step is refused until
the steps before it report `SUCCESS`. The optimized maintenance window splits the vCenter upgrade
in two and is not supported. You choose what has an impact: the vCenter mechanism, the cluster,
its image and Quick Boot. One ESX cluster runs at a time, because SDDC Manager takes an image per
cluster.

The SDDC Manager upgrade (`sddc_upgrade`) and the NSX Managers stage (`sddc_upgrade_nsx` stage
`manager`) have run live through these tools, from VCF 9.1.1 to 9.1.2. The
vCenter upgrade, the ESX upgrade and the NSX Edges and finalize stage have so far run only against
mocked HTTP. Their bodies follow the 9.1.2 API schema. The cluster-level ESX request with an image
also matches [one lab's account](https://cosmin.us/vcf-9-1-1-patch-upgrade-order/) of running it.
Nothing confirms the vCenter `resourceId` yet.

## Backups before NSX and vCenter

Before the NSX Managers and vCenter upgrades, the skill shows the age of the newest successful
backup (`backup_status`) and offers to take a new one. `vcenter_backup` starts a file-based
backup job on vCenter, by default to SDDC Manager's backup location, each run in a new folder.
`nsx_backup` starts a backup to the target NSX already has, which SDDC Manager sets. Both ask for
approval and warn when the target is the SDDC Manager appliance itself, since a backup there is
lost with it.

`backup_status` has run against a live 9.1.1 vCenter and NSX. The two backups themselves have
only run against mocked HTTP.

## vSphere Supervisor

SDDC Manager does not upgrade the Supervisor. The tools use the Supervisor upgrade API of the
domain's vCenter (vSphere API 9.1): `supervisor_precheck` runs vCenter's upgrade prechecks for
one target version, and `supervisor_upgrade` starts the upgrade job. vCenter offers only the
versions in `available_versions`, and its compatibility check against vCenter, ESX and NSX runs
before each write. INCOMPATIBLE refuses; COMPATIBLE_AND_DEGRADED is shown in the approval.

The upgrade needs a finished precheck for the same version with no errors. vCenter has one
switch for all precheck warnings, so the tool sends it only when the user accepts every warning
by its condition type, as for Avi.

The server does not check VKS or VKr compatibility. The skill pauses for the user to check it,
as it does for Avi, because a Supervisor version can drop support for the VKS version that runs
on it.

During the "upgrade host" step the Supervisor API only reports INPROGRESS at 50%. The work is
vSphere Lifecycle Manager's: it applies the new Spherelet solution to each Supervisor cluster and
puts the hosts in maintenance mode one at a time. When vLCM's host health check fails, vCenter
retries the apply about once an hour and the Supervisor never leaves 50%. So the tools also read
the cluster's vLCM tasks, the hosts (vSphere HA state, overall status, vLCM compliance) and DRS
faults through the VI JSON API, which accepts the same `/api` session, and name the blockers.
`supervisor_wait` returns STALLED on a failed apply instead of waiting out its timeout.

`supervisor_status`, with the host and vLCM task reads, has run against a live 9.1.2 vCenter
during a stalled 9.1.1 to 9.1.2 Supervisor upgrade. The compatibility check has run live too. The precheck, the upgrade and both waits have only run against mocked HTTP.
The request bodies and paths come from that vCenter's vAPI metadata.

## ESX cluster images

SDDC Manager upgrades ESX to a cluster image it already has. The export's procedures "Build ESX
image in vCenter" and "Importing Images for Lifecycle" make that image. `esx_image_build` does
the first with vSphere Lifecycle Manager's draft API: it copies the cluster's image into a
draft, changes only the base image, validates it and commits it. It never remediates; SDDC
Manager's ESX upgrade does. `esx_image_import` then refers SDDC Manager to that cluster's image,
or to an image of vCenter's image library.

Everything else goes through SDDC Manager: the hosts' installed ESX, image compliance, SDDC
Manager's cluster images, the image library (SDDC Manager's repository images query), the depot
sync state, the UMDS depot sync and the import. SDDC Manager 9.1 has no operation that composes
an image, no read of a cluster's desired image, the vLCM depot contents or drafts, and no sync
of vLCM's depots, so the build, `esx_vlcm_sync` and those reads use the vCenter API.

Two depot syncs are involved. SDDC Manager's UMDS sync (`esx_depot_sync`) fills SDDC Manager's
patch store, which is one of the online depots vLCM reads. vLCM only sees new content in any of
its depots after its own sync, which otherwise runs once a day; `esx_vlcm_sync` runs it now.

The tool keeps the vendor add-on and components as they are. It does not decide whether they
fit the new base image; vLCM's validation does, and the tool commits nothing that fails it. A
new add-on or component version is the user's choice.

`esx_image_status` has run against a live 9.1.2 SDDC Manager and vCenter. The vCenter draft
paths come from that vCenter's vAPI metadata, and the SDDC Manager writes follow the 9.1.1 API
reference. The import's REFERRED body with `vCenterId` and `clusterId` was accepted by a live 9.1.2 SDDC
Manager, and a vLCM depot sync through the same vCenter API was run by hand; the draft, the
commit and the UMDS sync have only run against mocked HTTP.

## Avi Load Balancer

SDDC Manager does not upgrade Avi, and the VCF depot carries only the install OVA. So the
skill pauses twice before it touches the controller:

1. For you to check the versions in the Broadcom Interoperability Matrix. The server does not
   check compatibility itself.
2. For you to download the `.pkg` from the Broadcom support portal and upload it to the
   controller.

`avi_backup` then saves a full-system bundle and checks it. The passphrase is written before the
export starts, in its own folder, because a bundle without it cannot be restored.

You also choose the scope: the whole system, the controllers only, or Service Engine groups
once the controllers are done. Warnings from the precheck block the upgrade unless you accept
each one by its check code. Errors cannot be accepted.

Reads and a system precheck have run on a live 32.1.3 controller. The upgrade itself, and the
controller and Service Engine scopes, have only run against mocked HTTP.
