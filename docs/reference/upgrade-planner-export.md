# Upgrade Planner export

The `vcf-upgrade` skill takes one input: the text export (`.txt`) of a plan from the
[VCF Upgrade Planner](https://vmware.github.io/vcf-upgrade-planner/). Paste the whole file into
the session when the skill asks for it. Without it the skill does not start; it never works out
an order on its own.

## Where it comes from

The planner is a four-step wizard: **Scope**, **Environment**, **Goal & Topology** and
**Upgrade Plan**. On the plan page, two buttons give the same text:

| Button | Result |
| - | - |
| 💾 Save .txt Plan | Downloads `<page title>_Change_Request.txt` |
| 📋 Copy for Jira / CAB | Copies the same text to the clipboard |

The PDF export is not an input the skill reads.

## Format

The export is Jira wiki markup:

| Line | Example | What the skill reads |
| - | - | - |
| `h2. Change Request Plan: VCF <from> to VCF <target>` | `h2. Change Request Plan: VCF 9.1.x to VCF 9.1.2` | The target VCF version |
| `* *Current ... Version:* <version>` | `* *Current vCenter Version:* 9.1.1.0` | Compared with the live version; the live one wins |
| `h4. Phase <n>: <title>` | `h4. Phase 5: NSX Local Manager Patch (9.1.1.0 → 9.1.2.0)` | One phase. The order of the phases is the order of the run |
| `*Step <n>: <title>*` | `*Step 1: NSX Local Manager Patch (9.1.1.0 → 9.1.2.0)*` | The component and its current and target versions |
| `*Important Warnings & Notices:*` | | Shown before the step. Dependencies listed here set the order inside the phase |
| `*Execution Procedures:*` | `# Build ESX image in vCenter` | Each procedure the tools do not run becomes a manual step |

## How phases map to components

The skill matches each phase by the component its title names, not by exact wording, because
titles vary between exports.

| Phase names | Run by |
| - | - |
| The VCF management services fleet lifecycle component | Fleet Lifecycle: Fleet Lifecycle first, then the other VCF management components in the Fleet plan that have no phase of their own |
| VCF Automation, VCF Operations or another VCF management component | Fleet Lifecycle |
| Avi Load Balancer | Avi controller |
| SDDC Manager, NSX Local Manager, vCenter, ESX hosts, NSX finalize | SDDC Manager |
| vSphere Supervisor | vCenter of the domain |
| Anything else | Manual: the skill stops until you say the step is done |

A title that matches no component, or more than one, becomes a manual step, and the skill asks
you about it.

## What the skill shows

Before it changes anything, the skill reads the live state and shows the whole run as one
table, one row per step of the export, in the export's order. Below the table it lists what it
will do in SDDC Manager, every place the export and the live state disagree (the live state
wins), the export's warnings, and the questions you must answer before it starts.

![The run plan for a VCF 9.1.x to 9.1.2 export: Fleet Lifecycle, Avi, SDDC Manager, NSX, vCenter, ESX and manual rows, with the export mismatches listed below](../images/run-plan.png)
