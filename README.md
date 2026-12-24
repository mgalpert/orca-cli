# orca-cli

Zero-dependency, agent-first CLI for **OrcaSlicer `2.6.0-dev` Nightly's 242-command native MCP server**, fast **pure-offline `.3mf` analysis**, **declarative parametric CAD**, and **automated pre-print QA**.

- **Zero runtime dependencies** (Python 3.11+ stdlib only, instant `<80ms` startup)
- **Structured `--agent` / `--json` output envelope** (`{ok, command, data, warnings, errors}`) on every command
- **Bundled 242-command OrcaSlicer catalog** for offline `tools`, `describe`, and CAD plan validation
- **Safe by default**: `send` defaults to `--dry-run`, runs QA checks first, and never auto-starts a physical print

## Install

```bash
# Install globally with uv (recommended)
uv tool install git+https://github.com/mgalpert/orca-cli

# Or editable from a local clone
git clone https://github.com/mgalpert/orca-cli.git
uv tool install --editable ./orca-cli
```

> **AI Agents (Claude Code, Codex, Cursor, Antigravity):** Point your agent at [`SKILL.md`](SKILL.md) (or copy it into your skills folder) for zero-token discovery and golden workflows.

## Requirements

- **[`OrcaSlicer/OrcaSlicer`](https://github.com/OrcaSlicer/OrcaSlicer)** — Requires OrcaSlicer `2.6.0-dev` Nightly for live MCP/CAD commands (`inspect`, `tools`, `describe`, and offline `qa` work without OrcaSlicer installed).

## Quick Start

```bash
# Check local OrcaSlicer Nightly binary, MCP session, and profiles
orca-cli doctor --agent

# Inspect any .3mf completely offline (plates, ETA, weight, filament/nozzle map, GUI-reset audit)
orca-cli inspect model.3mf --agent

# Browse all 242 native OrcaSlicer MCP commands offline (or --refresh live)
orca-cli tools --group Design --agent
orca-cli describe plate_slice --agent

# Start an isolated OrcaSlicer Nightly MCP session (no macOS keychain prompts)
orca-cli session start --cad --agent

# Slice end-to-end via live MCP
orca-cli slice part.stl --orient --arrange --set layer_height=0.28 --export-3mf out.3mf --screenshot preview.png --agent

# Run pre-print QA gate + capture native Prepare/Preview screenshots
orca-cli qa out.3mf --screenshot-dir shots/ --agent

# Validate or run a declarative parametric CAD plan over OrcaSlicer's 102 Design commands
orca-cli cad plan.json --dry-run --agent
orca-cli cad plan.json --print-check --export-step out.step --commit-to-plate --agent

# Direct passthrough to any of the 242 native OrcaSlicer commands
orca-cli call plate_slice_stats '{}' --agent

# Safe handoff router (defaults to --dry-run, runs QA first, never starts a physical print)
orca-cli send out.3mf --agent
```

## Optional Multi-Extruder / Bambu Lab QA

`orca-cli inspect` and `orca-cli qa` automatically run extra checks on multi-extruder Bambu Lab `.3mf` files (Left/Right `filament_maps`, H2C `X < 25 mm` Left-only exclusion bounds, and `different_settings_to_system` GUI-reset audits). If you also have `bambu-pp-cli` configured locally, `orca-cli qa --live-h2c` and `orca-cli h2c status|ams` can optionally cross-check live read-only nozzle and AMS spool levels.

## Development & Tests

```bash
uv run --extra dev pytest
```

## License

MIT — see [`LICENSE`](LICENSE).
