# Register the server with your agent

`vcf-lifecycle` is a standard MCP server over stdio. Any agent that runs stdio MCP servers can
use it. This page shows the setup for the common ones.

The server reads its settings only from environment variables (see
[configuration](../reference/configuration.md)). Put hosts and user names in the agent's
config. Keep passwords out of it: each example below takes them from your shell or from the
agent's secret prompt instead.

Every example runs the server with [`uvx`](https://docs.astral.sh/uv/guides/tools/), the
usual way to run a Python MCP server: the agent starts `uvx`, which fetches the server from
GitHub into uv's cache on first start and runs it. There is no separate install step. You need
[uv](https://docs.astral.sh/uv/) and Python 3.12 or later.

To pick up a newer version, clear the cached copy with `uv cache clean vcf-lifecycle` and
restart the agent.

Before you choose an agent, check [agent support and limitations](../reference/agent-support.md).
An agent needs MCP elicitation for any write, and an agent without MCP tasks needs a tool
timeout longer than the longest upgrade.

## Claude Code

Follow the [quick start](../../README.md#quick-start). Claude Code loads the workflow as the
MCP skill `/vcf-lifecycle:vcf-upgrade`, so there is nothing else to install.

## Codex

In `~/.codex/config.toml`:

```toml
[mcp_servers.vcf-lifecycle]
command = "uvx"
args = ["--from", "git+https://github.com/warroyo/vcf-lifecycle", "vcf-lifecycle"]
# Seconds. The first start fetches the server, which can exceed the default of 10.
startup_timeout_sec = 120
# Passed through from the shell that starts Codex; only the names are stored here.
env_vars = ["VCF_PASSWORD", "VCF_SDDC_PASSWORD", "VCF_AVI_PASSWORD"]
# Seconds. The default of 60 cancels every wait tool.
tool_timeout_sec = 14400

[mcp_servers.vcf-lifecycle.env]
VCF_FLEET_LCM_HOST = "https://fleetlcm.example.com"
VCF_SDDC_MANAGER_HOST = "https://sddcm.example.com"
VCF_SDDC_USERNAME = "administrator@vsphere.local"
VCF_AVI_HOST = "https://avi.example.com"
VCF_CA_FILE = "/path/to/ca.pem"
```

Export the passwords in the shell, then start `codex`. Install the workflow as an Agent Skill
(see [the workflow as an Agent Skill](#the-workflow-as-an-agent-skill)) and ask Codex to use
the `vcf-upgrade` skill.

## VS Code (GitHub Copilot)

In `.vscode/mcp.json`. VS Code asks for each password once and keeps it in its secret
storage:

```json
{
  "inputs": [
    { "type": "promptString", "id": "vcf-password", "description": "Fleet Lifecycle password", "password": true },
    { "type": "promptString", "id": "sddc-password", "description": "SDDC Manager password", "password": true },
    { "type": "promptString", "id": "avi-password", "description": "Avi password", "password": true }
  ],
  "servers": {
    "vcf-lifecycle": {
      "type": "stdio",
      "command": "uvx",
      "args": ["--from", "git+https://github.com/warroyo/vcf-lifecycle", "vcf-lifecycle"],
      "env": {
        "VCF_FLEET_LCM_HOST": "https://fleetlcm.example.com",
        "VCF_PASSWORD": "${input:vcf-password}",
        "VCF_SDDC_MANAGER_HOST": "https://sddcm.example.com",
        "VCF_SDDC_USERNAME": "administrator@vsphere.local",
        "VCF_SDDC_PASSWORD": "${input:sddc-password}",
        "VCF_AVI_HOST": "https://avi.example.com",
        "VCF_AVI_PASSWORD": "${input:avi-password}",
        "VCF_CA_FILE": "/path/to/ca.pem"
      }
    }
  }
}
```

Start the workflow with the `vcf-upgrade` prompt: type `/mcp.vcf-lifecycle.vcf-upgrade` in
chat.

## Cursor

In `~/.cursor/mcp.json`, reading the passwords from the environment Cursor was started with:

```json
{
  "mcpServers": {
    "vcf-lifecycle": {
      "type": "stdio",
      "command": "uvx",
      "args": ["--from", "git+https://github.com/warroyo/vcf-lifecycle", "vcf-lifecycle"],
      "env": {
        "VCF_FLEET_LCM_HOST": "https://fleetlcm.example.com",
        "VCF_PASSWORD": "${env:VCF_PASSWORD}",
        "VCF_SDDC_MANAGER_HOST": "https://sddcm.example.com",
        "VCF_SDDC_USERNAME": "administrator@vsphere.local",
        "VCF_SDDC_PASSWORD": "${env:VCF_SDDC_PASSWORD}",
        "VCF_AVI_HOST": "https://avi.example.com",
        "VCF_AVI_PASSWORD": "${env:VCF_AVI_PASSWORD}",
        "VCF_CA_FILE": "/path/to/ca.pem"
      }
    }
  }
}
```

Start the workflow with the `vcf-upgrade` prompt, or install it as an Agent Skill.

## Gemini CLI

In `~/.gemini/settings.json`. Gemini CLI expands `$VAR` in `env` from its own environment:

```json
{
  "mcpServers": {
    "vcf-lifecycle": {
      "command": "uvx",
      "args": ["--from", "git+https://github.com/warroyo/vcf-lifecycle", "vcf-lifecycle"],
      "timeout": 14400000,
      "env": {
        "VCF_FLEET_LCM_HOST": "https://fleetlcm.example.com",
        "VCF_PASSWORD": "$VCF_PASSWORD",
        "VCF_SDDC_MANAGER_HOST": "https://sddcm.example.com",
        "VCF_SDDC_USERNAME": "administrator@vsphere.local",
        "VCF_SDDC_PASSWORD": "$VCF_SDDC_PASSWORD",
        "VCF_AVI_HOST": "https://avi.example.com",
        "VCF_AVI_PASSWORD": "$VCF_AVI_PASSWORD",
        "VCF_CA_FILE": "/path/to/ca.pem"
      }
    }
  }
}
```

`timeout` is in milliseconds. Start the workflow with `/vcf-upgrade`, which Gemini CLI makes
from the server's prompt.

## Any other agent

Most agents take the same JSON shape: a server named `vcf-lifecycle`, the command `uvx` with
the arguments `--from git+https://github.com/warroyo/vcf-lifecycle vcf-lifecycle`, and the variables from [configuration](../reference/configuration.md) in
`env`. Use the agent's own way to read passwords from the environment or a secret store.

## Loading the workflow

`SKILL.md` is the only copy of the workflow. Agents reach it one of three ways:

- **As an MCP skill** (`skill://vcf-upgrade/SKILL.md`, the MCP Skills extension), served by
  the running server, so it always matches the server version. Claude Code shows it as
  `/vcf-lifecycle:vcf-upgrade`. Few other agents support this extension yet.
- **As an MCP prompt** named `vcf-upgrade`, also served by the server, for agents that list
  MCP prompts. Its optional `planner_export` argument takes the Upgrade Planner text; you can
  also paste the export after the prompt loads.
- **As an Agent Skill** installed from this repo, for agents that read skills from a folder.

### The workflow as an Agent Skill

For agents that read [Agent Skills](https://agentskills.io) from a folder, Codex for one,
install it with the [skills CLI](https://github.com/vercel-labs/skills):

```bash
npx skills add warroyo/vcf-lifecycle --skill vcf-upgrade -g -a codex
```

`-a` names the agent; repeat it for more than one. This copies `SKILL.md` into the agent's
skills folder, so it does not follow server upgrades on its own: run `npx skills update` when
you update the server.

Do not install it this way for Claude Code. Claude Code already loads the skill from the
server, and a second copy shows up as a separate `/vcf-upgrade` that can fall behind.
