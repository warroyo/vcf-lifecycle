# vcf-lifecycle

## Overview

An MCP server and a workflow that let an AI agent run VMware Cloud Foundation 9.1 upgrades, one
component at a time, in the order of your Upgrade Planner export. You approve every change. It
works with any agent that runs stdio MCP servers and supports MCP elicitation: Claude Code,
Codex, VS Code, Cursor, Gemini CLI and others.

### Supported components

| Component | Upgraded through |
| - | - |
| VCF management components: Fleet Lifecycle, the VCF Management Services runtime, VCF Operations, VCF Automation and the others in the Fleet plan | Fleet Lifecycle |
| SDDC Manager | SDDC Manager |
| NSX | SDDC Manager |
| vCenter | SDDC Manager |
| ESX | SDDC Manager |
| Avi Load Balancer | Avi controller |
| vSphere Supervisor | vCenter |

The tools for each component are in [tools](docs/reference/tools.md#tools-by-component).

## How it works

1. You paste the Upgrade Planner text export. The `vcf-upgrade` skill reads the live state and
   shows the whole run as one table before it changes anything.
2. For each component it runs the precheck, then the upgrade. Each write tool checks the live
   state, refuses if the call is not safe, and asks for your approval before it sends
   anything.
3. Waits run as background MCP tasks when the agent supports them, so the session stays free
   while an upgrade runs.
4. At an Avi step the skill pauses for you to check interoperability and upload the image.
5. At a Supervisor step it pauses for you to check VKS and VKr interoperability, then runs
   vCenter's Supervisor precheck and upgrade.
6. Before the ESX upgrade it can sync SDDC Manager's ESX depot and vCenter's vLCM depots, build the cluster's new image
   in vSphere Lifecycle Manager and import it into SDDC Manager, after you approve.
7. Before the NSX and vCenter upgrades it shows the age of the last backup and can take a new
   one, to SDDC Manager's backup location by default.
8. The run stops on any failure. Nothing is retried or rolled back.

![The run plan the skill shows after reading an Upgrade Planner export and the live state](docs/images/run-plan.png)

![Claude Code asking for approval before applying the VCF_SDDC_LCM upgrade](docs/images/approval-prompt.png)

More in [architecture](docs/explanation/architecture.md).

## Quick start

You need Python 3.12 or later, [uv](https://docs.astral.sh/uv/) and an MCP agent. The steps
below use Claude Code 2.1.331 or later in the terminal; for Codex, VS Code, Cursor, Gemini CLI
and others see [register with your agent](docs/how-to/register-with-your-agent.md) and
[agent support and limitations](docs/reference/agent-support.md). The Claude
Code desktop app [does not show the approval prompt](docs/how-to/approve-without-a-prompt.md).

1. Register the server. `uvx` fetches and runs it, so there is no separate install step.
   SDDC Manager and Avi are optional; Avi upgrades need all three hosts:

   ```bash
   claude mcp add vcf-lifecycle \
     -e VCF_FLEET_LCM_HOST=https://fleetlcm.example.com \
     -e VCF_SDDC_MANAGER_HOST=https://sddcm.example.com \
     -e VCF_SDDC_USERNAME=administrator@vsphere.local \
     -e VCF_AVI_HOST=https://avi.example.com \
     -e VCF_CA_FILE=/path/to/ca.pem \
     -- uvx --from git+https://github.com/warroyo/vcf-lifecycle vcf-lifecycle
   ```

2. Put the passwords in the shell that starts Claude Code, then start it:

   ```bash
   export VCF_PASSWORD=... VCF_SDDC_PASSWORD=... VCF_AVI_PASSWORD=...
   claude
   ```

3. Build your plan in the [VCF Upgrade Planner](https://vmware.github.io/vcf-upgrade-planner/)
   and click **Save .txt Plan**. Run
   `/vcf-lifecycle:vcf-upgrade` (or your agent's way to load the `vcf-upgrade` prompt) and
   paste the whole file. The format is in
   [Upgrade Planner export](docs/reference/upgrade-planner-export.md).

All settings are in [configuration](docs/reference/configuration.md).

## Repo structure

```
src/vcf_lifecycle/          MCP server: tools, API clients, guards
  skills/vcf-upgrade/       the upgrade workflow, served as an MCP skill and prompt
tests/                      unit tests, all HTTP mocked
scripts/                    env loader and live read-only smoke tests
docs/                       how-to, reference and explanation pages
LICENSE                     MIT
```

See [docs/README.md](docs/README.md) for all documentation.
