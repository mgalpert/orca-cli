# orca-cli

Zero-dependency, agent-first CLI for **OrcaSlicer `2.6.0-dev` Nightly's 242-command native MCP server**, fast **pure-offline `.3mf` analysis**, **declarative parametric CAD**, and **automated pre-print QA**.

- **Zero runtime dependencies** (Python 3.11+ stdlib only, instant `<80ms` startup)
- **Guided onboarding (`orca-cli init`)** — asks a few quick questions (workflow, OrcaSlicer path, session mode, default printer/filament, human vs agent output) and tailors defaults + `tools --recommended`
- **Structured `--agent` / `--json` output envelope** (`{ok, command, data, warnings, errors}`) on every command
- **Bundled 242-command OrcaSlicer catalog** for offline `tools`, `describe`, and CAD plan validation
- **Cross-platform** (macOS, Linux, Windows) and **safe by default** (`send` defaults to `--dry-run`, runs QA checks first, and never auto-starts a physical print)

## Install

```bash
# Install globally with uv (recommended)
uv tool install git+https://github.com/mgalpert/orca-cli

# Or editable from a local clone
git clone https://github.com/mgalpert/orca-cli.git
uv tool install --editable ./orca-cli
```

> **AI Agents (Claude Code, Codex, Cursor, Antigravity):** Point your agent at [`SKILL.md`](SKILL.md) (or copy it into your skills folder) for zero-token discovery, agent-led onboarding (`orca-cli init --questions --agent`), and golden workflows.

## Requirements

- **[`OrcaSlicer/OrcaSlicer`](https://github.com/OrcaSlicer/OrcaSlicer)** — Requires OrcaSlicer `2.6.0-dev` Nightly for live MCP/CAD commands (`init`, `doctor`, `inspect`, `tools`, `describe`, and offline `qa` work without OrcaSlicer installed).

## Quick Start

```bash
# 1. Guided setup (sets workflow focus, OrcaSlicer path, session mode, printer/filament defaults)
orca-cli init

# Or run non-interactively (great for scripts & AI agents)
orca-cli init --non-interactive --workflow slicing --printer "Voron 2.4 350@0.4" --agent

# 2. Check config, OrcaSlicer binary, vendor profiles, MCP session, and catalog
orca-cli doctor --agent

# 3. Inspect any .3mf completely offline (plates, ETA, weight, filament map, GUI-reset audit)
orca-cli inspect model.3mf --agent

# 4. Browse native OrcaSlicer MCP commands offline (all 242, or narrowed to your workflow)
orca-cli tools --recommended --agent
orca-cli tools --group Design --agent
orca-cli describe plate_slice --agent

# 5. Start an OrcaSlicer Nightly MCP session (uses defaults from `orca-cli init`)
orca-cli session start --agent

# 6. Slice end-to-end via live MCP
orca-cli slice part.stl --orient --arrange --set layer_height=0.28 --export-3mf out.3mf --screenshot preview.png --agent

# 7. Run pre-print QA gate + capture native Prepare/Preview screenshots
orca-cli qa out.3mf --screenshot-dir shots/ --agent

# 8. Validate or run a declarative parametric CAD plan over OrcaSlicer's 102 Design commands
orca-cli cad plan.json --dry-run --agent
orca-cli cad plan.json --print-check --export-step out.step --commit-to-plate --agent

# 9. Direct passthrough to any of the 242 native OrcaSlicer commands
orca-cli call plate_slice_stats '{}' --agent

# 10. Safe handoff (defaults to --dry-run, runs QA first, never starts a physical print)
orca-cli send out.3mf --agent
```

## Development & Tests

```bash
uv run --extra dev pytest
```

## License

MIT — see [`LICENSE`](LICENSE).
