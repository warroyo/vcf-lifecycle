# vcf-lifecycle

An MCP server that drives VMware Cloud Foundation 9.1 management-component upgrades through
the Fleet LCM API, one component at a time. v1 covers Fleet LCM only: Avi, SDDC Manager,
NSX, vCenter, Supervisor and ESX are not handled.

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

Each precheck and apply stops for approval in Claude Code. The prompt names the component,
its current and target versions, and the plan:

![Claude Code asking for approval before a SALT_RAAS precheck](docs/images/approval-prompt.png)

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
```

Tests mock all HTTP. Task state is kept in memory with a 24 hour TTL
(`FASTMCP_DOCKET_EXECUTION_TTL` defaults to `PT24H`), so a server restart loses running
`fleet_wait` tasks; start `fleet_wait` again with the same Fleet task id.

See [docs/reference/tools.md](docs/reference/tools.md) for the tool list.
