# orca-cli

Agent-first CLI for **OrcaSlicer Nightly's 242-command native MCP server**, fast **pure-offline `.3mf` analysis**, **declarative parametric CAD**, and **strictly read-only Bambu Lab H2C QA** (`bambu-pp-cli`).

- **Zero runtime dependencies** (Python 3.11+ stdlib only, instant `<80ms` startup)
- **Structured `--agent` / `--json` output envelope** (`{ok, command, data, warnings, errors}`) on every command
- **Bundled 242-command OrcaSlicer catalog** for offline `tools`, `describe`, and CAD plan validation
- **Safe by default**: strictly read-only live H2C queries (never prints credentials, never auto-starts a physical print)

## Install

```bash
# Install globally with uv (recommended)
uv tool install git+https://github.com/mgalpert/orca-cli

# Or editable from a local clone
git clone https://github.com/mgalpert/orca-cli.git
uv tool install --editable ./orca-cli
```

> **AI Agents (Claude Code, Codex, Cursor, Antigravity):** Point your agent at [`SKILL.md`](SKILL.md) (or copy it into your skills folder) for zero-token discovery and golden workflows.

## Companion Plugins & Ecosystem

- **[`mgalpert/orca-h2c-preload`](https://github.com/mgalpert/orca-h2c-preload)** — Native OrcaSlicer `2.6.0-dev`+ Python plugin for Bambu Lab H2C Vortek hotend startup preloading (installable in one command with `orca-cli call plugin_install_local`).
- **[`OrcaSlicer/OrcaSlicer`](https://github.com/OrcaSlicer/OrcaSlicer)** — Requires OrcaSlicer `2.6.0-dev` Nightly for live MCP/CAD commands (`inspect`, `tools`, `describe`, and offline `qa` work without OrcaSlicer installed).

## Quick Start

```bash
# Check local environment & tools
orca-cli doctor --agent

# Inspect any .3mf completely offline (H2C nozzle map, X<25mm exclusion check, GUI-reset audit)
orca-cli inspect model.3mf --agent

# Run full pre-print QA gate with live read-only H2C cross-check
orca-cli qa model.3mf --live-h2c --agent

# Check live H2C printer & AMS inventory (read-only)
orca-cli h2c status --agent
orca-cli h2c ams --agent

# Browse all 242 native OrcaSlicer MCP commands offline (or --refresh live)
orca-cli tools --group Design --agent
orca-cli describe plate_slice --agent

# Start an isolated OrcaSlicer Nightly MCP session (no macOS keychain prompts)
orca-cli session start --cad --printer "Bambu Lab H2C@0.4" --agent

# Slice end-to-end via live MCP
orca-cli slice part.stl --orient --arrange --set layer_height=0.28 --export-3mf out.3mf --screenshot preview.png --agent

# Validate or run a declarative parametric CAD plan
orca-cli cad plan.json --dry-run --agent
orca-cli cad plan.json --print-check --export-step out.step --commit-to-plate --agent

# Safe handoff router (defaults to --dry-run, runs QA first, never starts a physical print)
orca-cli send out.3mf --via bambu-studio --agent
```

## Development & Tests

```bash
uv run --extra dev pytest
```
