#!/bin/sh

case "$0" in
  */*) GUARD_DIR="${0%/*}" ;;
  *) GUARD_DIR="." ;;
esac
[ -n "$GUARD_DIR" ] || GUARD_DIR="/"
GUARD="${GUARD_DIR}/swarm_guard.py"

if [ -n "${SWARM_TEAMWORK_GUARDS_PATH:-}" ]; then
  case "$SWARM_TEAMWORK_GUARDS_PATH" in
    */*) CFG_DIR="${SWARM_TEAMWORK_GUARDS_PATH%/*}" ;;
    *) CFG_DIR="." ;;
  esac
  [ -n "$CFG_DIR" ] || CFG_DIR="/"
else
  CFG_DIR="${HOME:-}/.gemini/config/swarm-teamwork"
fi
CFG_FILE="${CFG_DIR}/python-path.txt"

probe_py() {
  _py="$1"
  [ -n "$_py" ] && [ -x "$_py" ] && [ ! -d "$_py" ] || return 1
  "$_py" -B -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" </dev/null >/dev/null 2>&1
}

emit_missing_deny() {
  printf '%s\n' '{"decision":"deny","reason":"swarm-teamwork requires Python 3.10+, and no Python 3.10+ interpreter was found on this machine. Install Python 3.10+ in an external terminal, write its executable path to ~/.gemini/config/swarm-teamwork/python-path.txt, or disable the swarm-teamwork plugin before continuing."}'
}

emit_cached_fail_deny() {
  printf '%s\n' '{"decision":"deny","reason":"swarm-teamwork PreToolUse guard failed closed because cached Python execution failed (cache cleared). Retry the tool call, or install Python 3.10+ in an external terminal and write its executable path to ~/.gemini/config/swarm-teamwork/python-path.txt."}'
}

emit_override_fail_deny() {
  printf '%s\n' '{"decision":"deny","reason":"swarm-teamwork PreToolUse guard failed closed because SWARM_TEAMWORK_PYTHON does not point to a working Python 3.10+ executable. Install Python 3.10+ in an external terminal, fix or unset SWARM_TEAMWORK_PYTHON, or write a valid Python 3.10+ path to ~/.gemini/config/swarm-teamwork/python-path.txt before continuing."}'
}

emit_exec_fail_deny() {
  printf '%s\n' '{"decision":"deny","reason":"swarm-teamwork PreToolUse guard failed closed because Python 3.10+ guard execution exited with a non-zero status. Verify or install Python 3.10+ in an external terminal, or write a working Python 3.10+ path to ~/.gemini/config/swarm-teamwork/python-path.txt before retrying."}'
}

# Step A: Explicit SWARM_TEAMWORK_PYTHON override
if [ -n "${SWARM_TEAMWORK_PYTHON:-}" ]; then
  if probe_py "$SWARM_TEAMWORK_PYTHON"; then
    "$SWARM_TEAMWORK_PYTHON" -B "$GUARD"
    if [ "$?" -ne 0 ]; then
      emit_exec_fail_deny
    fi
    exit 0
  fi
  emit_override_fail_deny
  exit 0
fi

# Step B: Warm fast path via python-path.txt (zero external binaries required)
if [ -f "$CFG_FILE" ] && [ -r "$CFG_FILE" ]; then
  CR=$(printf '\r')
  CACHED_PY=""
  IFS= read -r CACHED_PY < "$CFG_FILE" || :
  CACHED_PY="${CACHED_PY%"$CR"}"
  if [ -n "$CACHED_PY" ] && [ -x "$CACHED_PY" ] && [ ! -d "$CACHED_PY" ]; then
    "$CACHED_PY" -B "$GUARD"
    if [ "$?" -eq 0 ]; then
      exit 0
    fi
    rm -f "$CFG_FILE" 2>/dev/null || : > "$CFG_FILE" 2>/dev/null || :
    emit_cached_fail_deny
    exit 0
  fi
  rm -f "$CFG_FILE" 2>/dev/null || : > "$CFG_FILE" 2>/dev/null || :
fi

# Step C: Cold discovery across PATH and fixed-depth standard locations
FOUND_PY=""
for _name in python3 python; do
  if [ -z "$FOUND_PY" ]; then
    _cand=$(command -v "$_name" 2>/dev/null || :)
    if [ -n "$_cand" ] && probe_py "$_cand"; then
      FOUND_PY="$_cand"
    fi
  fi
done

if [ -z "$FOUND_PY" ] && [ -n "${HOME:-}" ]; then
  for _cand in \
    "$HOME/miniconda3/bin/python3" \
    "$HOME/miniconda3/envs"/*/bin/python3 \
    "$HOME/miniforge3/bin/python3" \
    "$HOME/miniforge3/envs"/*/bin/python3 \
    "$HOME/anaconda3/bin/python3" \
    "$HOME/anaconda3/envs"/*/bin/python3 \
    "$HOME/.local/share/uv/python"/*/bin/python3 \
    "$HOME/.pyenv/shims/python3"
  do
    if [ -z "$FOUND_PY" ] && probe_py "$_cand"; then
      FOUND_PY="$_cand"
      break
    fi
  done
fi

if [ -z "$FOUND_PY" ]; then
  SYSROOT="${SWARM_TEAMWORK_SYSROOT:-}"
  for _cand in \
    "${SYSROOT}/opt/homebrew/bin/python3" \
    "${SYSROOT}/usr/local/bin/python3" \
    "${SYSROOT}/opt/conda/bin/python3"
  do
    if [ -z "$FOUND_PY" ] && probe_py "$_cand"; then
      FOUND_PY="$_cand"
      break
    fi
  done
fi

if [ -n "$FOUND_PY" ]; then
  if [ -n "$CFG_DIR" ]; then
    mkdir -p "$CFG_DIR" 2>/dev/null || :
    printf '%s\n' "$FOUND_PY" > "$CFG_FILE" 2>/dev/null || :
  fi
  "$FOUND_PY" -B "$GUARD"
  if [ "$?" -ne 0 ]; then
    emit_exec_fail_deny
  fi
  exit 0
fi

# Step D: Unconditional fail-closed missing-Python exit
emit_missing_deny
exit 0
