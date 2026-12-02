# Run writes from a client that cannot show the approval prompt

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
  server is then accepted, in the app and in the terminal. This includes Avi
  upgrades and the precheck warnings they skip, and vCenter, NSX and ESX upgrades.
- `rm ~/.vcf-lifecycle-auto-approve` turns it off; the hook prints nothing and the normal
  prompt is used.
- The server's own checks still run either way: one component at a time, nothing while a
  task is running, only the bundle SDDC Manager offers next.
- The matcher is the server name you registered; change it if yours differs. Hook changes
  apply to sessions started after the edit.
