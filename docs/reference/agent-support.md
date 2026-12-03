# Agent support and limitations

`vcf-lifecycle` is a standard stdio MCP server, but three MCP features change how well an agent
runs it. The server uses each one when the agent declares it and falls back when it does not.
No fallback weakens the safety checks: the server still refuses unsafe calls and sends no write
without approval.

## Support as of December 2026

| Agent | Elicitation (approvals) | MCP tasks (background waits) | Workflow loads as |
| - | - | - | - |
| Claude Code (terminal) | Yes | Yes, public beta from v2.1.304 | MCP skill |
| Claude Code (desktop app) | Received but not shown ([workaround](../how-to/approve-without-a-prompt.md)) | Not tested | MCP skill |
| Codex | Yes, from v0.129 | Not supported (feature request) | Agent Skill (`npx skills add`) |
| VS Code (GitHub Copilot) | Yes | Not documented | MCP prompt |
| Cursor | Yes; the prompt can fail to show in the Agents window | Not supported | MCP prompt |
| Gemini CLI | Not documented | Not documented | MCP prompt (slash command) |

Agents add these features often. Check your agent's release notes before relying on a row.
Only Claude Code has been tested with this server; the other rows come from each agent's docs
and third-party trackers.

## Without elicitation: no writes

Every write tool asks for approval through MCP elicitation. Without it, the write tools send
nothing and report that approval was not given. Read tools, the plan table and precheck
results still work, so you can plan an upgrade and run the steps in the product UI.

The [approval bypass hook](../how-to/approve-without-a-prompt.md) is a Claude Code feature.
Other agents need a working approval prompt.

## Without MCP tasks: waits hold the session

`fleet_wait`, `sddc_wait`, `sddc_wait_download`, `sddc_wait_precheck` and `avi_wait` follow an upgrade to its end, which can take hours.

- With MCP tasks they run in the background. The session stays free, and Claude Code shows the
  current stage in `/tasks`.
- Without MCP tasks they run as ordinary tool calls. The session is busy until the upgrade
  ends, and the agent's tool timeout must be longer than the upgrade. Codex's default of 60
  seconds cancels every wait. [Register with your agent](../how-to/register-with-your-agent.md)
  shows each agent's timeout setting.

A wait that times out stops only the polling; the upgrade keeps running. Call the wait again
with the same task id, or follow the task in the product UI. A wait does not restart or retry
anything.

## Without the MCP Skills extension: load the workflow yourself

Claude Code loads the `vcf-upgrade` workflow as an MCP skill. Other agents load the same
`SKILL.md` as the `vcf-upgrade` MCP prompt, or as an Agent Skill installed with
`npx skills add`, which must be updated by hand when the server changes. See
[loading the workflow](../how-to/register-with-your-agent.md#loading-the-workflow).

A prompt is loaded once, at the start. In a long run an agent can drop parts of it from its
context. The ordering rules that matter are enforced by the server, not the workflow: one
component at a time, nothing while a task runs, and only the bundle SDDC Manager offers next.

## Passwords

The server reads passwords from its environment. How the agent fills that in differs: VS Code
keeps them in its secret storage, and Claude Code, Codex, Cursor and Gemini CLI take them from
the shell that starts the agent. See
[register with your agent](../how-to/register-with-your-agent.md).
