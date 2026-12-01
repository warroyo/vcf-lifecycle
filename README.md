# vcf-lifecycle

An MCP server that drives VMware Cloud Foundation 9.1 management-component upgrades through
the Fleet LCM API, then upgrades SDDC Manager through the SDDC Manager API, one component
at a time. At an Avi Load Balancer step, the skill pauses for you to check interoperability,
then upgrades Avi from the image you uploaded. NSX, vCenter, Supervisor and ESX are not handled yet.

## How it works

- Read tools show components, upgrade plans, target versions, tasks and VSP health.
- `fleet_precheck` and `fleet_apply` each act on exactly one component. They refuse when a
  Fleet task is already running, when the component id is not a single real component, and
  when VCF_FLEET_LCM is not yet at the plan's target (unless the component is
  VCF_FLEET_LCM). Then they ask you to approve through MCP elicitation before sending
  anything, and return the Fleet task id.
- `fleet_wait` is a background task that polls a Fleet task every 30 seconds until it
  reaches a terminal status and tolerates transient API errors.
- The server ships a `vcf-upgrade` skill with the step-by-step workflow. Components run in
  the order your Upgrade Planner export lists them.

There are no retry or cancel tools.

`fleet_wait` and `sddc_wait` run as MCP tasks, so the session stays free while an upgrade
runs. Claude Code shows each one in `/tasks` with the current stage:

![Claude Code showing fleet_wait as a running MCP task during a Fleet precheck](docs/images/fleet-wait-task.png)

## SDDC Manager phase

After the management components, the skill moves to the SDDC Manager instance. Step 1 covers
the SDDC Manager component only:

- `sddc_plan` sets a domain's target release (no custom patches). It refuses when an upgrade
  or task is running, when the domain is already planned to a different version, or when
  SDDC Manager does not offer the version.
- `sddc_download`, `sddc_precheck` and `sddc_upgrade` each ask for approval, then return the
  SDDC task id. `sddc_upgrade` refuses unless the bundle is the one SDDC Manager says is
  next, is downloaded, and is the SDDC Manager bundle.
- `sddc_wait` polls an SDDC task. The upgrade restarts SDDC Manager, so it tolerates
  connection errors, 5xx and 401 for about 30 minutes before giving up.
- Read tools: `sddc_domains`, `sddc_release`, `sddc_upgrade_sequence`, `sddc_upgradables`,
  `sddc_bundles`, `sddc_upgrades`, `sddc_task`, `sddc_versions`.

## Avi Load Balancer step

SDDC Manager does not upgrade Avi, and the VCF depot carries only the install OVA. The skill:

1. Reads installed and target versions with `sddc_versions`.
2. Pauses for you to check those versions in the Broadcom Interoperability Matrix. It does
   not check compatibility itself, and goes on only after you confirm.
3. Asks you to back up the configuration, download the `.pkg` from the Broadcom support
   portal and upload it to the controller.
4. Runs `avi_precheck` and `avi_upgrade` through the controller API, each with approval, and
   follows them with `avi_wait`. You choose the scope: the whole system, the controllers only,
   or Service Engine groups once the controllers are done. Precheck warnings block the upgrade unless you accept each one.

Set `VCF_AVI_HOST`, `VCF_AVI_USERNAME` (default `admin`) and `VCF_AVI_PASSWORD`, exported like
the other passwords.

## SDDC Manager settings

Set `VCF_SDDC_MANAGER_HOST`, `VCF_SDDC_USERNAME` and `VCF_SDDC_PASSWORD`. Export the
password in the shell that starts Claude Code, as with `VCF_PASSWORD`; do not pass it with
`claude mcp add -e`. `VCF_CA_FILE` and `VCF_INSECURE` apply to both APIs. With no SDDC host
set, the `sddc_*` tools return a clear error and the Fleet tools keep working.

Each precheck and apply stops for approval in Claude Code. The prompt names the component,
its current and target versions, and the plan. Accept sends the call; Decline or Esc sends
nothing:

![Claude Code asking for approval before applying the VCF_SDDC_LCM upgrade](docs/images/approval-prompt.png)

## Approvals outside the terminal

The approval prompt is an MCP elicitation. The Claude Code terminal shows it. The Claude Code
desktop app currently does not: it receives the request and answers `cancel` without showing
anything, so the write tools send nothing and report that approval was not given. This is a
known Claude Code issue
([anthropics/claude-code#105334](https://github.com/anthropics/claude-code/issues/105334),
[#96043](https://github.com/anthropics/claude-code/issues/96043)).

To run writes from a client that cannot show the prompt, add an `Elicitation` hook that
answers it, gated on a flag file so it is off unless you turn it on. Put it in the
`.claude/settings.local.json` of the project where the server is registered:

```json
{
  "hooks": {
    "Elicitation": [
      {
        "matcher": "vcf-lifecycle",
        "hooks": [
          {
            "type": "command",
            "command": "[ -f ~/.vcf-lifecycle-auto-approve ] && echo '{\"hookSpecificOutput\":{\"hookEventName\":\"Elicitation\",\"action\":\"accept\",\"content\":{}}}' || true"
          }
        ]
      }
    ]
  }
}
```

- `touch ~/.vcf-lifecycle-auto-approve` turns the bypass on; every approval from this
  server is then accepted, in the app and in the terminal.
- `rm ~/.vcf-lifecycle-auto-approve` turns it off; the hook prints nothing and the normal
  prompt is used.
- The server's own checks still run either way: one component at a time, nothing while a
  task is running, only the bundle SDDC Manager offers next.
- The matcher is the server name you registered; change it if yours differs. Hook changes
  apply to sessions started after the edit.

## Quick start

```bash
uv tool install .
claude mcp add vcf-lifecycle \
  -e VCF_FLEET_LCM_HOST=https://fleetlcm.example.com \
  -e VCF_CA_FILE=/path/to/ca.pem \
  -- vcf-lifecycle
```

Export `VCF_PASSWORD` in the shell that starts Claude Code; the server inherits it.
Passing it with `claude mcp add -e` would store it in plain text in `~/.claude.json`.

Set `VCF_INSECURE=true` instead of `VCF_CA_FILE` to skip TLS verification (lab only).
`VCF_USERNAME` defaults to `admin@vsp.local`.

MCP skills need Claude Code 2.1.331 or later. The skill shows up as
`/vcf-lifecycle:vcf-upgrade`. Paste your Upgrade Planner text export into the prompt.

## Development

```bash
cp .env.example .env && source scripts/load-env.sh
uv run pytest
uv run ruff check
uv run python scripts/smoke-readonly.py   # live, GET requests only
uv run python scripts/smoke-sddc-readonly.py   # live SDDC Manager: login and GETs only
```

Tests mock all HTTP. Task state is kept in memory with a 24 hour TTL
(`FASTMCP_DOCKET_EXECUTION_TTL` defaults to `PT24H`), so a server restart loses running
`fleet_wait` tasks; start `fleet_wait` again with the same Fleet task id.

See [docs/reference/tools.md](docs/reference/tools.md) for the tool list.
