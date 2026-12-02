# Register the server with your agent

`vcf-lifecycle` is a standard MCP server over stdio. Any agent that runs stdio MCP servers can
use it. This page shows the setup for the common ones.

The server reads its settings only from environment variables (see
[configuration](../reference/configuration.md)). Put hosts and user names in the agent's
config. Keep passwords out of it: each example below takes them from your shell or from the
agent's secret prompt instead.

Install the server first:

```bash
uv tool install git+https://github.com/warroyo/vcf-lifecycle
```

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
command = "vcf-lifecycle"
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
      "command": "vcf-lifecycle",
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
      "command": "vcf-lifecycle",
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
      "command": "vcf-lifecycle",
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

Most agents take the same JSON shape: a server named `vcf-lifecycle`, the command
`vcf-lifecycle`, and the variables from [configuration](../reference/configuration.md) in
`env`. Use the agent's own way to read passwords from the environment or a secret store.

## Loading the workflow

`SKILL.md` in the installed package is the only copy of the workflow. The server offers it
two ways, and the Agent Skill below links to the same file, so all three stay in step when you
upgrade the server:

- **As an MCP skill** (`skill://vcf-upgrade/SKILL.md`, the MCP Skills extension). Claude Code
  shows it as `/vcf-lifecycle:vcf-upgrade`. Few other agents support this extension yet.
- **As an MCP prompt** named `vcf-upgrade`, for agents that list MCP prompts. Its optional
  `planner_export` argument takes the Upgrade Planner text; you can also paste the export
  after the prompt loads.

### The workflow as an Agent Skill

For agents that read [Agent Skills](https://agentskills.io) from a folder, Codex for one, link
the packaged skill into that folder:

```bash
vcf-lifecycle install-skill                  # links ~/.agents/skills/vcf-upgrade
vcf-lifecycle install-skill ~/.codex/skills  # or another skills folder
```

It is a symbolic link to the installed package, so `uv tool upgrade vcf-lifecycle` updates the
skill too. Run it again if you reinstall the server with a different Python version.
