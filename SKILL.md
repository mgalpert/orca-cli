---
name: orca-cli
description: Agent-first CLI driving OrcaSlicer Nightly's 242-command native MCP server, pure-offline .3mf inspection, declarative parametric CAD, and read-only Bambu Lab H2C QA checks. Use whenever inspecting .3mf files, slicing models via OrcaSlicer MCP, running parametric CAD plans, verifying Bambu Lab H2C print readiness, or checking H2C AMS/nozzle status.
---

# `orca-cli` Skill

`orca-cli` is a zero-dependency, agent-first CLI (typically installed on `PATH` at `~/.local/bin/orca-cli`, repo: `https://github.com/mgalpert/orca-cli`) that unifies:
1. **OrcaSlicer Nightly's 242-command native MCP server** (JSON-RPC 2.0 over HTTP, automatic unlisted `tool_call` routing for all 102 Design CAD commands, automatic `app_wait` job polling).
2. **Pure-offline `.3mf` analysis & H2C QA audits** (works even when OrcaSlicer is not installed or running).
3. **Strictly read-only Bambu Lab H2C live telemetry** via `bambu-pp-cli` (nozzle inventory, AMS trays & remaining weight, active print errors).

## Critical Safety Rules

- **NEVER start a physical print automatically.** `orca-cli send` defaults to `--dry-run` and NEVER clicks Start Print. Even with `--via orca --no-dry-run --confirm`, it only opens OrcaSlicer's Send dialog for human review; with `--via bambu-studio --no-dry-run --open`, it opens the `.3mf` in Bambu Studio for the user.
- **NEVER print, log, or embed `BAMBU_ACCESS_CODE`.** `orca-cli h2c` and `orca-cli qa --live-h2c` source `~/.config/bambu-pp-cli/env` silently inside a subshell and only call read-only `bambu-pp-cli` subcommands.
- **ALWAYS pass `--agent` (or `--json`)** when calling `orca-cli` from an AI agent to get the deterministic JSON envelope:
  ```json
  {"ok": true, "command": "...", "data": {}, "warnings": [], "errors": []}
  ```
  Global flags (`--agent`, `--json`, `--port`, `--token`, `--bin`, `--datadir`, `--timeout`) work **before or after** any subcommand.

## Quick Start & Golden Workflows

### 1. Discover capabilities & check host health
```bash
orca-cli agent-context
orca-cli doctor --agent
```

### 2. Pure-offline `.3mf` inspection & H2C QA Gate (no slicer needed!)
```bash
# Fast offline audit: plates, ETA, weight, H2C Left/Right filament_maps,
# different_settings_to_system GUI-reset risk, H2C X < 25mm Left-only exclusion zone, non-unit scales
orca-cli inspect path/to/plate.3mf --agent

# Full pre-print QA gate + live read-only H2C nozzle/AMS cross-check
orca-cli qa path/to/plate.3mf --live-h2c --agent

# Optional: add Bambu Studio CLI ETA/weight cross-check or OrcaSlicer MCP Prepare/Preview screenshots
orca-cli qa path/to/plate.3mf --live-h2c --studio-crosscheck --agent
orca-cli qa path/to/plate.3mf --live-h2c --screenshot-dir ./qa_shots --agent
```

### 3. Read-only Bambu Lab H2C status & AMS inventory
```bash
orca-cli h2c status --agent   # state, print_error, 0.4mm HS01 vs HH01 nozzle counts, loaded trays
orca-cli h2c ams --agent      # per-unit temp/humidity, tray colors, remaining % & estimated grams
```

### 4. Manage an OrcaSlicer Nightly MCP Session
```bash
# Isolated seeded datadir (avoids macOS keychain prompts via use_encrypted_token_file=true)
orca-cli session start --cad --printer "Bambu Lab H2C@0.4" --agent

# Attach to an already-running OrcaSlicer --mcp instance (reads <datadir>/mcp/server.json)
orca-cli session start --attach --agent

# Use real user profile instead of isolated datadir
orca-cli session start --user-profile --agent

# Check health or stop/detach cleanly
orca-cli session status --agent
orca-cli session stop --agent
```
Session metadata (with ephemeral local bearer token) is stored at `~/.config/orca-cli/session.json` with `0600` permissions.

### 5. Search, Describe & Call any of the 242 Native OrcaSlicer MCP Commands
```bash
orca-cli tools --search slice --agent
orca-cli tools --group Design --agent
orca-cli tools --refresh --agent          # sync with live OrcaSlicer MCP server
orca-cli describe plate_slice --agent
orca-cli call app_state --agent
orca-cli call plate_slice '{"plates": "all", "preview": true}' --wait --agent
```
Unlisted commands (such as all 102 `Design` CAD commands) are automatically routed through OrcaSlicer's `tool_call` wrapper.

### 6. End-to-End Slicing Workflow
```bash
orca-cli slice model.stl \
  --auto-start \
  --printer "Bambu Lab H2C 0.4 nozzle" \
  --process "0.20mm Standard @BBL H2C" \
  --set layer_height=0.28 \
  --set brim_type=outer_only \
  --orient --arrange \
  --export-3mf out_sliced.3mf \
  --screenshot preview.png \
  --agent
```

### 7. Declarative Parametric CAD Workflow (102 Design Commands)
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

### 8. Native Screenshots & Safe Handoff
```bash
orca-cli screenshot preview.png --target main --agent

# Dry-run first (always runs QA checks first)
orca-cli send out_sliced.3mf --via auto --agent

# Open in Bambu Studio for human Cloud/Bambu Handy send
orca-cli send out_sliced.3mf --via bambu-studio --no-dry-run --open --agent
```

## Bambu Lab H2C Gotchas Enforced Automatically
- **`different_settings_to_system` audit**: Catches custom overrides (`layer_height`, `brim_type`, `additional_cooling_fan_speed=0`) that Bambu Studio GUI would silently reset if omitted.
- **H2C `X < 25 mm` Left-only exclusion zone**: Flags any object mapped to the RIGHT nozzle (`filament_maps` = `2`) whose world `min_x < 25.0 mm`.
- **High-Flow (`HH01`) vs Standard (`HS01`) nozzles**: Warns when `HH01` nozzles are docked (avoid mineral-filled Matte PLA on `HH01`) or when project color count exceeds Standard 0.4mm nozzle count.
- **AMS remaining weight vs plate weight**: Flags insufficient remaining grams on matched AMS spools.
- **Anti-warp check**: Advises 0% Aux Fan and 60°C Textured PEI on large (>= 150 mm) PLA parts.
