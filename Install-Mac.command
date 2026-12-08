#!/usr/bin/env bash
set -euo pipefail

PLUGIN_NAME="universal-bughunt"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SRC_DIR="$SCRIPT_DIR/$PLUGIN_NAME"
TARGET_BASE="$HOME/.gemini/config/plugins"
UNINSTALL=0
INTERACTIVE=0

if [[ $# -eq 0 && -t 1 ]]; then
  INTERACTIVE=1
fi

pause_if_interactive() {
  if [[ "$INTERACTIVE" -eq 1 ]]; then
    echo ""
    read -n 1 -s -r -p "Press any key to close this window..." || true
    echo ""
  fi
}

fail() {
  echo ""
  echo "ERROR: $1" >&2
  pause_if_interactive
  exit 1
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --workspace)
      shift
      [[ $# -eq 0 ]] && fail "--workspace requires a directory path."
      TARGET_BASE="$1/.agents/plugins"
      shift
      ;;
    --uninstall)
      UNINSTALL=1
      shift
      ;;
    -h|--help)
      echo "Usage: bash Install-Mac.command [--workspace /path/to/repo] [--uninstall]"
      exit 0
      ;;
    *)
      fail "Unknown option: $1"
      ;;
  esac
done

DEST_DIR="$TARGET_BASE/$PLUGIN_NAME"

if [[ "$UNINSTALL" -eq 1 ]]; then
  if [[ -d "$DEST_DIR" ]]; then
    rm -rf "$DEST_DIR"
    echo "Removed $DEST_DIR"
  else
    echo "Nothing to remove at $DEST_DIR"
  fi
  pause_if_interactive
  exit 0
fi

echo "====================================================================="
echo "  Installing Universal Bug Hunter, Quota Governor & Router (v2.6.0)"
echo "====================================================================="
echo ""

[[ -f "$SRC_DIR/plugin.json" ]] || fail "Could not find $SRC_DIR/plugin.json. Make sure you extracted the entire ZIP archive first."

PYTHON_CMD=""
for candidate in python3 python /opt/homebrew/bin/python3 /usr/local/bin/python3; do
  if command -v "$candidate" >/dev/null 2>&1; then
    if "$candidate" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 9) else 1)' >/dev/null 2>&1; then
      PYTHON_CMD="$("$candidate" -c 'import sys; print(sys.executable)')"
      break
    fi
  fi
done

[[ -n "$PYTHON_CMD" ]] || fail "Python 3.9+ was not found. Install it from https://www.python.org/downloads/macos/ (or run 'brew install python') and double-click this installer again."

mkdir -p "$TARGET_BASE"
rm -rf "$DEST_DIR"
cp -R "$SRC_DIR" "$DEST_DIR"
chmod +x \
  "$DEST_DIR/scripts/ubh_hooks.py" \
  "$DEST_DIR/scripts/ubh_triage.py" \
  "$DEST_DIR/scripts/ubh_router.py" \
  "$DEST_DIR/scripts/ubh_dispatcher.py" \
  "$DEST_DIR/scripts/ubh_mcp_server.py"

"$PYTHON_CMD" - "$DEST_DIR" "$PYTHON_CMD" <<'PY2'
import json
import sys
from pathlib import Path

dest_dir = Path(sys.argv[1])
py_exe = sys.argv[2]
quoted_py = f'"{py_exe}"' if " " in py_exe else py_exe

hooks_path = dest_dir / "hooks.json"
if hooks_path.is_file():
    data = json.loads(hooks_path.read_text(encoding="utf-8"))

    def patch_hooks(obj):
        if isinstance(obj, dict):
            cmd = obj.get("command")
            if isinstance(cmd, str) and cmd.startswith("python3 ./scripts/"):
                obj["command"] = cmd.replace("python3 ./scripts/", f"{quoted_py} ./scripts/", 1)
            for v in obj.values():
                patch_hooks(v)
        elif isinstance(obj, list):
            for item in obj:
                patch_hooks(item)

    patch_hooks(data)
    hooks_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

mcp_path = dest_dir / "mcp_config.json"
if mcp_path.is_file():
    mcp_data = json.loads(mcp_path.read_text(encoding="utf-8"))
    servers = mcp_data.get("mcpServers", {})
    if isinstance(servers, dict):
        for srv in servers.values():
            if isinstance(srv, dict) and srv.get("command") in ("python3", "python"):
                srv["command"] = py_exe
    mcp_path.write_text(json.dumps(mcp_data, indent=2) + "\n", encoding="utf-8")
PY2

TMP_HOME="$(mktemp -d)"
SMOKE_OUT="$(printf '{"toolCall":{"name":"read_file","args":{"Path":"README.md"}}}' | HOME="$TMP_HOME" "$PYTHON_CMD" "$DEST_DIR/scripts/ubh_hooks.py" pre_tool)" || true
STOP_OUT="$(printf '{"conversationId":"smoke","executionNum":0}' | HOME="$TMP_HOME" "$PYTHON_CMD" "$DEST_DIR/scripts/ubh_hooks.py" stop)" || true
STATUS_OUT="$(HOME="$TMP_HOME" "$PYTHON_CMD" "$DEST_DIR/scripts/ubh_hooks.py" status)" || true
MCP_OUT="$(printf '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}\n{"jsonrpc":"2.0","id":2,"method":"tools/list","params":{}}\n' | HOME="$TMP_HOME" UBH_PLUGIN_ROOT="$DEST_DIR" "$PYTHON_CMD" "$DEST_DIR/scripts/ubh_mcp_server.py")" || true
rm -rf "$TMP_HOME"

[[ "$SMOKE_OUT" == *'"decision"'* ]] || fail "Hook pre_tool self-test failed: $SMOKE_OUT"
[[ "$STOP_OUT" == '{}' ]] || fail "Hook stop self-test failed: $STOP_OUT"
[[ "$STATUS_OUT" == *'Model Router'* ]] || fail "Hook status self-test failed: $STATUS_OUT"
[[ "$MCP_OUT" == *'"ubh_plan_route"'* ]] || fail "MCP server smoke test failed: $MCP_OUT"

if command -v agy >/dev/null 2>&1; then
  agy plugin validate --strict "$DEST_DIR" || echo "Warning: 'agy plugin validate --strict' reported a notice above."
fi

echo "SUCCESS! Installed to:"
echo "  $DEST_DIR"
echo "Configured Python:"
echo "  $PYTHON_CMD"
echo ""
"$PYTHON_CMD" "$DEST_DIR/scripts/ubh_hooks.py" status || true
echo ""
echo "Next step: Restart Google Antigravity, then check Customizations -> Installed."
pause_if_interactive
