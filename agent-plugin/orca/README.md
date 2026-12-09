# Spec Harness for Orca

Phase 1 control-plane plugin for **Orca** (`engines.orca >= 1.4.248`).

It complements Spec Harness's agent skill (`SKILL.md`) and native host session/stop hooks with a persistent Orca sidebar panel and status bar badge:

- **Live status bar & sidebar control plane**: reads the active workspace via `spec.py --root <ws> status --json` and parses `tasks.md` for full task/DAG visibility.
- **State-aware guidance**: handles `uninitialized`, `remote-unsupported`, `no-package`, `elsewhere` (focuses the active worktree), `plan`, `run`, `deliver`, `check-failed`, `stalled`, `parked-only`, `push`, and `delivered`.
- **Parked decision resolution**: renders `decisions[].options` dynamically with a required single-line reason and calls `spec.py decide --resolve`.
- **Non-blocking terminal execution**: dispatches `verify`, `check --check-only`, `check`, `push`, and `doctor --fix` into Orca terminals (`terminal.create`) so long checks never hit `plugin.request` timeouts.
- **Doctor inspection**: displays host hook health, legacy Spec Git hooks, and repository hygiene from `spec.py doctor`.

## Install & Update

`install.sh` and `spec-harness update` include built-in Orca support (`orca` is auto-detected when `orca` is on `PATH` or `~/.orca` / Orca app data exists):

```bash
# Install (or include in auto-detected hosts)
INSTALL_HOSTS=orca bash install.sh

# Auto-approve Orca plugin capabilities when prompted by `orca plugin install`
INSTALL_HOSTS=orca bash install.sh --approve-orca

# Upgrade installed Spec Harness hosts + Orca plugin together
spec-harness update
```

The installer places the plugin at `~/.local/share/spec-harness/orca-plugin` (override with `ORCA_PLUGIN_DIR` + `FORCE=1`) and runs `orca plugin install` / `orca plugin update local.spec-harness` when the Orca CLI is available.

## Settings

| Setting | Default | Purpose |
| --- | --- | --- |
| `pythonBin` | `""` | Override `python3` executable path if Orca desktop `PATH` differs from your shell. |
| `specRuntimeDir` | `""` | Override Spec Harness skill directory or `scripts/spec.py` path. |

## Development & Verification

```bash
orca plugin types agent-plugin/orca
orca plugin validate agent-plugin/orca
orca plugin check agent-plugin/orca
orca plugin test agent-plugin/orca
```

To load in a local Orca desktop session:

```bash
orca plugin dev load agent-plugin/orca
```
