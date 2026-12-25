---
name: orca-cli
description: Agent-first CLI driving OrcaSlicer Nightly's 242-command native MCP server, pure-offline .3mf inspection, declarative parametric CAD, guided onboarding, and pre-print QA checks. Use whenever inspecting .3mf files, slicing models via OrcaSlicer MCP, running parametric CAD plans, verifying print readiness, or automating OrcaSlicer.
---

# `orca-cli` Skill

`orca-cli` is a zero-dependency, agent-first CLI (typically installed on `PATH` at `~/.local/bin/orca-cli`, repo: `https://github.com/mgalpert/orca-cli`) that unifies:
1. **OrcaSlicer Nightly's 242-command native MCP server** (JSON-RPC 2.0 over HTTP, automatic unlisted `tool_call` routing for all 102 Design CAD commands, automatic `app_wait` job polling).
2. **Pure-offline `.3mf` analysis & pre-print QA audits** (works even when OrcaSlicer is not installed or running).
3. **Guided onboarding (`orca-cli init`)** that narrows down workflows, session defaults, default printer/filament, and recommended command groups.

## Critical Safety Rules

- **NEVER start a physical print automatically.** `orca-cli send` defaults to `--dry-run` and NEVER clicks Start Print. Even with `--no-dry-run --confirm`, it only opens OrcaSlicer's Send dialog for human review.
- **ALWAYS pass `--agent` (or `--json`)** when calling `orca-cli` from an AI agent to get the deterministic JSON envelope:
  ```json
  {"ok": true, "command": "...", "data": {}, "warnings": [], "errors": []}
  ```
  Global flags (`--agent`, `--json`, `--human`, `--port`, `--token`, `--bin`, `--datadir`, `--timeout`) work **before or after** any subcommand.

## Quick Start & Golden Workflows

### 1. Discover capabilities, check host health & onboard
```bash
orca-cli agent-context
orca-cli doctor --agent

# Agent-led onboarding: fetch structured questions + detected host defaults, ask the user, then apply
orca-cli init --questions --agent
orca-cli init --non-interactive --workflow slicing --session-mode isolated --printer "Voron 2.4 350@0.4" --filament "Generic PLA" --agent

# Inspect or clear saved config
orca-cli config show --agent
orca-cli config reset --agent
```

### 2. Pure-offline `.3mf` inspection & QA Gate (no slicer needed!)
```bash
# Fast offline audit: plates, ETA, weight, filament maps, bounding boxes,
# different_settings_to_system GUI-reset risk, non-unit scales, dual-nozzle exclusion checks
orca-cli inspect path/to/plate.3mf --agent

# Pre-print QA gate + optional OrcaSlicer MCP Prepare/Preview screenshots & live plate_slice_stats
orca-cli qa path/to/plate.3mf --agent
orca-cli qa path/to/plate.3mf --screenshot-dir ./qa_shots --agent
```

### 3. Manage an OrcaSlicer Nightly MCP Session
```bash
# Uses defaults from `orca-cli init` (isolated datadir by default; avoids macOS keychain prompts)
orca-cli session start --agent

# Explicit flags override saved onboarding config
orca-cli session start --cad --printer "Voron 2.4 350@0.4" --vendor Voron --agent

# Attach to an already-running OrcaSlicer --mcp instance (reads <datadir>/mcp/server.json)
orca-cli session start --attach --agent

# Use real user profile instead of isolated datadir
orca-cli session start --user-profile --agent

# Check health or stop/detach cleanly
orca-cli session status --agent
orca-cli session stop --agent
```
Session metadata (with ephemeral local bearer token) is stored at `~/.config/orca-cli/session.json` with `0600` permissions.

### 4. Search, Describe & Call any of the 242 Native OrcaSlicer MCP Commands
```bash
orca-cli tools --recommended --agent      # narrowed to your configured workflow groups
orca-cli tools --search slice --agent
orca-cli tools --group Design --agent
orca-cli tools --refresh --agent          # sync with live OrcaSlicer MCP server
orca-cli describe plate_slice --agent
orca-cli call app_state --agent
orca-cli call plate_slice '{"plates": "all", "preview": true}' --wait --agent
```
Unlisted commands (such as all 102 `Design` CAD commands) are automatically routed through OrcaSlicer's `tool_call` wrapper.

### 5. End-to-End Slicing Workflow
```bash
orca-cli slice model.stl \
  --auto-start \
  --printer "MyKlipper 0.4 nozzle" \
  --process "0.20mm Standard @MyKlipper" \
  --set layer_height=0.28 \
  --set brim_type=outer_only \
  --orient --arrange \
  --export-3mf out_sliced.3mf \
  --screenshot preview.png \
  --agent
```

### 6. Declarative Parametric CAD Workflow (102 Design Commands)
Create a JSON plan:
```json
{
  "name": "simple_bracket",
  "new_design": true,
  "steps": [
    {"tool": "sketch_new", "args": {"plane": "XY"}},
    {"tool": "sketch_rectangle", "args": {"x1": 0, "y1": 0, "x2": 40, "y2": 20}},
    {"tool": "solid_extrude", "args": {"distance": 6}}
  ]
}
```
Validate offline, then execute:
```bash
orca-cli cad plan.json --dry-run --agent
orca-cli cad plan.json --print-check --export-step bracket.step --commit-to-plate --screenshot cad.png --agent
```

### 7. Native Screenshots & Safe Handoff
```bash
orca-cli screenshot preview.png --target main --agent

# Dry-run first (always runs QA checks first)
orca-cli send out_sliced.3mf --agent

# Open OrcaSlicer's Send dialog for human review (never starts a physical print)
orca-cli send out_sliced.3mf --no-dry-run --confirm --agent
```

## Automatic Offline `.3mf` Audits
- **`different_settings_to_system` audit**: Catches custom overrides (`layer_height`, `brim_type`, `additional_cooling_fan_speed=0`) that OrcaSlicer GUI could silently reset if unlisted.
- **Geometry & plate sanity**: Extracts world bounding boxes, flags `outside=true` build-volume errors, flags non-unit scales, and catches dual-nozzle exclusion-zone violations when applicable.
- **Anti-warp advisory**: Flags high Aux Fan or low Textured PEI temps on large (>= 150 mm) PLA parts.
