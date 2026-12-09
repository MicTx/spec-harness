#!/usr/bin/env bash
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
set -euo pipefail

SPEC_UPDATE_PREFLIGHT=1
REPO_URL="${REPO_URL:-}"
REPO_REF="${REPO_REF:-}"
INSTALL_HOSTS="${INSTALL_HOSTS:-}"
# Install profile is a compatibility alias pair. Both values ship the same
# six-stage command payload; validation still rejects unknown values.
INSTALL_PROFILE="${INSTALL_PROFILE:-}"
# Empty INSTALL_HOSTS means auto-detect (only hosts with a real presence on
# this machine); an explicit value, including `all`, always bypasses probing.
CLAUDE_SKILLS_DIR="${CLAUDE_SKILLS_DIR:-${INSTALL_DIR:-$HOME/.claude/skills}}"
CLAUDE_COMMANDS_DIR="${CLAUDE_COMMANDS_DIR:-$HOME/.claude/commands}"
CLAUDE_AGENTS_DIR="${CLAUDE_AGENTS_DIR:-$HOME/.claude/agents}"
CODEX_SKILLS_DIR="${CODEX_SKILLS_DIR:-$HOME/.codex/skills}"
ZCODE_SKILLS_DIR="${ZCODE_SKILLS_DIR:-$HOME/.zcode/skills}"
# DeepSeek Harness (dsh): user-level skills root is <dshHome>/skills, with dshHome
# = $DSH_HOME (blank ignored) else ~/.dsh.
DSH_SKILLS_DIR="${DSH_SKILLS_DIR:-${DSH_HOME:-$HOME/.dsh}/skills}"
DEVIN_SKILLS_DIR="${DEVIN_SKILLS_DIR:-$HOME/.config/devin/skills}"
CURSOR_SKILLS_DIR="${CURSOR_SKILLS_DIR:-$HOME/.cursor/skills}"
# Each host skills directory below follows that agent's own standard location,
# so the installed skill is picked up directly by the host CLI.
CLAUDE_DESKTOP_SKILLS_DIR="${CLAUDE_DESKTOP_SKILLS_DIR:-$HOME/.claude-desktop/skills}"
# Generic agent hosts read one shared skills tree at ~/.agents/skills.
AGENTS_SKILLS_DIR="${AGENTS_SKILLS_DIR:-$HOME/.agents/skills}"
GEMINI_SKILLS_DIR="${GEMINI_SKILLS_DIR:-$HOME/.gemini/skills}"
GROK_SKILLS_DIR="${GROK_SKILLS_DIR:-$HOME/.grok/skills}"
OPENCODE_SKILLS_DIR="${OPENCODE_SKILLS_DIR:-${XDG_CONFIG_HOME:-$HOME/.config}/opencode/skills}"
OPENCLAW_SKILLS_DIR="${OPENCLAW_SKILLS_DIR:-$HOME/.openclaw/skills}"
PI_SKILLS_DIR="${PI_SKILLS_DIR:-${PI_DIR:-$HOME/.pi}/agent/skills}"
# Pi prompt templates (F4): files under <pi-root>/agent/prompts register as
# native / commands (filename minus .md); PI_DIR relocations apply the same
# way as PI_SKILLS_DIR.
PI_PROMPTS_DIR="${PI_PROMPTS_DIR:-${PI_DIR:-$HOME/.pi}/agent/prompts}"
SKILL_NAME="${SKILL_NAME:-spec}"
BACKUP_ROOT="${BACKUP_ROOT:-$HOME/.spec-skill-backups}"
KEEP_TEMP="${KEEP_TEMP:-0}"
FORCE="${FORCE:-0}"
# Upgrade preview: DRY_RUN=1 reports each host install/upgrade decision
# and writes nothing, so user additions are visible before an upgrade.
DRY_RUN="${DRY_RUN:-0}"
PREFLIGHT_ONLY="${PREFLIGHT_ONLY:-0}"
NO_HOOKS="${NO_HOOKS:-0}"
FORCE_HOOKS="${FORCE_HOOKS:-0}"
SPEC_NATIVE_PLUGIN="${SPEC_NATIVE_PLUGIN:-0}"
PYTHON_BIN="${PYTHON_BIN:-}"
ORCA_PLUGIN_DIR="${ORCA_PLUGIN_DIR:-$HOME/.local/share/spec-harness/orca-plugin}"
ORCA_BIN="${ORCA_BIN:-}"
ORCA_APPROVE="${ORCA_APPROVE:-0}"
NO_ORCA_REGISTER="${NO_ORCA_REGISTER:-0}"

# Hermes home resolution follows the Hermes agent's own lookup order:
# HERMES_HOME wins, then Windows %LOCALAPPDATA%\hermes, then ~/.hermes.
default_hermes_home() {
  if [ -n "${HERMES_HOME:-}" ]; then
    printf '%s\n' "$HERMES_HOME"
  elif [ -n "${LOCALAPPDATA:-}" ]; then
    printf '%s/hermes\n' "$LOCALAPPDATA"
  else
    printf '%s\n' "$HOME/.hermes"
  fi
}
HERMES_SKILLS_DIR="${HERMES_SKILLS_DIR:-$(default_hermes_home)/skills}"

CLAUDE_ALIASES=()
STALE_CLAUDE_ALIASES=(route tasks)
PREPARED_SOURCE_DIR=""
INSTALL_TEMP_DIR=""
SOURCE_CLONE_DIR=""
LAST_BACKUP_PATH=""

log() {
  printf '%s\n' "$*"
}

fail() {
  printf 'error: %s\n' "$*" >&2
  exit 1
}

target_exists() {
  [ -e "$1" ] || [ -L "$1" ]
}

reject_symlink() {
  [ ! -L "$1" ] || fail "refusing to use symlink path: $1"
}

resolve_claude_skill_link() {
  local link="$1" target resolved
  [ -L "$link" ] || return 1
  target="$(readlink "$link")"
  case "$target" in
    /*) resolved="$target" ;;
    *) resolved="$(cd "$(dirname "$link")" && cd "$(dirname "$target")" 2>/dev/null && printf '%s/%s\n' "$(pwd)" "$(basename "$target")")" ;;
  esac
  [ -e "$resolved" ] || fail "refusing dangling Claude skill symlink: $link -> $target"
  [ ! -L "$resolved" ] || fail "refusing chained Claude skill symlink: $link -> $target"
  [ -d "$resolved" ] || fail "Claude skill symlink must point to a directory: $link -> $target"
  is_installer_owned "$resolved" || fail "refusing to follow non-installer-owned Claude skill symlink: $link -> $target"
  CLAUDE_SKILLS_DIR="$(dirname "$resolved")"
}

validate_claude_skills_root() {
  local requested_root="$1"
  if [ "$CLAUDE_SKILLS_DIR" = "$requested_root" ] &&
    [ "$requested_root" != "$HOME/.claude/skills" ]; then
    require_allowed_root "Claude Code" "$CLAUDE_SKILLS_DIR" "$HOME/.claude/skills"
  fi
}

ensure_private_dir() {
  local dir="$1"
  reject_symlink "$dir"
  # Create without -m: on Windows NTFS `mkdir -m` errors out, and the chmod
  # below already enforces 0700 on every platform.
  mkdir -p "$dir"
  reject_symlink "$dir"
  chmod 700 "$dir"
}

write_file_from_stdin() {
  local target="$1"
  local parent tmp
  parent="$(dirname "$target")"
  ensure_private_dir "$parent"
  reject_symlink "$target"
  tmp="$(mktemp "$parent/.spec-skill-write.XXXXXX")"
  cat > "$tmp"
  mv -f "$tmp" "$target"
}

need_cmd() {
  command -v "$1" >/dev/null 2>&1 || fail "missing required command: $1"
}

# Pick a working Python interpreter. `python3` is preferred, but on Windows the
# default `python3` is often a broken Microsoft Store stub that exits non-zero
# without running anything, so fall back to `python`. Returns the command name
# on stdout, or non-zero if neither can import sys.
resolve_python() {
  if command -v python3 >/dev/null 2>&1 && python3 -c 'import sys' >/dev/null 2>&1; then
    printf '%s\n' python3
  elif command -v python >/dev/null 2>&1 && python -c 'import sys' >/dev/null 2>&1; then
    printf '%s\n' python
  else
    return 1
  fi
}

# Single-entry /spec kernel: former stage slash-command aliases are retired.
# CORE_STAGES remains an empty compatibility alias for profile validation.
USER_STAGES=()
CORE_STAGES=()
RETIRED_STAGES=(plan run repair check push doctor learn goal autoplan autorun update status organize assemble combat marshal new done)

cleanup_temp() {
  if [ "$KEEP_TEMP" = "1" ]; then
    return 0
  fi
  if [ -n "$INSTALL_TEMP_DIR" ]; then
    rm -rf -- "$INSTALL_TEMP_DIR"
  fi
  if [ -n "$SOURCE_CLONE_DIR" ]; then
    rm -rf -- "$SOURCE_CLONE_DIR"
  fi
}

abs_path() {
  local path="$1"
  # Physical: `cd dir && pwd` yields the logical path, so a host link that
  # already points at the install entity would never compare equal to it.
  if [ -d "$path" ]; then
    (cd "$path" && pwd -P)
  else
    (cd "$(dirname "$path")" && printf '%s/%s\n' "$(pwd -P)" "$(basename "$path")")
  fi
}

# Skill-directory-only hosts: the runtime skill lands in the host's skills
# directory and no host-specific command files are written. Pi left this
# list in F4: it now also receives native prompt-template commands
# (install_pi) alongside the skill copy.
SKILL_ONLY_HOSTS=(claude-desktop agents codex devin cursor gemini grok opencode openclaw hermes zcode dsh)

skill_dir_for() {
  case "$1" in
    claude-desktop) printf '%s\n' "$CLAUDE_DESKTOP_SKILLS_DIR" ;;
    agents) printf '%s\n' "$AGENTS_SKILLS_DIR" ;;
    codex) printf '%s\n' "$CODEX_SKILLS_DIR" ;;
    devin) printf '%s\n' "$DEVIN_SKILLS_DIR" ;;
    cursor) printf '%s\n' "$CURSOR_SKILLS_DIR" ;;
    gemini) printf '%s\n' "$GEMINI_SKILLS_DIR" ;;
    grok) printf '%s\n' "$GROK_SKILLS_DIR" ;;
    opencode) printf '%s\n' "$OPENCODE_SKILLS_DIR" ;;
    openclaw) printf '%s\n' "$OPENCLAW_SKILLS_DIR" ;;
    hermes) printf '%s\n' "$HERMES_SKILLS_DIR" ;;
    pi) printf '%s\n' "$PI_SKILLS_DIR" ;;
    zcode) printf '%s\n' "$ZCODE_SKILLS_DIR" ;;
    dsh) printf '%s\n' "$DSH_SKILLS_DIR" ;;
    *) return 1 ;;
  esac
}

host_label_for() {
  case "$1" in
    claude) printf '%s\n' "Claude Code" ;;
    claude-desktop) printf '%s\n' "Claude Desktop" ;;
    agents) printf '%s\n' "Shared Agents" ;;
    codex) printf '%s\n' "Codex" ;;
    devin) printf '%s\n' "Devin" ;;
    cursor) printf '%s\n' "Cursor" ;;
    gemini) printf '%s\n' "Gemini CLI" ;;
    grok) printf '%s\n' "Grok Build" ;;
    opencode) printf '%s\n' "OpenCode" ;;
    openclaw) printf '%s\n' "OpenClaw" ;;
    hermes) printf '%s\n' "Hermes" ;;
    pi) printf '%s\n' "Pi" ;;
    zcode) printf '%s\n' "ZCode" ;;
    dsh) printf '%s\n' "DeepSeek Harness" ;;
    orca) printf '%s\n' "Orca" ;;
    *) printf '%s\n' "$1" ;;
  esac
}

default_skill_dir_for() {
  case "$1" in
    claude-desktop) printf '%s\n' "$HOME/.claude-desktop/skills" ;;
    agents) printf '%s\n' "$HOME/.agents/skills" ;;
    codex) printf '%s\n' "$HOME/.codex/skills" ;;
    devin) printf '%s\n' "$HOME/.config/devin/skills" ;;
    cursor) printf '%s\n' "$HOME/.cursor/skills" ;;
    gemini) printf '%s\n' "$HOME/.gemini/skills" ;;
    grok) printf '%s\n' "$HOME/.grok/skills" ;;
    opencode) printf '%s\n' "${XDG_CONFIG_HOME:-$HOME/.config}/opencode/skills" ;;
    openclaw) printf '%s\n' "$HOME/.openclaw/skills" ;;
    hermes) printf '%s\n' "$(default_hermes_home)/skills" ;;
    pi) printf '%s\n' "$HOME/.pi/agent/skills" ;;
    zcode) printf '%s\n' "$HOME/.zcode/skills" ;;
    dsh) printf '%s\n' "${DSH_HOME:-$HOME/.dsh}/skills" ;;
    *) return 1 ;;
  esac
}

# Per-host invocation hint for the post-install summary.
host_trigger_hint() {
  case "$1" in
    codex|zcode|pi) printf '%s\n' 'trigger $spec' ;;
    devin|cursor) printf '%s\n' 'load /spec with the task goal' ;;
    dsh) printf '%s\n' 'load the spec skill via the skill tool with the task goal' ;;
    *) printf '%s\n' 'trigger the spec skill' ;;
  esac
}

# Default-path host probes (AUD-16): a host installs only with a real
# presence on this machine. CLI on PATH is the strongest signal;
# claude-desktop has no CLI of its own (directory-only host) and zcode's
# CLI is optional — the directory probe catches those.
host_cli_for() {
  case "$1" in
    claude|codex|gemini|grok|opencode|openclaw|hermes|pi|zcode|dsh) printf '%s\n' "$1" ;;
    devin) printf '%s\n' "devin" ;;
    cursor) printf '%s\n' "cursor-agent" ;;
    orca) printf '%s\n' "orca" ;;
    *) return 1 ;;
  esac
}

# Directory probes use the host's DEFAULT root, never an env override: an
# explicit directory override is an installer routing choice, not evidence
# that the host is in use. The marker probe below stays env-resolved so an
# upgrade keeps exactly the hosts this installer installed before.
host_dir_probe_root() {
  case "$1" in
    claude) printf '%s\n' "$HOME/.claude" ;;
    claude-desktop) printf '%s\n' "$HOME/.claude-desktop" ;;
    agents) printf '%s\n' "$HOME/.agents" ;;
    codex) printf '%s\n' "$HOME/.codex" ;;
    devin) printf '%s\n' "$HOME/.config/devin" ;;
    cursor) printf '%s\n' "$HOME/.cursor" ;;
    gemini) printf '%s\n' "$HOME/.gemini" ;;
    grok) printf '%s\n' "$HOME/.grok" ;;
    opencode) printf '%s\n' "${XDG_CONFIG_HOME:-$HOME/.config}/opencode" ;;
    openclaw) printf '%s\n' "$HOME/.openclaw" ;;
    hermes) printf '%s\n' "$(default_hermes_home)" ;;
    pi) printf '%s\n' "$HOME/.pi/agent" ;;
    zcode) printf '%s\n' "$HOME/.zcode" ;;
    dsh) printf '%s\n' "$HOME/.dsh" ;;
    orca) printf '%s\n' "$HOME/.orca" ;;
    *) return 1 ;;
  esac
}

host_marker_owned() {
  local target
  # claude is not in skill_dir_for (that table is the skill-only hosts); its
  # skill target comes from CLAUDE_SKILLS_DIR directly.
  case "$1" in
    claude) target="$CLAUDE_SKILLS_DIR/$SKILL_NAME" ;;
    orca) target="$ORCA_PLUGIN_DIR" ;;
    *) target="$(skill_dir_for "$1")/$SKILL_NAME" ;;
  esac
  # is_installer_owned succeeds for a non-existent target (nothing to
  # replace); an upgrade marker only counts when the target is really there.
  target_exists "$target" || return 1
  is_installer_owned "$target"
}

host_detected() {
  local cli root
  if cli="$(host_cli_for "$1")" && command -v "$cli" >/dev/null 2>&1; then
    return 0
  fi
  if root="$(host_dir_probe_root "$1")" && [ -d "$root" ]; then
    return 0
  fi
  if [ "$1" = "orca" ] && [ -d "$HOME/Library/Application Support/Orca" ]; then
    return 0
  fi
  # Upgrade path: a skill target this installer owns keeps its host in the
  # set even when the CLI later left PATH and the root moved.
  host_marker_owned "$1"
}

resolve_default_hosts() {
  local host hits="" skipped="" sep=""
  # Pi left SKILL_ONLY_HOSTS in F4 (it now receives native prompt-template
  # commands via install_pi), but it stays in the auto-detect candidate set:
  # the documented contract installs any host with a CLI on PATH, an
  # existing default root, or an installer-owned marker.
  for host in claude pi "${SKILL_ONLY_HOSTS[@]}" orca; do
    if host_detected "$host"; then
      hits="${hits}${sep}${host}"
      sep=","
    else
      [ -z "$skipped" ] || skipped="$skipped, "
      skipped="$skipped$(host_label_for "$host")"
    fi
  done
  [ -n "$hits" ] || return 1
  INSTALL_HOSTS="$hits"
  log "No INSTALL_HOSTS given; detected hosts: $hits"
  log "Skipping hosts not detected on this machine: $skipped"
  log "Set INSTALL_HOSTS=all to install every host, or INSTALL_HOSTS=<tokens> to pick hosts."
}

host_enabled() {
  local host="$1" tokens token
  case ",$INSTALL_HOSTS," in
    *,all,*) return 0 ;;
  esac
  [ -n "$INSTALL_HOSTS" ] || return 1
  case "$host" in
    # Claude Code writes the single /spec skill and sweeps legacy /spec:<stage> files.
    claude) tokens="claude desktop rpi" ;;
    codex) tokens="codex codex-desktop desktop rpi" ;;
    # grokbuild is an accepted alias token for Grok Build.
    grok) tokens="grok grokbuild" ;;
    devin) tokens="devin devin-desktop" ;;
    cursor) tokens="cursor cursor-cli" ;;
    claude-desktop|agents|gemini|opencode|openclaw|hermes|pi|zcode|dsh|orca) tokens="$host" ;;
    *) return 1 ;;
  esac
  local IFS=' '
  for token in $tokens; do
    case ",$INSTALL_HOSTS," in
      *,"$token",*) return 0 ;;
    esac
  done
  return 1
}

validate_hosts() {
  # Empty INSTALL_HOSTS is the auto-detect path, resolved in main(); only
  # explicit values are validated as token lists here.
  [ -n "$INSTALL_HOSTS" ] || return 0
  local IFS=','
  local host enabled=0
  for host in $INSTALL_HOSTS; do
    case "$host" in
      all|agents|claude|claude-desktop|codex|codex-desktop|cursor|cursor-cli|desktop|devin|devin-desktop|gemini|grok|grokbuild|opencode|openclaw|hermes|pi|rpi|zcode|dsh|orca) enabled=1 ;;
      "") ;;
      *) fail "unknown INSTALL_HOSTS entry: $host" ;;
    esac
  done
  [ "$enabled" = "1" ] || fail "INSTALL_HOSTS must include a supported host: all, agents, claude, claude-desktop, codex, codex-desktop, cursor, cursor-cli, desktop, devin, devin-desktop, gemini, grok, grokbuild, opencode, openclaw, hermes, pi, rpi, zcode, dsh, or orca"
}

validate_stage_profiles() {
  local stage
  [ "${#CORE_STAGES[@]}" -gt 0 ] || return 0
  for stage in "${CORE_STAGES[@]}"; do
    case " ${USER_STAGES[*]+"${USER_STAGES[*]}"} " in
      *" $stage "*) ;;
      *) fail "CORE_STAGES entry missing from USER_STAGES: $stage" ;;
    esac
  done
}

validate_profile() {
  case "$INSTALL_PROFILE" in
    "") INSTALL_PROFILE="core" ;;
    core|full) ;;
    *) fail "unknown INSTALL_PROFILE: $INSTALL_PROFILE (expected core or full)" ;;
  esac
}

validate_inputs() {
  [ "$SKILL_NAME" = "spec" ] || fail "SKILL_NAME must be spec; custom skill names would break /spec routing"
  validate_profile
  validate_stage_profiles
  validate_hosts
  validate_backup_root
}

validate_repo_url() {
  [ -n "$REPO_URL" ] || fail "REPO_URL is required when install.sh is not run from a local spec checkout or exported package"
  case "$REPO_REF" in
    [0-9a-fA-F][0-9a-fA-F][0-9a-fA-F][0-9a-fA-F][0-9a-fA-F][0-9a-fA-F][0-9a-fA-F][0-9a-fA-F][0-9a-fA-F][0-9a-fA-F][0-9a-fA-F][0-9a-fA-F][0-9a-fA-F][0-9a-fA-F][0-9a-fA-F][0-9a-fA-F][0-9a-fA-F][0-9a-fA-F][0-9a-fA-F][0-9a-fA-F][0-9a-fA-F][0-9a-fA-F][0-9a-fA-F][0-9a-fA-F][0-9a-fA-F][0-9a-fA-F][0-9a-fA-F][0-9a-fA-F][0-9a-fA-F][0-9a-fA-F][0-9a-fA-F][0-9a-fA-F][0-9a-fA-F][0-9a-fA-F][0-9a-fA-F][0-9a-fA-F][0-9a-fA-F][0-9a-fA-F][0-9a-fA-F][0-9a-fA-F]) ;;
    *) fail "REPO_REF must be a full 40-character commit SHA for remote installs" ;;
  esac
  case "$REPO_URL" in
    https://*) ;;
    -*) fail "REPO_URL must not start with '-'" ;;
    *) fail "REPO_URL must use https:// for remote installs" ;;
  esac
}

validate_backup_root() {
  if [ -L "$BACKUP_ROOT" ]; then
    fail "BACKUP_ROOT must not be a symlink: $BACKUP_ROOT"
  fi
}

require_allowed_root() {
  local host="$1"
  local root="$2"
  local default_root="$3"
  if [ "$root" = "$default_root" ] || [ "$FORCE" = "1" ]; then
    return 0
  fi
  fail "$host install root is outside the default path; set FORCE=1 to use: $root"
}

prepare_source() {
  local script_dir source_dir
  if [ -n "${SOURCE_DIR:-}" ]; then
    PREPARED_SOURCE_DIR="$(abs_path "$SOURCE_DIR")"
    return 0
  fi
  script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
  source_dir="$script_dir"

  if [ -f "$source_dir/SKILL.md" ] && [ -d "$source_dir/scripts" ]; then
    PREPARED_SOURCE_DIR="$source_dir"
    return 0
  fi

  if [ -f "$source_dir/../SKILL.md" ] && [ -d "$source_dir/../scripts" ]; then
    PREPARED_SOURCE_DIR="$(abs_path "$source_dir/..")"
    return 0
  fi

  validate_repo_url
  need_cmd git
  SOURCE_CLONE_DIR="$(mktemp -d "${TMPDIR:-/tmp}/spec-skill-source.XXXXXX")"
  git clone --depth 1 -- "$REPO_URL" "$SOURCE_CLONE_DIR" >/dev/null
  git -C "$SOURCE_CLONE_DIR" fetch --depth 1 origin "$REPO_REF" >/dev/null
  git -C "$SOURCE_CLONE_DIR" checkout --detach FETCH_HEAD >/dev/null
  rm -rf -- "$SOURCE_CLONE_DIR/.git"
  PREPARED_SOURCE_DIR="$SOURCE_CLONE_DIR"
}

export_runtime() {
  local source_dir="$1"
  local output_dir="$2"
  if [ -n "${PYTHON_BIN:-}" ] && [ -f "$source_dir/scripts/export_skill_package.py" ]; then
    "$PYTHON_BIN" "$source_dir/scripts/export_skill_package.py" --root "$source_dir" --output "$output_dir" --force --profile "$INSTALL_PROFILE" >/dev/null
    return 0
  fi

  # Release packages omit the exporter; copy their runtime payload directly.
  mkdir -p "$output_dir"
  "$PYTHON_BIN" - "$source_dir" "$output_dir" <<'PY_RELEASE_PAYLOAD'
import shutil
import sys
from pathlib import Path

source, output = map(Path, sys.argv[1:])
for name in ("SKILL.md", "install.sh", "pyproject.toml", "LICENSE", "VERSION", "BUILD_INFO"):
    path = source / name
    if path.is_file():
        shutil.copy2(path, output / name)
for name in ("agents", "hooks", "references", "scripts", "updater"):
    path = source / name
    if path.is_dir():
        shutil.copytree(path, output / name, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store"))
orca_src = source / "agent-plugin" / "orca"
if orca_src.is_dir():
    shutil.copytree(
        orca_src,
        output / "agent-plugin" / "orca",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store", ".orca", "node_modules"),
    )
for name in (
    "build_release.py",
    "export_skill_package.py",
    "export_public_repo.py",
    "lint_workflows.py",
    "package_agent_plugin.py",
    "payload_contract.py",
    "skill_watermark.py",
    "public_secret_scan.py",
    "verify_install_parity.py",
):
    (output / "scripts" / name).unlink(missing_ok=True)
PY_RELEASE_PAYLOAD
}

backup_namespace() {
  local target="$1"
  local parent
  parent="$(dirname "$target")"

  case "$parent" in
    "$HOME/.claude/skills") printf '%s\n' ".claude-skills" ;;
    "$HOME/.claude/commands") printf '%s\n' ".claude-commands" ;;
    "$HOME/.claude/agents") printf '%s\n' ".claude-agents" ;;
    "$HOME/.codex/skills") printf '%s\n' ".codex-skills" ;;
    "$HOME/.zcode/skills") printf '%s\n' ".zcode-skills" ;;
    "$HOME/.dsh/skills") printf '%s\n' ".dsh-skills" ;;
    "$HOME/.config/devin/skills") printf '%s\n' ".config-devin-skills" ;;
    "$HOME/.cursor/skills") printf '%s\n' ".cursor-skills" ;;
    "$HOME/.claude-desktop/skills") printf '%s\n' ".claude-desktop-skills" ;;
    "$HOME/.agents/skills") printf '%s\n' ".agents-skills" ;;
    "$HOME/.gemini/skills") printf '%s\n' ".gemini-skills" ;;
    "$HOME/.grok/skills") printf '%s\n' ".grok-skills" ;;
    "$HOME/.config/opencode/skills") printf '%s\n' ".config-opencode-skills" ;;
    "$HOME/.openclaw/skills") printf '%s\n' ".openclaw-skills" ;;
    "$HOME/.hermes/skills") printf '%s\n' ".hermes-skills" ;;
    "$HOME/.pi/agent/skills") printf '%s\n' ".pi-agent-skills" ;;
    "$HOME/.local/bin") printf '%s\n' ".local-bin" ;;
    "$HOME/.local/share/spec-harness") printf '%s\n' ".local-share-spec-harness" ;;
    "$HOME/.claude") printf '%s\n' ".claude-config" ;;
    *)
      abs_path "$parent" | sed 's#[^A-Za-z0-9._-]#_#g'
      ;;
  esac
}

is_installer_owned() {
  local target="$1"
  local marker="$target/.spec-skill-install"
  if [ -f "$target" ] && [ ! -L "$target" ]; then
    # A leftover sidecar is itself the ownership stamp. Do not look for
    # `$target.spec-skill-install.spec-skill-install`, or an orphan marker
    # after the payload was deleted is treated as a user-owned file and
    # blocks reinstall.
    case "$target" in
      *.spec-skill-install)
        grep -qx 'installed_by=spec/install.sh' "$target"
        return
        ;;
    esac
    marker="$target.spec-skill-install"
  fi
  target_exists "$target" || return 0
  [ -f "$marker" ] || return 1
  [ ! -L "$marker" ] || return 1
  grep -qx 'installed_by=spec/install.sh' "$marker"
}

# A foreign skill is a same-name skill from a different source: it has its own
# SKILL.md but no marker written by this installer. Two skills named "spec"
# cannot coexist in one host, so this is a real collision, not a routine update.
is_foreign_skill() {
  local target="$1"
  target_exists "$target" || return 1
  [ -f "$target/SKILL.md" ] || return 1
  ! is_installer_owned "$target"
}

MAGPIE_LIBRARY_SKILLS_DIR="${MAGPIE_LIBRARY_SKILLS_DIR:-$HOME/.config/magpie/library/skills}"

# Magpie-managed skill library (if present): one physical copy of every shared
# skill at ~/.config/magpie/library/skills/<name>, fanned out to each agent as
# single-hop symlinks. When the installed entity lives there, every host link
# resolves to the same directory and one upgrade serves every host.
magpie_entity_for() {
  local link="$1" target
  [ -L "$link" ] || return 1
  target="$(readlink "$link")"
  case "$target" in
    "$HOME/"*.config/magpie/library/skills/*|*/.config/magpie/library/skills/*) ;;
    *) return 1 ;;
  esac
  printf '%s\n' "${MAGPIE_LIBRARY_SKILLS_DIR%/}/$SKILL_NAME"
}

# The one directory this run treats as the installed skill entity. Resolution
# order: the Claude link (which may point into the Magpie library), then the
# Magpie library's own copy, then any enabled host's target. Once set, every
# host target is compared against (or created as a link to) this entity, so a
# Magpie-managed machine keeps exactly one copy per skill name.
resolve_install_entity() {
  local resolved host dir candidate
  if resolved="$(skill_link_resolve "$CLAUDE_SKILLS_DIR/$SKILL_NAME")" && is_installer_owned "$resolved"; then
    INSTALL_ENTITY="$resolved"
    return 0
  fi
  if [ -d "$MAGPIE_LIBRARY_SKILLS_DIR/$SKILL_NAME" ] && is_installer_owned "$MAGPIE_LIBRARY_SKILLS_DIR/$SKILL_NAME"; then
    INSTALL_ENTITY="$MAGPIE_LIBRARY_SKILLS_DIR/$SKILL_NAME"
    return 0
  fi
  for host in claude pi "${SKILL_ONLY_HOSTS[@]}"; do
    host_enabled "$host" || continue
    if [ "$host" = "claude" ]; then
      candidate="$CLAUDE_SKILLS_DIR/$SKILL_NAME"
    elif [ "$host" = "pi" ]; then
      candidate="$PI_SKILLS_DIR/$SKILL_NAME"
    else
      dir="$(skill_dir_for "$host" 2>/dev/null)" || continue
      candidate="$dir/$SKILL_NAME"
    fi
    if [ -d "$candidate" ] && [ ! -L "$candidate" ] && is_installer_owned "$candidate"; then
      INSTALL_ENTITY="$candidate"
      return 0
    fi
  done
  return 1
}

# True when the path at $1 is a working single-hop link that resolves to the
# shared install entity. Used by backup_existing to adopt such a link instead
# of backing it up; dangling, chained and foreign links stay strict.
adopted_link() {
  local link="$1" target
  [ -n "${INSTALL_ENTITY:-}" ] || return 1
  [ -L "$link" ] || return 1
  [ -e "$link" ] || return 1
  # Single hop only: the link's own target must *be* the entity directory. A
  # chain (link -> link -> entity) resolves to the entity physically but is
  # still refused by ensure_replaceable, as before.
  target="$(readlink "$link")"
  case "$target" in
    /*) ;;
    *) target="$(cd "$(dirname "$link")" && cd "$(dirname "$target")" 2>/dev/null && printf '%s/%s\n' "$(pwd -P)" "$(basename "$target")")" || return 1 ;;
  esac
  [ ! -L "$target" ] || return 1
  [ "$(abs_path "$target")" = "$INSTALL_ENTITY" ] || return 1
}

ensure_replaceable() {
  local target="$1"
  reject_symlink "$target"
  target_exists "$target" || return 0
  if is_installer_owned "$target" || { [ "$FORCE" = "1" ] && [ "${SPEC_UPDATE_OWNED_ONLY:-0}" != "1" ]; }; then
    return 0
  fi
  fail "refusing to replace user-owned target without valid marker: $target (set FORCE=1 to back it up and replace it)"
}

backup_existing() {
  local target="$1"
  LAST_BACKUP_PATH=""
  target_exists "$target" || return 0
  # A single-hop link to the shared install entity is adopted, not backed up:
  # moving it would break every other host resolving to the same entity. The
  # caller replaces it with a fresh link to the entity instead. Any other
  # link (dangling, chained, pointing elsewhere) keeps the fail-closed
  # contract via ensure_replaceable below.
  if adopted_link "$target"; then
    LAST_BACKUP_PATH=""
    return 0
  fi
  ensure_replaceable "$target"

  local timestamp backup_dir backup_path base counter marker marker_backup
  timestamp="$(date +%Y%m%d-%H%M%S)"
  ensure_private_dir "$BACKUP_ROOT"
  backup_dir="$BACKUP_ROOT/$(backup_namespace "$target")"
  ensure_private_dir "$backup_dir"
  # Sanitize ':' out of the backup basename only (the target keeps its real
  # name). NTFS forbids ':' in filenames, so backing up a colon-named command
  # file like spec:check.md would otherwise land a broken-named artifact under
  # the backup root on Windows. Normal targets have no ':' so this is a no-op
  # for them.
  base="$(basename "$target")-$timestamp-$$"
  base="${base//:/_}"
  backup_path="$backup_dir/$base"
  counter=0
  while [ -e "$backup_path" ]; do
    counter=$((counter + 1))
    backup_path="$backup_dir/$base-$counter"
  done
  mv "$target" "$backup_path"
  LAST_BACKUP_PATH="$backup_path"
  marker="$target.spec-skill-install"
  if [ -f "$marker" ] && [ ! -L "$marker" ]; then
    marker_backup="$backup_path.spec-skill-install"
    mv "$marker" "$marker_backup"
  fi
  log "Backed up existing $(basename "$target") to $backup_path"
}

copy_runtime() {
  local source_dir="$1"
  local target_dir="$2"
  local version_dir="${3:-$source_dir}"
  local parent staging
  parent="$(dirname "$target_dir")"
  ensure_private_dir "$parent"
  ensure_replaceable "$target_dir"
  # Copy and mark a complete sibling before replacing the installed tree.
  # Replacing (not overlaying) also removes retired launcher files on upgrade.
  staging="$(mktemp -d "$parent/.spec-stage.XXXXXX")"
  if ! cp -R "$source_dir/." "$staging/"; then
    rm -rf -- "$staging"
    fail "could not stage runtime; previous installation untouched"
  fi
  runtime_version="$("$PYTHON_BIN" "$version_dir/scripts/read_version.py" "$version_dir/pyproject.toml" 2>/dev/null || printf unknown)"
  write_file_from_stdin "$staging/.spec-skill-install" <<EOF_MARKER
installed_by=spec/install.sh
source=${PREPARED_SOURCE_DIR:-$source_dir}
version=${runtime_version}
profile=${INSTALL_PROFILE}
EOF_MARKER
  backup_existing "$target_dir"
  if ! mv "$staging" "$target_dir"; then
    [ -z "$LAST_BACKUP_PATH" ] || mv "$LAST_BACKUP_PATH" "$target_dir"
    rm -rf -- "$staging"
    fail "runtime publish failed; previous installation restored"
  fi
}

# install-manifest.json is the single record a doctor reads to learn where a
# host install lives: it never re-derives host directories itself.
write_install_manifest() {
  local host="$1"
  local target_dir="$2"
  "$PYTHON_BIN" - "$target_dir" "$host" "$INSTALL_PROFILE" "${runtime_version:-unknown}" <<'PY_MANIFEST'
import json, sys
from pathlib import Path
root, host, profile, version = sys.argv[1:]
manifest = {"host": host, "path": root, "profile": profile, "version": version}
Path(root, "install-manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
PY_MANIFEST
}

stage_description() {
  case "$1" in
    base) printf '%s\n' "Spec: resolve the next action" ;;
    *) printf '%s\n' "Spec workflow stage" ;;
  esac
}

remove_installer_owned() {
  local target="$1"
  target_exists "$target" || return 0
  if is_installer_owned "$target"; then
    backup_existing "$target"
  fi
}

sweep_retired_skill_dir() {
  local skills_root="$1"
  local retired_name="$2"
  local target="$skills_root/$retired_name"
  local resolved
  if [ -L "$target" ]; then
    if resolved="$(skill_link_resolve "$target" 2>/dev/null)" && [ -d "$resolved" ] && is_installer_owned "$resolved"; then
      rm -f "$target"
    fi
    return 0
  fi
  remove_installer_owned "$target"
}

preflight_claude_targets() {
  local target="$CLAUDE_SKILLS_DIR/$SKILL_NAME"
  ensure_replaceable "$target"
  ensure_replaceable "$CLAUDE_COMMANDS_DIR/$SKILL_NAME.md"
}

# Legacy upgrades can leave retired stage commands and native agent contracts
# outside the skill tree; sweep installer-owned files without touching user files.
sweep_retired_claude_artifacts() {
  local stage name
  for stage in "${STALE_CLAUDE_ALIASES[@]}" "${RETIRED_STAGES[@]}"; do
    remove_installer_owned "$CLAUDE_SKILLS_DIR/$SKILL_NAME:$stage"
    remove_installer_owned "$CLAUDE_COMMANDS_DIR/$SKILL_NAME:$stage.md"
    remove_installer_owned "$CLAUDE_COMMANDS_DIR/$SKILL_NAME/$stage.md"
  done
  rmdir "$CLAUDE_COMMANDS_DIR/$SKILL_NAME" 2>/dev/null || true
  for name in orchestrator planner reviewer confirmer; do
    remove_installer_owned "$CLAUDE_AGENTS_DIR/$name.md"
  done
}

# Detect same-name skills from a different source at the install targets and
# warn prominently. Refuse unless FORCE=1, which backs the foreign skill up
# before replacing it. This keeps a foreign "spec" skill (for example a router
# variant) from being silently overwritten.
check_name_collisions() {
  local requested_claude_skills_dir host target
  local collisions=()
  if host_enabled claude; then
    requested_claude_skills_dir="$CLAUDE_SKILLS_DIR"
    resolve_claude_skill_link "$CLAUDE_SKILLS_DIR/$SKILL_NAME" || true
    validate_claude_skills_root "$requested_claude_skills_dir"
    target="$CLAUDE_SKILLS_DIR/$SKILL_NAME"
    if is_foreign_skill "$target"; then
      collisions+=("$target")
    fi
  fi
  for host in "${SKILL_ONLY_HOSTS[@]}"; do
    host_enabled "$host" || continue
    if skill_link_current "$host"; then
      continue
    fi
    target="$(skill_dir_for "$host")/$SKILL_NAME"
    if is_foreign_skill "$target"; then
      collisions+=("$target")
    fi
  done
  [ "${#collisions[@]}" -gt 0 ] || return 0

  log ""
  log "WARNING: a different '$SKILL_NAME' skill is already installed at:"
  for target in "${collisions[@]}"; do
    log "  - $target"
  done
  log ""
  log "Two skills named '$SKILL_NAME' cannot coexist in the same host; installing"
  log "this one would replace the other. The existing target was not installed by"
  log "this installer, so it will not be touched automatically."
  log ""
  if [ "$FORCE" = "1" ] && [ "${SPEC_UPDATE_OWNED_ONLY:-0}" != "1" ]; then
    log "FORCE=1 is set: each target above will be backed up under $BACKUP_ROOT"
    log "before being replaced."
    return 0
  fi
  fail "Refusing to overwrite a different '$SKILL_NAME' skill. Re-run with FORCE=1 to back it up and replace it, or remove/rename the existing skill first."
}

preflight_pi_targets() {
  local target="$PI_SKILLS_DIR/$SKILL_NAME"
  # A Magpie-managed Pi target is a link to the shared entity; the real
  # install adopts the link (install_pi), so a link is acceptable here. Any
  # other target keeps the strict replaceable contract.
  if [ ! -L "$target" ]; then
    ensure_replaceable "$target"
  fi
  ensure_replaceable "$(pi_template_file "base")"
}

preflight_targets() {
  local host dir name
  if host_enabled claude; then
    require_allowed_root "Claude Code" "$CLAUDE_COMMANDS_DIR" "$HOME/.claude/commands"
    preflight_claude_targets
  fi
  if host_enabled pi; then
    require_allowed_root "Pi" "$PI_SKILLS_DIR" "$HOME/.pi/agent/skills"
    require_allowed_root "Pi prompts" "$PI_PROMPTS_DIR" "$HOME/.pi/agent/prompts"
    preflight_pi_targets
  fi
  for host in "${SKILL_ONLY_HOSTS[@]}"; do
    host_enabled "$host" || continue
    if skill_link_current "$host"; then
      continue
    fi
    dir="$(skill_dir_for "$host")"
    require_allowed_root "$(host_label_for "$host")" "$dir" "$(default_skill_dir_for "$host")"
    # Entity routing adopts (backs up and links) a foreign or copy target, so
    # only a symlink to elsewhere needs the strict refusal here; everything
    # else is checked again by backup_existing inside install_skill_only_host.
    if [ ! -L "$dir/$SKILL_NAME" ]; then
      ensure_replaceable "$dir/$SKILL_NAME"
    fi
  done
  if host_enabled orca; then
    require_allowed_root "Orca" "$ORCA_PLUGIN_DIR" "$HOME/.local/share/spec-harness/orca-plugin"
    ensure_replaceable "$ORCA_PLUGIN_DIR"
    [ -f "$runtime_dir/agent-plugin/orca/orca-plugin.json" ] || fail "missing Orca plugin payload in runtime"
  fi
}

native_plugin_hooks_for() {
  local host="$1"
  [ "${FORCE_HOOKS:-0}" != "1" ] || return 1
  case "$host" in
    claude|gemini|codex|pi) ;;
    *) return 1 ;;
  esac
  if [ "${SPEC_NATIVE_PLUGIN:-0}" = "1" ]; then
    printf '%s\n' "SPEC_NATIVE_PLUGIN=1"
    return 0
  fi
  "$PYTHON_BIN" - "$host" "$HOME" "${PI_DIR:-$HOME/.pi}" <<'PY_NATIVE_PLUGIN'
from __future__ import annotations

import sys
from pathlib import Path

host, home_arg, pi_dir_arg = sys.argv[1:]
home = Path(home_arg)
pi_root = Path(pi_dir_arg)


def find_first(base: Path, suffix: tuple[str, ...]) -> Path | None:
    if not base.is_dir():
        return None
    filename = suffix[-1]
    for candidate in sorted(base.rglob(filename)):
        if candidate.is_file() and candidate.parts[-len(suffix) :] == suffix:
            return candidate
    return None


hit = None
if host == "claude":
    hit = find_first(home / ".claude" / "plugins", ("spec-harness", "hooks", "hooks.json"))
elif host == "gemini":
    direct = home / ".gemini" / "extensions" / "spec-harness" / "hooks" / "hooks.json"
    hit = direct if direct.is_file() else find_first(home / ".gemini" / "extensions", ("spec-harness", "hooks", "hooks.json"))
elif host == "codex":
    hit = find_first(home / ".codex" / "plugins", ("spec-harness", "hooks", "hooks.json"))
elif host == "pi":
    hit = find_first(pi_root / "agent", ("spec-harness", "package.json"))

if hit is not None:
    print(hit)
    raise SystemExit(0)
raise SystemExit(1)
PY_NATIVE_PLUGIN
}

install_hooks_for() {
  local host="$1"
  local runtime_dir="$2"
  local installed_root="$3"
  local native_plugin
  if [ "${NO_HOOKS:-0}" = "1" ]; then
    log "Skipping $(host_label_for "$host") hook installation (--no-hooks / NO_HOOKS=1)."
    return 0
  fi
  if native_plugin="$(native_plugin_hooks_for "$host")"; then
    log "Native Spec plugin already provides hooks for $(host_label_for "$host") ($native_plugin); skipping settings hooks (set FORCE_HOOKS=1 to override)."
    return 0
  fi
  "$PYTHON_BIN" "$runtime_dir/scripts/install_hooks.py" --host "$host" --installed-root "$installed_root" --python-bin "$PYTHON_BIN"
}

host_uses_shared_agents() {
  case "$1" in
    codex) return 0 ;;
    *) return 1 ;;
  esac
}

# Hosts that natively load ~/.agents/skills (such as Codex) do not need a
# duplicate symlink under their own skills root when ~/.agents/skills/spec
# already resolves to an installer-owned runtime entity.
shared_agents_runtime_for() {
  local host="$1" host_dir default_dir shared resolved
  host_uses_shared_agents "$host" || return 1
  host_dir="$(skill_dir_for "$host")" || return 1
  default_dir="$(default_skill_dir_for "$host")" || return 1
  [ "$host_dir" = "$default_dir" ] || return 1
  ! target_exists "$host_dir/$SKILL_NAME" || return 1
  shared="$AGENTS_SKILLS_DIR/$SKILL_NAME"
  target_exists "$shared" || return 1
  if [ -L "$shared" ]; then
    resolved="$(abs_path "$shared" 2>/dev/null)" || return 1
  else
    resolved="$(abs_path "$shared" 2>/dev/null)" || return 1
  fi
  [ -d "$resolved" ] || return 1
  is_installer_owned "$resolved" || return 1
  printf '%s\n' "$resolved"
}

install_claude() {
  local runtime_dir="$1"
  local target="$CLAUDE_SKILLS_DIR/$SKILL_NAME"
  # Magpie-managed machine: the entity lives at $INSTALL_ENTITY (the Claude
  # link already points there), so the copy_runtime lands on the entity and
  # the link keeps delivering it — nothing else to do here.
  log "Installing Claude Code skill to $target"
  copy_runtime "$runtime_dir" "$target"
  write_install_manifest "claude" "$target"
  install_hooks_for "claude" "$runtime_dir" "$target"

  local command_target
  command_target="$CLAUDE_COMMANDS_DIR/$SKILL_NAME.md"

  # Clean up older installer layouts so they don't linger as duplicate slash
  # commands. The skill itself provides the single /spec entry (no command
  # files under commands/spec/). Anything this installer previously created is
  # moved to backups first.
  backup_existing "$command_target"
  sweep_retired_claude_artifacts
  sweep_retired_skill_dir "$CLAUDE_SKILLS_DIR" "spec-autorun"
}

# --- Pi native command surface (F4) -----------------------------------------
# Pi registers <pi-root>/agent/prompts/spec.md as native /spec: the filename
# minus .md is the command name and the body substitutes $@ mechanically.
# Frontmatter values are double-quoted because descriptions contain ": " which
# breaks unquoted YAML scalars. Templates are installer-generated artifacts
# and never enter the export tree.
pi_template_file() {
  local stage="$1"
  if [ "$stage" = "base" ]; then
    printf '%s/%s.md\n' "$PI_PROMPTS_DIR" "$SKILL_NAME"
  else
    printf '%s/%s:%s.md\n' "$PI_PROMPTS_DIR" "$SKILL_NAME" "$stage"
  fi
}

pi_write_template() {
  local stage="$1"
  local target_file description
  target_file="$(pi_template_file "$stage")"
  description="$(stage_description "$stage")"
  backup_existing "$target_file"
  write_file_from_stdin "$target_file" <<EOF_TEMPLATE
---
description: "$description"
argument-hint: "[query]"
---
Use the installed skill \`$SKILL_NAME\` for this request. Resume an active
package from its disk state and \`spec.py next\`; for quick/run/check work,
follow the loop in \`references/exec.md\`.
Forward user arguments unchanged: \$@
EOF_TEMPLATE
  write_file_from_stdin "$target_file.spec-skill-install" <<EOF_MARKER
installed_by=spec/install.sh
target=spec
stage=$stage
EOF_MARKER
}

pi_sweep_stale_templates() {
  # Stage retirement leaves installer-owned templates behind; user-owned
  # files never carry our marker and are left untouched.
  local stage
  for stage in "${STALE_CLAUDE_ALIASES[@]}" "${RETIRED_STAGES[@]}"; do
    remove_installer_owned "$(pi_template_file "$stage")"
  done
}

install_pi() {
  local runtime_dir="$1"
  local target="$PI_SKILLS_DIR/$SKILL_NAME"
  # Magpie-managed machine: adopt the shared entity instead of replacing Pi's
  # link with a second copy. The prompt template still lands in Pi's own
  # prompts directory — it is a Pi-native command file, not skill payload.
  if [ -n "${INSTALL_ENTITY:-}" ] && [ "$(abs_path "$(dirname "$target")")/$SKILL_NAME" != "$INSTALL_ENTITY" ]; then
    log "Linking Pi skill to the shared install at $INSTALL_ENTITY"
    backup_existing "$target"
    ln -sfn "$INSTALL_ENTITY" "$target"
    write_install_manifest "pi" "$INSTALL_ENTITY"
    install_hooks_for "pi" "$runtime_dir" "$INSTALL_ENTITY"
  else
    log "Installing Pi skill to $target"
    copy_runtime "$runtime_dir" "$target"
    write_install_manifest "pi" "$target"
    install_hooks_for "pi" "$runtime_dir" "$target"
  fi
  log "Installing Pi prompt template to $PI_PROMPTS_DIR (/spec)"
  pi_sweep_stale_templates
  pi_write_template "base"
  sweep_retired_skill_dir "$PI_SKILLS_DIR" "spec-autorun"
}

install_skill_only_host() {
  local host="$1"
  local runtime_dir="$2"
  local target
  target="$(skill_dir_for "$host")/$SKILL_NAME"
  # Magpie-managed machine: the entity already exists somewhere else (Magpie
  # library, a relocated Claude root). Adopt it — link this host's path to the
  # entity and point the host's hooks at the entity — so every host shares one
  # copy and same-name duplicates never reappear. Fresh layout (no entity yet):
  # the first host install creates the entity in place as before.
  if [ -n "${INSTALL_ENTITY:-}" ] && [ "$(abs_path "$(dirname "$target")")/$SKILL_NAME" != "$INSTALL_ENTITY" ]; then
    log "Linking $(host_label_for "$host") skill to the shared install at $INSTALL_ENTITY"
    ensure_private_dir "$(dirname "$target")"
    # A pre-link copy at the target is backed up, then replaced by the link —
    # same contract as copy_runtime, never an overlay.
    backup_existing "$target"
    ln -sfn "$INSTALL_ENTITY" "$target"
    write_install_manifest "$host" "$INSTALL_ENTITY"
    install_hooks_for "$host" "$runtime_dir" "$INSTALL_ENTITY"
    return 0
  fi
  log "Installing $(host_label_for "$host") skill to $target"
  copy_runtime "$runtime_dir" "$target"
  write_install_manifest "$host" "$target"
  install_hooks_for "$host" "$runtime_dir" "$target"
}

resolve_orca_bin() {
  local found real_home
  if [ -n "${ORCA_BIN:-}" ] && [ -x "$ORCA_BIN" ]; then
    printf '%s\n' "$ORCA_BIN"
    return 0
  fi
  if found="$(command -v orca 2>/dev/null)" && [ -n "$found" ]; then
    printf '%s\n' "$found"
    return 0
  fi
  # Only fall back to the macOS app bundle when HOME is the real user home,
  # keeping hermetic sandbox tests isolated from any host desktop daemon.
  real_home="$("$PYTHON_BIN" -c 'import os, pwd; print(pwd.getpwuid(os.getuid()).pw_dir)' 2>/dev/null || true)"
  if [ -n "$real_home" ] && [ "$HOME" = "$real_home" ] && [ -x "/Applications/Orca.app/Contents/Resources/bin/orca" ]; then
    printf '%s\n' "/Applications/Orca.app/Contents/Resources/bin/orca"
    return 0
  fi
  return 1
}

orca_approval_fingerprint() {
  "$PYTHON_BIN" -c '
import json, sys
try:
    payload = json.load(sys.stdin)
except Exception:
    raise SystemExit(1)
err = payload.get("error") or {}
data = err.get("data") or payload.get("data") or {}
fp = data.get("approvalFingerprint") or ""
if fp:
    print(fp)
    raise SystemExit(0)
raise SystemExit(1)
' 2>/dev/null
}

sync_orca_plugin() {
  local plugin_dir="$1"
  local orca_bin list_out out rc fp approve_out approve_rc
  if [ "${NO_ORCA_REGISTER:-0}" = "1" ]; then
    log "Skipping Orca plugin CLI registration (NO_ORCA_REGISTER=1); staged at $plugin_dir"
    return 0
  fi
  if ! orca_bin="$(resolve_orca_bin)"; then
    log "Orca CLI not found; install the staged plugin in Orca with:"
    log "  orca plugin install $plugin_dir"
    return 0
  fi
  list_out="$("$orca_bin" plugin list 2>/dev/null || true)"
  if printf '%s\n' "$list_out" | grep -Eq '^local\.spec-harness[[:space:]]' &&
    ! printf '%s\n' "$list_out" | grep -E '^local\.spec-harness[[:space:]]' | grep -Eq '(^|[[:space:],])dev($|[[:space:],])'; then
    rc=0
    out="$("$orca_bin" plugin update local.spec-harness --json 2>&1)" || rc=$?
    if [ "$rc" -eq 0 ]; then
      log "Updated Orca plugin: local.spec-harness"
    elif [ "$rc" -eq 3 ]; then
      fp="$(printf '%s' "$out" | orca_approval_fingerprint || true)"
      if [ "${ORCA_APPROVE:-0}" = "1" ] && [ -n "$fp" ]; then
        approve_rc=0
        approve_out="$("$orca_bin" plugin update local.spec-harness --approve "$fp" --json 2>&1)" || approve_rc=$?
        if [ "$approve_rc" -eq 0 ]; then
          log "Updated and approved Orca plugin: local.spec-harness"
        else
          log "Orca plugin update approval failed ($approve_out); run manually:"
          log "  $orca_bin plugin update local.spec-harness --approve $fp"
        fi
      elif [ -n "$fp" ]; then
        log "Orca plugin update requires approval. Run:"
        log "  $orca_bin plugin update local.spec-harness --approve $fp"
      else
        log "Orca plugin update requires approval; run: $orca_bin plugin update local.spec-harness"
      fi
    else
      log "Orca plugin staged at $plugin_dir; sync when Orca is running:"
      log "  $orca_bin plugin update local.spec-harness"
    fi
    return 0
  fi

  rc=0
  out="$("$orca_bin" plugin install "$plugin_dir" --json 2>&1)" || rc=$?
  if [ "$rc" -eq 0 ]; then
    log "Registered Orca plugin: local.spec-harness"
  elif [ "$rc" -eq 3 ]; then
    fp="$(printf '%s' "$out" | orca_approval_fingerprint || true)"
    if [ "${ORCA_APPROVE:-0}" = "1" ] && [ -n "$fp" ]; then
      approve_rc=0
      approve_out="$("$orca_bin" plugin install "$plugin_dir" --approve "$fp" --json 2>&1)" || approve_rc=$?
      if [ "$approve_rc" -eq 0 ]; then
        log "Registered and approved Orca plugin: local.spec-harness"
      else
        log "Orca plugin approval failed ($approve_out); run manually:"
        log "  $orca_bin plugin install $plugin_dir --approve $fp"
      fi
    elif [ -n "$fp" ]; then
      log "Orca plugin staged at $plugin_dir. Approve in Orca with:"
      log "  $orca_bin plugin install $plugin_dir --approve $fp"
    else
      log "Orca plugin staged at $plugin_dir; approve with: $orca_bin plugin install $plugin_dir"
    fi
  else
    log "Orca plugin staged at $plugin_dir; install in Orca when running:"
    log "  $orca_bin plugin install $plugin_dir"
  fi
}

install_orca() {
  local runtime_dir="$1"
  local src="$runtime_dir/agent-plugin/orca"
  log "Installing Orca plugin to $ORCA_PLUGIN_DIR"
  copy_runtime "$src" "$ORCA_PLUGIN_DIR" "$runtime_dir"
  write_install_manifest "orca" "$ORCA_PLUGIN_DIR"
  sync_orca_plugin "$ORCA_PLUGIN_DIR"
}

install_update_launcher() {
  local runtime_dir="$1"
  local bin_dir="$HOME/.local/bin"
  local update_dir="$HOME/.local/share/spec-harness"
  local launcher="$bin_dir/spec-harness"
  local updater="$update_dir/update_release.py"
  local updater_installer="$update_dir/install.sh"
  local target
  for target in "$bin_dir" "$update_dir"; do
    if [ -L "$target" ] || { [ -e "$target" ] && [ ! -d "$target" ]; }; then
      log "Update command not installed: unsafe directory $target"
      return 0
    fi
  done
  for target in "$launcher" "$updater" "$updater_installer" "$launcher.spec-skill-install" "$updater.spec-skill-install" "$updater_installer.spec-skill-install"; do
    if [ -L "$target" ] || { target_exists "$target" && ! is_installer_owned "$target"; }; then
      log "Update command not installed: user-owned target $target"
      return 0
    fi
  done
  mkdir -p "$bin_dir" "$update_dir"
  backup_existing "$updater"
  cp "$runtime_dir/updater/update_release.py" "$updater"
  write_update_file "$updater.spec-skill-install" <<'EOF_UPDATER_MARKER'
installed_by=spec/install.sh
EOF_UPDATER_MARKER
  backup_existing "$updater_installer"
  cp "$runtime_dir/install.sh" "$updater_installer"
  write_update_file "$updater_installer.spec-skill-install" <<'EOF_INSTALLER_MARKER'
installed_by=spec/install.sh
EOF_INSTALLER_MARKER
  backup_existing "$launcher"
  write_update_file "$launcher" <<'EOF_UPDATER_LAUNCHER'
#!/usr/bin/env bash
set -euo pipefail
if command -v python3 >/dev/null 2>&1 && python3 -c 'import sys' >/dev/null 2>&1; then
  exec python3 "$HOME/.local/share/spec-harness/update_release.py" "$@"
elif command -v python >/dev/null 2>&1 && python -c 'import sys' >/dev/null 2>&1; then
  exec python "$HOME/.local/share/spec-harness/update_release.py" "$@"
fi
printf '%s\n' 'error: a working Python 3.9+ is required' >&2
exit 1
EOF_UPDATER_LAUNCHER
  chmod 755 "$launcher"
  write_update_file "$launcher.spec-skill-install" <<'EOF_LAUNCHER_MARKER'
installed_by=spec/install.sh
EOF_LAUNCHER_MARKER
  log "Update: $launcher update"
  case ":$PATH:" in
    *":$bin_dir:"*) ;;
    *) log "Add $bin_dir to PATH to use: spec-harness update" ;;
  esac
}

write_update_file() {
  local target="$1" temporary
  temporary="$(mktemp "$(dirname "$target")/.spec-update.XXXXXX")"
  cat > "$temporary"
  mv -f "$temporary" "$target"
}

# Resolve one symlink hop to its absolute target directory, or fail with a
# non-zero status. Unlike resolve_claude_skill_link this helper never aborts
# the run: callers that only report (DRY_RUN) need a verdict, not a fatal
# error, for the same layouts a real install refuses.
skill_link_resolve() {
  local link="$1" target resolved
  [ -L "$link" ] || return 1
  target="$(readlink "$link")"
  case "$target" in
    /*) resolved="$target" ;;
    *) resolved="$(cd "$(dirname "$link")" && cd "$(dirname "$target")" 2>/dev/null && printf '%s/%s\n' "$(pwd)" "$(basename "$target")")" ;;
  esac
  # Dangling, chained and non-directory links never resolve.
  [ -n "$resolved" ] || return 1
  [ -e "$resolved" ] || return 1
  [ ! -L "$resolved" ] || return 1
  [ -d "$resolved" ] || return 1
  printf '%s\n' "$resolved"
}

# Skill-only hosts often alias their `spec` directory to another host's
# install (Magpie-managed fan-out links are the common case). When the
# symlink points at a target this run keeps current — including the shared
# install entity the run routes every host to — the link already
# delivers the latest skill and no separate copy is needed.
skill_link_current() {
  local host="$1"
  local link resolved link_target claude_link
  link="$(skill_dir_for "$host")/$SKILL_NAME"
  if ! resolved="$(skill_link_resolve "$link")"; then
    [ "$host" = "agents" ] || return 1
    [ -L "$link" ] || return 1
    host_enabled claude || return 1
    claude_link="$HOME/.claude/skills/$SKILL_NAME"
    [ -L "$claude_link" ] || return 1
    link_target="$(readlink "$link")"
    case "$link_target" in
      /*) ;;
      *) link_target="$(cd "$(dirname "$link")" && cd "$(dirname "$link_target")" 2>/dev/null && printf '%s/%s\n' "$(pwd)" "$(basename "$link_target")")" || return 1 ;;
    esac
    [ "$link_target" = "$claude_link" ] || return 1
    resolved="$(skill_link_resolve "$claude_link")" || return 1
    is_installer_owned "$resolved" || return 1
  fi
  # The shared entity this run routes every host to counts, whatever
  # directory it lives in (Magpie library, a relocated Claude root, ...) —
  # except when this host's own path IS the entity: a link that resolves to
  # itself means the entity lives here and the real install upgrades it in
  # place, which is not "already current".
  if [ -n "${INSTALL_ENTITY:-}" ] && [ "$resolved" = "$INSTALL_ENTITY" ] && [ "$resolved" != "$link" ]; then
    return 0
  fi
  # Only a target this installer owns and keeps current this run counts.
  if host_enabled claude && [ "$resolved" = "$CLAUDE_SKILLS_DIR/$SKILL_NAME" ]; then
    return 0
  fi
  if host_enabled pi && [ "$resolved" = "$PI_SKILLS_DIR/$SKILL_NAME" ]; then
    return 0
  fi
  local other
  for other in "${SKILL_ONLY_HOSTS[@]}"; do
    host_enabled "$other" || continue
    if [ "$other" != "$host" ] && [ "$resolved" = "$(skill_dir_for "$other")/$SKILL_NAME" ]; then
      return 0
    fi
  done
  return 1
}

# zcode keeps its historical name for the logs; the semantics are the
# shared skill_link_current contract above.
zcode_link_current() {
  skill_link_current zcode
}

preview_target_for() {
  case "$1" in
    claude) printf '%s\n' "$CLAUDE_SKILLS_DIR/$SKILL_NAME" ;;
    pi) printf '%s\n' "$PI_SKILLS_DIR/$SKILL_NAME" ;;
    *) printf '%s\n' "$(skill_dir_for "$1")/$SKILL_NAME" ;;
  esac
}

# DRY_RUN report: classify every enabled host target with the same decision
# logic as a real install (owned/foreign/symlink), then stop before any write.
dry_run_report() {
  local host target resolved_claude
  # Mirror the real install's ordering: a real install resolves the shared
  # entity (Claude link, else the Magpie library copy) before any skill-only
  # verdict, so the preview resolves it too. A link the real install would
  # refuse (dangling, chained, non-owned) stays unresolved here and is
  # reported as a symlink refusal instead of aborting a zero-write preview.
  INSTALL_ENTITY=""
  resolve_install_entity || INSTALL_ENTITY=""
  if host_enabled claude; then
    if resolved_claude="$(skill_link_resolve "$CLAUDE_SKILLS_DIR/$SKILL_NAME")" && is_installer_owned "$resolved_claude"; then
      CLAUDE_SKILLS_DIR="$(dirname "$resolved_claude")"
    fi
  fi
  for host in claude pi "${SKILL_ONLY_HOSTS[@]}"; do
    host_enabled "$host" || continue
    target="$(preview_target_for "$host")"
    # Entity hosts (claude, pi) are upgraded in place by the real install even
    # when their path resolves to the entity, so they never take the
    # "already current" wording — classify them first, by host.
    if [ -n "${INSTALL_ENTITY:-}" ] && [ "$target" = "$INSTALL_ENTITY" ]; then
      # This host's own path IS the entity: the real install upgrades it in
      # place (install_claude/install_pi/install_skill_only_host fall through
      # to copy_runtime when target == entity).
      printf 'would upgrade %s skill in place: %s\n' "$host" "$target"
      continue
    fi
    case " ${SKILL_ONLY_HOSTS[*]} " in
      *" $host "*)
        if skill_link_current "$host"; then
          printf 'already current via symlink: %s (%s)\n' "$(host_label_for "$host")" "$target"
          continue
        fi
        local shared_root
        if shared_root="$(shared_agents_runtime_for "$host")"; then
          printf 'already current via shared agents skill: %s (%s)\n' "$(host_label_for "$host")" "$shared_root"
          continue
        fi
        ;;
    esac
    # An existing link that is NOT the entity keeps the fail-closed contract:
    # dangling and chained links say so instead of being silently re-pointed.
    if [ -L "$target" ] && ! [ -e "$target" ]; then
      printf 'would refuse symlink target (dangling): %s (%s)\n' "$(host_label_for "$host")" "$target"
      continue
    fi
    if [ -L "$target" ] && [ -L "$(readlink "$target")" ]; then
      printf 'would refuse symlink target (chained): %s (%s)\n' "$(host_label_for "$host")" "$target"
      continue
    fi
    if [ -n "${INSTALL_ENTITY:-}" ]; then
      # Every host routes to the shared entity: a missing, copy or symlink
      # target all end up as one link to $INSTALL_ENTITY. abs_path follows a
      # symlinked target, so compare the link's own path (no resolution).
      case "$target" in
        "$INSTALL_ENTITY")
          printf 'already current via symlink: %s (%s)\n' "$(host_label_for "$host")" "$target"
          ;;
        "$HOME/.claude/skills/$SKILL_NAME")
          printf 'would upgrade Claude Code skill in place: %s\n' "$target"
          ;;
        "$HOME/.pi/agent/skills/$SKILL_NAME")
          printf 'would upgrade Pi skill in place: %s\n' "$target"
          ;;
        *)
          if [ -L "$target" ]; then
            printf 'would link %s skill to the shared install: %s -> %s\n' "$(host_label_for "$host")" "$target" "$INSTALL_ENTITY"
          elif target_exists "$target"; then
            printf 'would replace %s copy with a link to the shared install: %s\n' "$(host_label_for "$host")" "$target"
          else
            printf 'would link %s skill to the shared install: %s\n' "$(host_label_for "$host")" "$target"
          fi
          ;;
      esac
      continue
    fi
    if [ -L "$target" ]; then
      printf 'would refuse symlink target: %s (%s)\n' "$(host_label_for "$host")" "$target"
    elif ! target_exists "$target"; then
      printf 'would install %s skill: %s\n' "$(host_label_for "$host")" "$target"
    elif is_installer_owned "$target"; then
      printf 'would upgrade %s skill in place: %s\n' "$(host_label_for "$host")" "$target"
    elif [ "$FORCE" = "1" ]; then
      printf 'would back up and replace user skill: %s (%s)\n' "$(host_label_for "$host")" "$target"
    else
      printf 'would refuse user-owned skill (set FORCE=1 to back it up and replace): %s (%s)\n' "$(host_label_for "$host")" "$target"
    fi
  done
  if host_enabled orca; then
    target="$ORCA_PLUGIN_DIR"
    if [ -L "$target" ]; then
      printf 'would refuse symlink target: Orca (%s)\n' "$target"
    elif ! target_exists "$target"; then
      printf 'would install Orca plugin: %s\n' "$target"
    elif is_installer_owned "$target"; then
      printf 'would upgrade Orca plugin in place: %s\n' "$target"
    elif [ "$FORCE" = "1" ]; then
      printf 'would back up and replace user Orca plugin: Orca (%s)\n' "$target"
    else
      printf 'would refuse user-owned Orca plugin (set FORCE=1 to back it up and replace): Orca (%s)\n' "$target"
    fi
  fi
}

parse_args() {
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --no-hooks) NO_HOOKS=1 ;;
      --force-hooks) FORCE_HOOKS=1 ;;
      --approve-orca) ORCA_APPROVE=1 ;;
      -h|--help)
        log "Usage: bash install.sh [--no-hooks] [--force-hooks] [--approve-orca]"
        exit 0
        ;;
      *) fail "unknown option: $1" ;;
    esac
    shift
  done
}

main() {
  parse_args "$@"
  need_cmd mktemp
  PYTHON_BIN="$(resolve_python)" || fail "missing a working python3 or python on PATH (Windows: the python3 stub may be broken; install Python or ensure python is on PATH)"
  validate_inputs
  trap cleanup_temp EXIT

  local runtime_dir
  if [ -z "$INSTALL_HOSTS" ]; then
    if ! resolve_default_hosts; then
      log "No INSTALL_HOSTS given and no spec host detected on this machine; nothing was installed."
      log "Re-run with INSTALL_HOSTS=all to install every host, or INSTALL_HOSTS=<tokens> to pick hosts."
      return 0
    fi
  fi
  if [ "$DRY_RUN" = "1" ]; then
    dry_run_report
    return 0
  fi
  prepare_source
  INSTALL_TEMP_DIR="$(mktemp -d "${TMPDIR:-/tmp}/spec-skill-install.XXXXXX")"
  runtime_dir="$INSTALL_TEMP_DIR/runtime"

  log "Install profile: $INSTALL_PROFILE — single-entry /spec kernel"

  export_runtime "$PREPARED_SOURCE_DIR" "$runtime_dir"
  CLAUDE_ALIASES=()
  check_name_collisions
  preflight_targets
  if [ "$PREFLIGHT_ONLY" = "1" ]; then
    log "Installer preflight passed."
    return 0
  fi

  # Resolve the one shared entity before any host is written. A Magpie-managed
  # machine resolves through its links; a fresh machine resolves to nothing and
  # the first install creates the entity in its own skills root, as before.
  INSTALL_ENTITY=""
  if resolve_install_entity; then
    log "Routing every host to the shared install entity: $INSTALL_ENTITY"
  fi

  if host_enabled claude; then
    install_claude "$runtime_dir"
  fi
  if host_enabled pi; then
    install_pi "$runtime_dir"
  fi
  local host link_path resolved_root shared_root
  for host in "${SKILL_ONLY_HOSTS[@]}"; do
    host_enabled "$host" || continue
    sweep_retired_skill_dir "$(skill_dir_for "$host")" "spec-autorun"
    if skill_link_current "$host"; then
      link_path="$(skill_dir_for "$host")/$SKILL_NAME"
      log "$(host_label_for "$host") skill already current via symlink: $link_path -> $(readlink "$link_path")"
      resolved_root="$(abs_path "$link_path")"
      install_hooks_for "$host" "$runtime_dir" "$resolved_root"
      continue
    fi
    if shared_root="$(shared_agents_runtime_for "$host")"; then
      log "$(host_label_for "$host") skill already current via shared agents skill: $shared_root"
      install_hooks_for "$host" "$runtime_dir" "$shared_root"
      continue
    fi
    install_skill_only_host "$host" "$runtime_dir"
  done
  if host_enabled orca; then
    install_orca "$runtime_dir"
  fi
  install_update_launcher "$runtime_dir"

  log ""
  log "Installed spec skill. Verify with:"
  if host_enabled claude; then
    log "  $PYTHON_BIN $CLAUDE_SKILLS_DIR/$SKILL_NAME/scripts/spec.py doctor"
    log "  Claude Code command: /spec"
  fi
  if host_enabled pi; then
    log "  $PYTHON_BIN $PI_SKILLS_DIR/$SKILL_NAME/scripts/spec.py doctor"
    log "  Pi command: /spec — run /reload in Pi to pick up new prompts"
  fi
  for host in "${SKILL_ONLY_HOSTS[@]}"; do
    host_enabled "$host" || continue
    log "  $PYTHON_BIN $(skill_dir_for "$host")/$SKILL_NAME/scripts/spec.py doctor"
    log "  $(host_label_for "$host"): $(host_trigger_hint "$host")"
  done
  if host_enabled orca; then
    log "  Orca plugin: $ORCA_PLUGIN_DIR (open Spec Harness in Orca's right sidebar)"
  fi

  # AGENTS.md is also read by Codex, OpenCode, Gemini CLI, and other hosts at
  # the same instruction layer as SKILL.md. This is advisory only.
  if [ -f "$PWD/AGENTS.md" ]; then
    log ""
    log "Note: AGENTS.md detected in $PWD. Hosts that read AGENTS.md (Codex,"
    log "OpenCode, Gemini CLI, ...) load it at the same instruction layer as this"
    log "skill's SKILL.md; keep workflow rules aligned across both, and mention the"
    log "spec skill in AGENTS.md if the project relies on it."
  fi
}

main "$@"
