#!/bin/sh

payload=$(cat 2>/dev/null) || exit 0
case "$0" in
  */*) directory=${0%/*} ;;
  *) directory=. ;;
esac

if [ -f "$directory/spec-probe.awk" ]; then
  probe=$(printf '%s' "$payload" | LC_ALL=C awk -f "$directory/spec-probe.awk" 2>/dev/null) || probe='!'
else
  probe='!'
fi

case "$probe" in
  C*|N*) target=${probe#?}; target=${target:-"$PWD"} ;;
  *) target='' ;;
esac

in_spec=0
if [ -n "$target" ]; then
  case "$target" in
    /*) resolved=$(cd -P "$target" 2>/dev/null && pwd -P) || resolved='' ;;
    *) resolved='' ;;
  esac
  if [ -n "$resolved" ]; then
    while :; do
      if [ -e "$resolved/.git" ]; then
        [ -e "$resolved/.spec" ] || exit 0
        in_spec=1
        break
      fi
      [ "$resolved" != / ] || exit 0
      resolved=${resolved%/*}
      [ -n "$resolved" ] || resolved=/
    done
  fi
fi

SPEC_RUNTIME_ROOT=''
SPEC_PYTHON_BIN=''
if [ -f "$directory/hook-runtime.env" ]; then
  while IFS= read -r line || [ -n "$line" ]; do
    case "$line" in
      SPEC_RUNTIME_ROOT=*) SPEC_RUNTIME_ROOT=${line#SPEC_RUNTIME_ROOT=} ;;
      SPEC_PYTHON_BIN=*) SPEC_PYTHON_BIN=${line#SPEC_PYTHON_BIN=} ;;
    esac
  done < "$directory/hook-runtime.env"
fi

runtime=''
resolve_runtime() {
  if [ -f "$directory/spec_hook.py" ]; then
    runtime="$directory/spec_hook.py"
    return 0
  fi
  if [ -n "$SPEC_RUNTIME_ROOT" ] && [ -f "$SPEC_RUNTIME_ROOT/hooks/spec_hook.py" ]; then
    runtime="$SPEC_RUNTIME_ROOT/hooks/spec_hook.py"
    return 0
  fi
  home=${HOME:-}
  [ -n "$home" ] || return 1
  for root in \
    "${MAGPIE_LIBRARY_SKILLS_DIR:-$home/.config/magpie/library/skills}/spec" \
    "$home/.agents/skills/spec" \
    "$home/.claude/skills/spec" \
    "$home/.codex/skills/spec" \
    "$home/.cursor/skills/spec" \
    "$home/.gemini/skills/spec" \
    "${XDG_CONFIG_HOME:-$home/.config}/opencode/skills/spec" \
    "${PI_DIR:-$home/.pi}/agent/skills/spec" \
    "$home/.openclaw/skills/spec" \
    "${HERMES_HOME:-$home/.hermes}/skills/spec" \
    "$home/.zcode/skills/spec" \
    "${DSH_HOME:-$home/.dsh}/skills/spec" \
    "$home/.config/devin/skills/spec" \
    "$home/.grok/skills/spec"
  do
    if [ -f "$root/hooks/spec_hook.py" ]; then
      runtime="$root/hooks/spec_hook.py"
      return 0
    fi
  done
  return 1
}

python_bin=''
resolve_python() {
  if [ -n "$SPEC_PYTHON_BIN" ] && [ -x "$SPEC_PYTHON_BIN" ]; then
    python_bin="$SPEC_PYTHON_BIN"
    return 0
  fi
  py=$(command -v python3 2>/dev/null || true)
  if [ -n "$py" ] && [ -x "$py" ]; then
    python_bin="$py"
    return 0
  fi
  for py in /opt/homebrew/bin/python3 /usr/local/bin/python3 /usr/bin/python3; do
    if [ -x "$py" ]; then
      python_bin="$py"
      return 0
    fi
  done
  py=$(command -v python 2>/dev/null || true)
  if [ -n "$py" ] && [ -x "$py" ] && "$py" -c 'import sys; raise SystemExit(0 if sys.version_info[0] >= 3 else 1)' >/dev/null 2>&1; then
    python_bin="$py"
    return 0
  fi
  return 1
}

pwd_in_spec() {
  cur=$(cd -P "${PWD:-.}" 2>/dev/null && pwd -P) || return 1
  while :; do
    if [ -e "$cur/.git" ]; then
      [ -e "$cur/.spec" ] && return 0
      return 1
    fi
    [ "$cur" != / ] || return 1
    cur=${cur%/*}
    [ -n "$cur" ] || cur=/
  done
}

emit_degraded() {
  reason=$1
  shift
  [ "$in_spec" = "1" ] || pwd_in_spec || return 0
  host=claude
  event=''
  expect_host=0
  for arg in "$@"; do
    if [ "$expect_host" = "1" ]; then
      host=$arg
      expect_host=0
    elif [ "$arg" = "--host" ]; then
      expect_host=1
    else
      event=$arg
    fi
  done
  case "$event" in
    start|pre_tool) ;;
    *) return 0 ;;
  esac
  msg="Spec hook degraded: $reason. Run /spec doctor --fix."
  case "$host" in
    cursor) return 0 ;;
    opencode|pi|openclaw|hermes)
      printf '{"context":"%s"}\n' "$msg"
      ;;
    gemini)
      if [ "$event" = "start" ]; then ev=SessionStart; else ev=BeforeTool; fi
      printf '{"hookSpecificOutput":{"hookEventName":"%s","additionalContext":"%s"}}\n' "$ev" "$msg"
      ;;
    *)
      if [ "$event" = "start" ]; then ev=SessionStart; else ev=PreToolUse; fi
      printf '{"hookSpecificOutput":{"hookEventName":"%s","additionalContext":"%s"}}\n' "$ev" "$msg"
      ;;
  esac
}

resolve_runtime || {
  emit_degraded "runtime spec_hook.py not found" "$@"
  exit 0
}
resolve_python || {
  emit_degraded "Python 3 not found" "$@"
  exit 0
}
# Only pre_tool can stop at a proven no-op. Keep the diagnostics above
# and send older probes (C) and inconclusive input (!) to the dispatcher.
case "$in_spec:$probe" in
  1:N*)
    if [ "$#" = 3 ] && [ "$1" = --host ] && [ "$3" = pre_tool ]; then exit 0; fi
    if [ "$#" = 1 ] && [ "$1" = pre_tool ]; then exit 0; fi
    ;;
esac
printf '%s\n' "$payload" | exec "$python_bin" "$runtime" "$@"
