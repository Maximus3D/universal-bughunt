#!/usr/bin/env python3
"""Universal Antigravity hook: quota saver, context/output cap, test lock, lint, Stop gate, compactor/handoff & verifiable savings telemetry."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

try:
    import tomllib
except ImportError:
    tomllib = None

STATE_DIR = Path.home() / ".gemini"
LEDGER_PATH = STATE_DIR / "ubh_quota_ledger.json"
SESSION_PATH = STATE_DIR / "ubh_session.json"
SAVINGS_PATH = STATE_DIR / "ubh_savings_ledger.json"
ROUTER_STATE_PATH = STATE_DIR / "ubh_router_state.json"
HANDOFF_ARCHIVE_DIR = STATE_DIR / "ubh_handoff_archive"
DEBUG_LOG = STATE_DIR / "ubh_hook_debug.log"

HANDOFF_FILENAME = ".ubh-handoff.md"
HANDOFF_MAX_AGE_S = int(os.environ.get("UBH_HANDOFF_MAX_AGE_S", "86400"))
HANDOFF_MAX_CHARS = int(os.environ.get("UBH_HANDOFF_MAX_CHARS", "4000"))

MAX_SESSION_CALLS = int(os.environ.get("UBH_MAX_SESSION_CALLS", "80"))
SESSION_WARN_STEP = int(os.environ.get("UBH_SESSION_WARN_STEP", "40"))
MAX_SESSION_ALERTS_PER_THREAD = 2
SOFT_5H_UNITS = float(os.environ.get("UBH_SOFT_5H_UNITS", "60.0"))
SOFT_WEEKLY_UNITS = float(os.environ.get("UBH_SOFT_WEEKLY_UNITS", "220.0"))
HARD_SESSION_CALLS = int(os.environ.get("UBH_HARD_SESSION_CALLS", "0"))
HARD_5H_UNITS = float(os.environ.get("UBH_HARD_5H_UNITS", "0"))
HARD_WEEKLY_UNITS = float(os.environ.get("UBH_HARD_WEEKLY_UNITS", "0"))
MAX_FULL_READ_BYTES = int(os.environ.get("UBH_MAX_FULL_READ_BYTES", "18000"))
MAX_VIEW_LINES = int(os.environ.get("UBH_MAX_VIEW_LINES", "220"))
MAX_ATTRIBUTED_FILE_BYTES = 500_000

COMPACT_WARN_CHARS = int(os.environ.get("UBH_COMPACT_WARN_CHARS", "180000"))
COMPACT_WARN_INV = int(os.environ.get("UBH_COMPACT_WARN_INV", "35"))
HANDOFF_WARN_CHARS = int(os.environ.get("UBH_HANDOFF_WARN_CHARS", "320000"))
HANDOFF_WARN_INV = int(os.environ.get("UBH_HANDOFF_WARN_INV", "60"))
HOT_TRIGGER_CHARS = int(os.environ.get("UBH_HOT_TRIGGER_CHARS", "220000"))
HOT_TRIGGER_INV = int(os.environ.get("UBH_HOT_TRIGGER_INV", "45"))
HOT_TRIGGER_BURST = int(os.environ.get("UBH_HOT_TRIGGER_BURST", "2"))
_RAW_HOT_ACTION = os.environ.get("UBH_HOT_TRIGGER_ACTION", "force_ask").strip().lower()
HOT_TRIGGER_ACTION = _RAW_HOT_ACTION if _RAW_HOT_ACTION in ("force_ask", "ask", "deny") else "force_ask"
OVERWRITE_NOISY = os.environ.get("UBH_OVERWRITE_NOISY", "0") == "1"
STOP_GATE_ENABLED = os.environ.get("UBH_STOP_GATE", "1") != "0"
OS_NOTIFY_ENABLED = os.environ.get("UBH_OS_NOTIFY", "0") == "1"

ROUTER_MCP_BARE_TOOLS = (
    "ubh_plan_route",
    "ubh_record_choice",
    "ubh_dispatch_routed",
    "ubh_get_router_status",
)
ROUTER_MCP_NAMESPACE_TOKENS = (
    "ubh-router",
    "ubh_router",
    "universal-bughunt",
    "universal_bughunt",
)

EST_CHARS_PER_INV = 4000
DUP_WINDOW_S = 90.0
DEFAULT_WARN_COOLDOWN_S = 1800.0
THREAD_TTL_S = 7 * 86400.0

WRITE_TOOLS = {
    "write_file", "edit_file", "write_to_file",
    "replace_file_content", "multi_replace_file_content",
}
DELETE_TOOLS = {"delete_file"}
TEST_PROTECTED_TOOLS = WRITE_TOOLS | DELETE_TOOLS
READ_TOOLS = {"read_file", "view_file"}

IGNORED_DIRS = (
    "/target/", "/node_modules/", "/.git/", "/dist/", "/build/",
    "/.venv/", "/venv/", "/__pycache__/", "/.next/", "/.cargo/",
    "/.gradle/", "/.cxx/",
)
BINARY_EXTS = {
    ".fgcache", ".blend", ".blend1", ".dylib", ".dll", ".so", ".a", ".rlib",
    ".zip", ".tar", ".gz", ".png", ".jpg", ".jpeg", ".webp", ".mp4", ".wav",
    ".pdf", ".pyc", ".wasm", ".bin", ".exe", ".lock",
    ".apk", ".aab", ".dex", ".jar", ".aar", ".keystore", ".jks",
}
TEXT_EXTS = {
    ".py", ".rs", ".js", ".ts", ".tsx", ".jsx", ".mjs", ".cjs", ".go", ".c",
    ".cpp", ".h", ".kt", ".kts", ".java", ".xml", ".gradle", ".wgsl", ".sh",
    ".json", ".toml", ".yaml", ".yml", ".md",
}
CONFLICT_RE = re.compile(r"^(<<<<<<< |=======$|>>>>>>> )", re.M)
TEST_FILE_RE = re.compile(
    r"(^|/)(tests?|androidTests?|__tests__|spec|proptest-regressions)(/|$)"
    r"|(^|/)(test_[^/]+\.py|[^/]+_test\.(py|go|rs)|[^/]+Test\.(kt|java)|[^/]+\.(test|spec)\.[jt]sx?|.*bug_hunter\.py)$",
    re.IGNORECASE,
)
RULE_SKILL_FILE_RE = re.compile(
    r"(^|/)(SKILL\.md|AGENTS\.md|CLAUDE\.md|GEMINI\.md|hooks\.json|plugin\.json)$"
    r"|(^|/)(\.gemini|\.antigravity|rules|skills)/",
    re.IGNORECASE,
)
HOT_GIT_CMD_RE = re.compile(
    r"(?:^|[;&|\n]\s*)"
    r"(?:git\s+(?:(?:-[Cc]\s+\S+|-[A-Za-z]+|--[a-z-]+(?:=\S+)?)\s+)*(?:commit|push|merge|rebase|cherry-pick)\b"
    r"|gh\s+pr\s+create\b)",
    re.IGNORECASE,
)
MCP_CMD_RE = re.compile(r"\bT3_ACP_MCP_CALL\b", re.IGNORECASE)
SHELL_COMPLEX_TOKENS = ("|", "&", ";", ">", "<", "\n", "\r", "`", "$(")
NOISY_CMD_PATTERNS = (
    (
        re.compile(r"^\s*git\s+(diff|log|show)\b", re.IGNORECASE),
        re.compile(r"(--stat|--name-only|-n\s*\d+|-\d+|\|\s*(head|tail|select-object\s+-(?:first|last)))", re.IGNORECASE),
    ),
    (
        re.compile(r"^\s*(cargo\s+(test|check|clippy|build)|pytest|npm\s+test|pnpm\s+test|go\s+test|(?:\.[\\/])?gradlew?(?:\.bat)?\s+\S+)\b", re.IGNORECASE),
        re.compile(r"(\|\s*(head|tail|select-object\s+-(?:first|last))|-q\b|--quiet\b|--maxfail|--message-format=short|>\s*\S+)", re.IGNORECASE),
    ),
    (
        re.compile(r"^\s*(cat|type|get-content)\s+", re.IGNORECASE),
        re.compile(r"(\|\s*(head|tail|wc|rg|grep|select-object\s+-(?:first|last)|findstr)|-(?:head|tail|totalcount)\b)", re.IGNORECASE),
    ),
)
EXTERN_C_RE = re.compile(r'\bextern\s+"C(?:-unwind)?"')
FFI_UNSAFE_PANIC_RE = re.compile(r"\.(unwrap|expect)\s*\(|panic!\s*\(")


def emit_json(payload: dict) -> None:
    sys.stdout.write(json.dumps(payload) + "\n")
    sys.exit(0)


def emit_decision(decision: str, reason: str = "") -> None:
    out = {"decision": decision}
    if reason:
        out["reason"] = reason
    emit_json(out)


def log_debug(msg: str) -> None:
    if os.environ.get("UBH_DEBUG") != "1":
        return
    try:
        DEBUG_LOG.parent.mkdir(parents=True, exist_ok=True)
        with DEBUG_LOG.open("a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%H:%M:%S')} {msg}\n")
    except Exception:
        pass


def _notify_os(title: str, message: str, force: bool = False) -> None:
    if not OS_NOTIFY_ENABLED and not force:
        return
    try:
        if sys.platform == "darwin":
            osa = shutil.which("osascript")
            if osa:
                script = "on run argv\ndisplay notification (item 2 of argv) with title (item 1 of argv)\nend run"
                subprocess.Popen(
                    [osa, "-e", script, title, message],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
        elif os.name == "nt":
            pwsh = shutil.which("powershell") or shutil.which("pwsh")
            if pwsh:
                ps_cmd = (
                    "Add-Type -AssemblyName System.Windows.Forms; "
                    "$n = New-Object System.Windows.Forms.NotifyIcon; "
                    "$n.Icon = [System.Drawing.SystemIcons]::Information; "
                    "$n.Visible = $true; "
                    "$n.ShowBalloonTip(6000, $env:UBH_N_TITLE, $env:UBH_N_MSG, [System.Windows.Forms.ToolTipIcon]::Info); "
                    "Start-Sleep -Seconds 7; $n.Dispose()"
                )
                env = os.environ.copy()
                env["UBH_N_TITLE"] = title
                env["UBH_N_MSG"] = message
                creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                subprocess.Popen(
                    [pwsh, "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-Command", ps_cmd],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    env=env,
                    creationflags=creationflags,
                )
        else:
            ns = shutil.which("notify-send")
            if ns:
                subprocess.Popen(
                    [ns, title, message],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
    except Exception:
        pass


def _atomic_write_json(path: Path, payload: object) -> None:
    tmp: Path | None = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{os.getpid()}.{time.time_ns()}.tmp")
        tmp.write_text(json.dumps(payload), encoding="utf-8")
        os.replace(tmp, path)
    except Exception:
        if tmp is not None:
            try:
                tmp.unlink(missing_ok=True)
            except Exception:
                pass


def load_savings(now: float) -> list[dict]:
    if not SAVINGS_PATH.is_file():
        return []
    try:
        raw = json.loads(SAVINGS_PATH.read_text(encoding="utf-8"))
        return [e for e in raw if isinstance(e, dict) and now - float(e.get("ts", 0)) <= 7 * 86400]
    except Exception:
        return []


def _record_saving(kind: str, n_bytes: int = 0, detail: str = "") -> None:
    now = time.time()
    entries = load_savings(now)
    entries.append({
        "ts": now,
        "kind": kind,
        "bytes": int(max(0, n_bytes)),
        "detail": detail[:90],
    })
    _atomic_write_json(SAVINGS_PATH, entries[-2500:])


def _measure_read_bytes(p: Path, s_line: int | None, e_line: int | None, excess_only: bool = False) -> int:
    try:
        if not p.is_file():
            return 0
        size = p.stat().st_size
    except OSError:
        return 0
    if s_line is None or e_line is None:
        return min(size, MAX_ATTRIBUTED_FILE_BYTES)
    if size > 2_000_000:
        return 0
    try:
        with p.open("rb") as f:
            lines = f.readlines()
    except OSError:
        return 0
    start_idx = max(0, s_line - 1)
    end_idx = max(start_idx, e_line)
    selected = lines[start_idx:end_idx]
    if excess_only:
        selected = selected[MAX_VIEW_LINES:]
    return min(sum(len(ln) for ln in selected), MAX_ATTRIBUTED_FILE_BYTES)


def _fmt_count(n: int) -> str:
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 1_000:
        return f"{n / 1_000:.1f}K"
    return str(n)


def _bar(used: float, limit: float, width: int = 12) -> str:
    if limit <= 0:
        return "-" * width
    ratio = max(0.0, min(1.0, used / limit))
    filled = int(round(ratio * width))
    return "#" * filled + "-" * (width - filled)


def extract_conversation_id(data: dict) -> str:
    for key in ("conversationId", "conversation_id", "sessionId", "session_id", "threadId", "thread_id"):
        val = data.get(key)
        if val:
            return str(val)
    for container_key, id_keys in (
        ("session", ("id", "sessionId", "session_id")),
        ("conversation", ("id", "conversationId", "conversation_id")),
        ("metadata", ("conversationId", "conversation_id", "sessionId", "session_id", "threadId", "thread_id")),
    ):
        nested = data.get(container_key)
        if isinstance(nested, dict):
            for k in id_keys:
                val = nested.get(k)
                if val:
                    return str(val)
    cwd = extract_workspace_cwd(data) or "global"
    cwd_hash = hashlib.sha1(cwd.encode("utf-8", errors="replace")).hexdigest()[:8]
    bucket = int(time.time() // 7200)
    return f"anon:{cwd_hash}:{bucket}"


def extract_workspace_cwd(data: dict) -> str:
    for key in ("cwd", "workspacePath", "workspace_path", "workingDirectory", "working_directory"):
        val = data.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def extract_transcript_bytes(data: dict) -> int:
    for key in ("transcriptPath", "transcript_path"):
        val = data.get(key)
        if isinstance(val, str) and val.strip():
            try:
                p = Path(val)
                if p.is_file():
                    return p.stat().st_size
            except OSError:
                pass
    return 0


def extract_tool_info(data: dict) -> tuple[str, dict]:
    tool_call = data.get("toolCall")
    if isinstance(tool_call, dict):
        tool = str(tool_call.get("name") or "")
        args = tool_call.get("args") or {}
    else:
        tool = str(data.get("toolName") or data.get("tool") or "")
        args = data.get("toolInput") or data.get("toolArgs") or data.get("arguments") or {}
    return tool, args if isinstance(args, dict) else {}


def extract_path(args: dict) -> str:
    for key in (
        "Path", "TargetFile", "AbsolutePath", "DirectoryPath", "SearchDirectory",
        "FilePath", "targetFile", "target_file", "filePath", "file_path",
        "directoryPath", "directory_path", "path",
    ):
        val = args.get(key)
        if val:
            return str(val).replace("\\", "/")
    return ""


def _parse_int(val: object) -> int | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        return int(val)
    except (TypeError, ValueError):
        return None


def extract_line_window(args: dict) -> tuple[int | None, int | None, int | None]:
    for s_key, e_key in (
        ("StartLine", "EndLine"), ("startLine", "endLine"),
        ("start_line", "end_line"), ("line_start", "line_end"), ("lineStart", "lineEnd"),
    ):
        s_val = _parse_int(args.get(s_key))
        e_val = _parse_int(args.get(e_key))
        if s_val is not None and e_val is not None:
            return s_val, e_val, max(1, e_val - s_val + 1)

    offset = None
    for o_key in ("offset", "Offset", "start_offset", "startOffset", "StartLine", "startLine", "start_line"):
        offset = _parse_int(args.get(o_key))
        if offset is not None:
            break

    limit = None
    for l_key in ("limit", "Limit", "line_count", "lineCount", "max_lines", "maxLines", "num_lines", "numLines"):
        limit = _parse_int(args.get(l_key))
        if limit is not None:
            break

    if limit is not None:
        start = offset if offset is not None else 1
        end = start + max(1, limit) - 1
        return start, end, max(1, limit)

    return None, None, None


def _build_capped_command(cmd: str) -> str | None:
    if any(tok in cmd for tok in SHELL_COMPLEX_TOKENS):
        return None
    suffix = " | Select-Object -Last 50" if os.name == "nt" else " | tail -n 50"
    return f"{cmd}{suffix}"


def strip_rust_line_comment(line: str) -> str:
    in_str = False
    escaped = False
    for idx, ch in enumerate(line):
        if escaped:
            escaped = False
            continue
        if ch == "\\" and in_str:
            escaped = True
            continue
        if ch == '"':
            in_str = not in_str
            continue
        if not in_str and ch == "/" and idx + 1 < len(line) and line[idx + 1] == "/":
            return line[:idx]
    return line


def find_rs_ffi_panic(txt: str, filename: str) -> str:
    if not EXTERN_C_RE.search(txt):
        return ""
    in_ffi = False
    saw_brace = False
    depth = 0
    for idx, raw_ln in enumerate(txt.splitlines(), 1):
        code = strip_rust_line_comment(raw_ln)
        if not in_ffi:
            if EXTERN_C_RE.search(code):
                in_ffi = True
                saw_brace = False
                depth = 0
            else:
                continue
        if "{" in code:
            saw_brace = True
        depth += code.count("{") - code.count("}")
        if saw_brace and FFI_UNSAFE_PANIC_RE.search(code):
            return f'{filename}:{idx}: panic/unwrap inside extern "C" block'
        if saw_brace and depth <= 0:
            in_ffi = False
            saw_brace = False
            depth = 0
        elif not saw_brace and ";" in code:
            in_ffi = False
            depth = 0
    return ""


def _lint_single_file(p: Path, check_conflicts: bool = False) -> str:
    if not p.is_file():
        return ""
    ext = p.suffix.lower()
    try:
        if check_conflicts and ext in TEXT_EXTS and p.stat().st_size <= 400_000:
            if CONFLICT_RE.search(p.read_text(encoding="utf-8", errors="ignore")):
                return f"{p.name}: unresolved Git merge conflict markers"
        if ext == ".py":
            proc = subprocess.run(
                [sys.executable, "-m", "py_compile", str(p)],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=8,
            )
            if proc.returncode != 0:
                lines = [ln for ln in proc.stdout.strip().splitlines() if ln.strip()]
                return (lines[-1] if lines else f"{p.name}: syntax error")[:220]
        elif ext == ".json":
            json.loads(p.read_text(encoding="utf-8"))
        elif ext == ".toml" and tomllib is not None:
            tomllib.loads(p.read_text(encoding="utf-8"))
        elif ext in (".js", ".mjs", ".cjs"):
            node_bin = shutil.which("node")
            if node_bin:
                proc = subprocess.run(
                    [node_bin, "--check", str(p)],
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=6,
                )
                if proc.returncode != 0:
                    return " | ".join(proc.stdout.strip().splitlines()[:3])[:220]
        elif ext == ".rs":
            txt = p.read_text(encoding="utf-8", errors="replace")
            return find_rs_ffi_panic(txt, p.name)
    except FileNotFoundError:
        return ""
    except Exception as exc:
        return f"{p.name}: {exc}"[:220]
    return ""


def model_pool_and_weight(name: str, effort: str = "") -> tuple[str, float]:
    m = (name or "").lower()
    e = (effort or "").strip().lower()
    if not e:
        if "xhigh" in m or "extra" in m:
            e = "xhigh"
        elif re.search(r"(?:^|[\s:(\-_/])high(?:$|[\s:)\-_/])", m):
            e = "high"
        elif re.search(r"(?:^|[\s:(\-_/])med(?:ium)?(?:$|[\s:)\-_/])", m):
            e = "medium"
        elif re.search(r"(?:^|[\s:(\-_/])low(?:$|[\s:)\-_/])", m):
            e = "low"
    if "claude" in m or "gpt" in m or "sonnet" in m or "opus" in m:
        return "claude_gpt", (3.0 if "opus" in m else 1.5)
    if "carbon" in m:
        return "gemini", (4.50 if e == "xhigh" else 3.50)
    if "argon" in m:
        return "gemini", 2.50
    if "neon" in m:
        if e == "xhigh":
            return "gemini", 2.20
        if e == "medium":
            return "gemini", 1.20
        return "gemini", 1.60
    if "hydrogen" in m or "flash" in m:
        return "gemini", (0.40 if e == "low" else 0.55)
    return "gemini", 1.2


def _load_session_state(now: float) -> dict:
    state = {"calls": [], "warns": {}, "threads": {}}
    if not SESSION_PATH.is_file():
        return state
    try:
        raw = json.loads(SESSION_PATH.read_text(encoding="utf-8"))
    except Exception:
        return state

    if isinstance(raw, list):
        calls, warns, threads = raw, {}, {}
    elif isinstance(raw, dict):
        calls = raw.get("calls") if isinstance(raw.get("calls"), list) else []
        warns = raw.get("warns") if isinstance(raw.get("warns"), dict) else {}
        threads = raw.get("threads") if isinstance(raw.get("threads"), dict) else {}
    else:
        return state

    state["calls"] = [
        x for x in calls
        if isinstance(x, dict) and now - float(x.get("ts", 0)) <= DUP_WINDOW_S
    ][-40:]
    state["warns"] = {
        k: float(v) for k, v in warns.items()
        if isinstance(k, str) and isinstance(v, (int, float)) and now - float(v) <= 7 * 86400
    }
    valid_threads = [
        (k, v) for k, v in threads.items()
        if isinstance(k, str) and isinstance(v, dict) and now - float(v.get("ts", 0)) <= THREAD_TTL_S
    ]
    valid_threads.sort(key=lambda kv: float(kv[1].get("ts", 0)))
    state["threads"] = dict(valid_threads[-200:])
    return state


def _save_session_state(state: dict) -> None:
    _atomic_write_json(SESSION_PATH, state)


def _touch_thread(state: dict, conv_id: str, now: float, cwd: str = "") -> dict:
    t = state["threads"].get(conv_id)
    if not isinstance(t, dict):
        t = {
            "ts": now,
            "inv": 0,
            "io_chars": 0,
            "peak_payload": 0,
            "transcript_bytes": 0,
            "peak_chars": 0,
            "hot": 0,
            "hot_warned": False,
            "dirty": [],
            "stop_retries": 0,
            "cwd": "",
            "handed_off": False,
        }
        state["threads"][conv_id] = t
    t["ts"] = now
    if cwd:
        t["cwd"] = str(Path(cwd)).replace("\\", "/")
    if not isinstance(t.get("dirty"), list):
        t["dirty"] = []
    return t


def _estimate_thread_chars(t: dict) -> int:
    t_bytes = int(t.get("transcript_bytes", 0))
    if t_bytes > 0:
        return int(t_bytes * 0.45)
    return max(
        int(t.get("io_chars", 0)),
        int(t.get("peak_payload", 0)),
        int(t.get("inv", 0)) * EST_CHARS_PER_INV,
    )


def _update_thread_peak(t: dict) -> int:
    est = _estimate_thread_chars(t)
    if est > int(t.get("peak_chars", 0)):
        t["peak_chars"] = est
    return est


def _record_thread_io(
    conv_id: str,
    delta_chars: int = 0,
    payload_chars: int = 0,
    transcript_bytes: int = 0,
    dirty_path: str = "",
    cwd: str = "",
) -> None:
    if delta_chars <= 0 and payload_chars <= 0 and transcript_bytes <= 0 and not dirty_path and not cwd:
        return
    now = time.time()
    state = _load_session_state(now)
    t = _touch_thread(state, conv_id, now, cwd=cwd)
    if delta_chars > 0:
        t["io_chars"] = int(t.get("io_chars", 0)) + int(delta_chars)
    if payload_chars > int(t.get("peak_payload", 0)):
        t["peak_payload"] = int(payload_chars)
    if transcript_bytes > 0:
        t["transcript_bytes"] = int(transcript_bytes)
    _update_thread_peak(t)
    if dirty_path and Path(dirty_path).name != HANDOFF_FILENAME:
        dirty = [p for p in t["dirty"] if isinstance(p, str) and p != dirty_path]
        dirty.append(dirty_path)
        t["dirty"] = dirty[-30:]
        t["stop_retries"] = 0
    _save_session_state(state)


def _is_router_mcp_tool(tool: str, args: dict) -> bool:
    t_low = (tool or "").lower()
    if any(b in t_low for b in ROUTER_MCP_BARE_TOOLS):
        return True
    if any(tok in t_low for tok in ROUTER_MCP_NAMESPACE_TOKENS):
        return True
    if t_low == "call_mcp_tool" and isinstance(args, dict):
        for k in ("ServerName", "serverName", "server", "ToolName", "toolName", "tool", "name"):
            v = args.get(k)
            if isinstance(v, str):
                v_low = v.lower()
                if any(b in v_low for b in ROUTER_MCP_BARE_TOOLS) or any(tok in v_low for tok in ROUTER_MCP_NAMESPACE_TOKENS):
                    return True
    return False


def _gate_hot_trigger(conv_id: str, label: str, detail: str, transcript_bytes: int = 0, cwd: str = "") -> str:
    now = time.time()
    state = _load_session_state(now)
    t = _touch_thread(state, conv_id, now, cwd=cwd)
    if transcript_bytes > 0:
        t["transcript_bytes"] = int(transcript_bytes)
    est = _update_thread_peak(t)
    inv = int(t.get("inv", 0))
    prior_hot = int(t.get("hot", 0))
    t["hot"] = prior_hot + 1

    if os.environ.get("UBH_ALLOW_HOT_TRIGGERS") == "1" or bool(t.get("hot_warned")):
        _save_session_state(state)
        return ""

    if est >= HOT_TRIGGER_CHARS or inv >= HOT_TRIGGER_INV:
        t["hot_warned"] = True
        _save_session_state(state)
        unit = "est. transcript chars" if int(t.get("transcript_bytes", 0)) > 0 else "est. chars"
        return (
            f"Quota Governor ({label}): triggers full-thread safety review in a heavy thread "
            f"(~{est // 1000}K {unit}, inv #{inv}). "
            f"Run /compact, run /handoff + start a fresh chat, or run `{detail}` manually—or approve to proceed."
        )
    _save_session_state(state)
    return ""


def _check_duplicate_call(conv_id: str, sig: str, kind: str, norm_path: str = "") -> bool:
    now = time.time()
    state = _load_session_state(now)
    conv_calls = [x for x in state["calls"] if x.get("conv", "default") == conv_id]
    is_dup = any(x.get("sig") == sig for x in conv_calls[-6:])
    if not is_dup:
        state["calls"].append({"ts": now, "conv": conv_id, "kind": kind, "path": norm_path, "sig": sig})
        state["calls"] = state["calls"][-40:]
        _save_session_state(state)
    return is_dup


def _invalidate_after_write(conv_id: str, norm_path: str) -> None:
    now = time.time()
    state = _load_session_state(now)
    before = len(state["calls"])
    state["calls"] = [
        x for x in state["calls"]
        if not (
            x.get("conv", "default") == conv_id
            and (
                x.get("kind") == "cmd"
                or (x.get("kind") == "view" and norm_path and x.get("path") == norm_path)
            )
        )
    ]
    if len(state["calls"]) != before:
        _save_session_state(state)


def _should_emit_warning(conv_id: str, warn_key: str, now: float, also_mark: tuple[str, ...] = ()) -> bool:
    state = _load_session_state(now)
    full_key = f"{conv_id}:{warn_key}"
    prev_ts = state["warns"].get(full_key)
    if prev_ts is not None:
        if conv_id != "default":
            return False
        if now - prev_ts < DEFAULT_WARN_COOLDOWN_S:
            return False
    state["warns"][full_key] = now
    for extra in also_mark:
        state["warns"][f"{conv_id}:{extra}"] = now
    _save_session_state(state)
    return True


def _summarize_window(savings: list[dict], threads: dict, now: float, window_s: float) -> dict:
    w_events = [e for e in savings if now - float(e.get("ts", 0)) <= window_s]
    blocks = sum(1 for e in w_events if str(e.get("kind", "")).startswith("block_") or e.get("kind") == "cap_noisy_cmd")
    handoffs = sum(1 for e in w_events if e.get("kind") == "handoff_reset")
    triages = sum(1 for e in w_events if e.get("kind") == "local_triage")
    block_bytes = sum(int(e.get("bytes", 0)) for e in w_events if str(e.get("kind", "")).startswith("block_"))
    shed_bytes = sum(int(e.get("bytes", 0)) for e in w_events if e.get("kind") == "handoff_reset")
    peaks = [
        max(int(t.get("peak_chars", 0)), _estimate_thread_chars(t))
        for t in threads.values()
        if isinstance(t, dict) and now - float(t.get("ts", 0)) <= window_s
    ]
    peaks = [p for p in peaks if p > 0]
    avg_peak = (sum(peaks) // len(peaks)) if peaks else 0
    return {
        "blocks": blocks,
        "handoffs": handoffs,
        "triages": triages,
        "block_bytes": block_bytes,
        "shed_bytes": shed_bytes,
        "min_tokens": (block_bytes + shed_bytes) // 4,
        "avg_peak": avg_peak,
    }


def handle_session_start(data: dict) -> None:
    cwd = extract_workspace_cwd(data)
    conv_id = extract_conversation_id(data)
    if not cwd:
        emit_json({})

    handoff_file = Path(cwd) / HANDOFF_FILENAME
    if not handoff_file.is_file():
        emit_json({})

    now = time.time()
    try:
        st = handoff_file.stat()
        if HANDOFF_MAX_AGE_S > 0 and now - st.st_mtime > HANDOFF_MAX_AGE_S:
            emit_json({})
        content = handoff_file.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        emit_json({})

    if not content:
        emit_json({})

    truncated = content[:HANDOFF_MAX_CHARS]
    if len(content) > HANDOFF_MAX_CHARS:
        truncated += "\n...(truncated to cap Turn-1 token cost)"

    # Measure verifiable context bytes shed from the prior thread in this workspace
    state = _load_session_state(now)
    norm_cwd = str(Path(cwd)).replace("\\", "/")
    prior_candidates = [
        (cid, t) for cid, t in state["threads"].items()
        if cid != conv_id
        and isinstance(t, dict)
        and not t.get("handed_off")
        and now - float(t.get("ts", 0)) <= 6 * 3600
    ]
    same_cwd = [(cid, t) for cid, t in prior_candidates if t.get("cwd") == norm_cwd]
    pool_cands = same_cwd if same_cwd else [
        (cid, t) for cid, t in prior_candidates if _estimate_thread_chars(t) >= 20000
    ]
    shed_bytes = 0
    prev_est = 0
    if pool_cands:
        pool_cands.sort(key=lambda kv: float(kv[1].get("ts", 0)), reverse=True)
        _, prev_t = pool_cands[0]
        prev_est = max(int(prev_t.get("peak_chars", 0)), _estimate_thread_chars(prev_t))
        shed_bytes = max(0, prev_est - len(truncated))
        prev_t["handed_off"] = True
        _save_session_state(state)

    detail = (
        f"{Path(cwd).name}: {_fmt_count(prev_est)} -> {_fmt_count(len(truncated))}"
        if prev_est > 0
        else f"{Path(cwd).name}: {_fmt_count(len(truncated))} checkpoint"
    )
    _record_saving("handoff_reset", shed_bytes, detail)

    try:
        HANDOFF_ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
        slug = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(cwd).name or "workspace")[:40]
        archived = HANDOFF_ARCHIVE_DIR / f"{time.strftime('%Y%m%d-%H%M%S')}_{slug}.md"
        shutil.move(str(handoff_file), str(archived))
    except Exception:
        try:
            handoff_file.unlink(missing_ok=True)
        except Exception:
            pass

    shed_note = f" (-{_fmt_count(shed_bytes)} bytes shed)" if shed_bytes > 0 else ""
    sys_msg = (
        "Loaded compact handoff checkpoint from previous thread (archived out of workspace):\n\n"
        f"{truncated}\n\n"
        "Continue directly from 'Next Step' without re-reading already-summarized history."
    )
    emit_json({
        "injectSteps": [
            {
                "systemMessage": {
                    "systemMessage": sys_msg,
                    "metadata": {
                        "user_markdown": (
                            f"> **UBH Handoff Loaded:** Resumed from `{HANDOFF_FILENAME}` "
                            f"({len(truncated)} chars{shed_note}) and archived it cleanly."
                        )
                    },
                }
            }
        ]
    })


def handle_pre_tool(data: dict) -> None:
    tool, args = extract_tool_info(data)
    if not tool:
        emit_decision("allow")

    conv_id = extract_conversation_id(data)
    cwd = extract_workspace_cwd(data)
    norm_path = extract_path(args)
    t_bytes = extract_transcript_bytes(data)
    try:
        arg_chars = len(json.dumps(args, ensure_ascii=False))
    except Exception:
        arg_chars = 0
    _record_thread_io(conv_id, delta_chars=arg_chars, transcript_bytes=t_bytes, cwd=cwd)

    if tool in TEST_PROTECTED_TOOLS:
        unlocked = os.environ.get("UBH_ALLOW_TEST_EDITS") == "1" or os.environ.get("FG_ALLOW_TEST_EDITS") == "1"
        if not unlocked and norm_path and TEST_FILE_RE.search(norm_path):
            verb = "deletion of" if tool in DELETE_TOOLS else "edit to"
            emit_decision(
                "deny",
                f"Test lock: blocked {verb} '{norm_path}'. Fix production code, or set UBH_ALLOW_TEST_EDITS=1.",
            )
        if norm_path and RULE_SKILL_FILE_RE.search(norm_path):
            label = "rule/skill delete" if tool in DELETE_TOOLS else "rule/skill edit"
            reason = _gate_hot_trigger(conv_id, label, Path(norm_path).name, transcript_bytes=t_bytes, cwd=cwd)
            if reason:
                emit_decision(HOT_TRIGGER_ACTION, reason)
        if norm_path:
            _invalidate_after_write(conv_id, norm_path)

    if tool in ("list_dir", "find_by_name") and norm_path:
        padded = f"/{norm_path.strip('/')}/".lower()
        if any(d in padded for d in IGNORED_DIRS):
            _record_saving("block_dir_scan", 0, norm_path)
            emit_decision("deny", f"Quota guard: skip scanning build/vendor directory '{norm_path}'.")

    if tool in READ_TOOLS and norm_path:
        p = Path(norm_path)
        padded = f"/{norm_path.strip('/')}/".lower()
        if p.suffix.lower() in BINARY_EXTS or any(d in padded for d in IGNORED_DIRS):
            _record_saving("block_binary", 0, p.name)
            emit_decision("deny", f"Quota guard: skip binary/lock/build file '{p.name}'.")

        s_line, e_line, span = extract_line_window(args)
        if span is not None:
            if span > MAX_VIEW_LINES:
                saved_b = _measure_read_bytes(p, s_line, e_line, excess_only=True)
                _record_saving("block_wide_read", saved_b, f"{p.name} ({span}L > {MAX_VIEW_LINES}L)")
                emit_decision(
                    "deny",
                    f"Quota guard: requested {span} lines from '{p.name}'. "
                    f"Cap read ranges to <={MAX_VIEW_LINES} lines after grep/rg.",
                )
        elif p.is_file():
            try:
                size = p.stat().st_size
            except OSError:
                size = 0
            if size > MAX_FULL_READ_BYTES:
                saved_b = min(size, MAX_ATTRIBUTED_FILE_BYTES)
                _record_saving("block_large_read", saved_b, f"{p.name} ({size // 1024}KB)")
                emit_decision(
                    "deny",
                    f"Quota guard: '{p.name}' is {size // 1024} KB. "
                    f"Use grep first and read with StartLine/EndLine (<={MAX_VIEW_LINES} lines).",
                )

        sig = hashlib.sha1(f"view:{norm_path}:{s_line}:{e_line}".encode()).hexdigest()[:12]
        if _check_duplicate_call(conv_id, sig, kind="view", norm_path=norm_path):
            saved_b = _measure_read_bytes(p, s_line, e_line, excess_only=False)
            _record_saving("block_dup_read", saved_b, f"{p.name}:{s_line}-{e_line}")
            emit_decision("deny", f"Quota guard: already read '{p.name}' lines {s_line}-{e_line} recently. Reuse context.")

    if tool == "run_command":
        cmd_key = "CommandLine" if "CommandLine" in args else ("command" if "command" in args else "")
        cmd = str(args.get(cmd_key) or "").strip() if cmd_key else ""
        if cmd:
            for noisy_re, safe_re in NOISY_CMD_PATTERNS:
                if noisy_re.search(cmd) and not safe_re.search(cmd):
                    if OVERWRITE_NOISY:
                        capped = _build_capped_command(cmd)
                        if capped:
                            sig = hashlib.sha1(f"cmd:{capped}".encode()).hexdigest()[:12]
                            if _check_duplicate_call(conv_id, sig, kind="cmd"):
                                emit_decision("force_ask", f"Quota guard: repeating identical command `{capped[:70]}`. Continue?")
                            _record_saving("cap_noisy_cmd", 0, cmd[:60])
                            emit_json({
                                "decision": "allow",
                                "overwrite": {cmd_key: capped},
                                "reason": "Quota guard: auto-capped command output to last 50 lines.",
                            })
                    _record_saving("block_noisy_cmd", 0, cmd[:60])
                    emit_decision(
                        "deny",
                        "Quota guard: command can flood context with huge logs. "
                        "Add -q/--stat/-n or pipe through `| tail -n 50` (or `| Select-Object -Last 50` in PowerShell).",
                    )
            if HOT_GIT_CMD_RE.search(cmd):
                reason = _gate_hot_trigger(conv_id, "git/PR", cmd[:60], transcript_bytes=t_bytes, cwd=cwd)
                if reason:
                    emit_decision(HOT_TRIGGER_ACTION, reason)
            elif MCP_CMD_RE.search(cmd):
                reason = _gate_hot_trigger(conv_id, "MCP delegation", cmd[:60], transcript_bytes=t_bytes, cwd=cwd)
                if reason:
                    emit_decision(HOT_TRIGGER_ACTION, reason)
            sig = hashlib.sha1(f"cmd:{cmd}".encode()).hexdigest()[:12]
            if _check_duplicate_call(conv_id, sig, kind="cmd"):
                emit_decision("force_ask", f"Quota guard: repeating identical command `{cmd[:70]}`. Continue?")

    if _is_router_mcp_tool(tool, args):
        emit_decision("allow")

    if tool == "call_mcp_tool" or tool.startswith("mcp_"):
        reason = _gate_hot_trigger(conv_id, "MCP tool", tool, transcript_bytes=t_bytes, cwd=cwd)
        if reason:
            emit_decision(HOT_TRIGGER_ACTION, reason)

    emit_decision("allow")


def handle_post_tool(data: dict) -> None:
    _, args = extract_tool_info(data)
    conv_id = extract_conversation_id(data)
    cwd = extract_workspace_cwd(data)
    t_bytes = extract_transcript_bytes(data)
    target = extract_path(args)
    _record_thread_io(conv_id, transcript_bytes=t_bytes, dirty_path=target, cwd=cwd)
    if target:
        _invalidate_after_write(conv_id, target)
    if not target or Path(target).name == HANDOFF_FILENAME:
        emit_json({})

    err = _lint_single_file(Path(target), check_conflicts=False)
    if err:
        sys.stderr.write(f"Instant lint fail: {err}\n")
        log_debug(f"post_tool lint fail: {err}")
    emit_json({})


def handle_stop(data: dict) -> None:
    if not STOP_GATE_ENABLED:
        emit_json({})
    if data.get("stopHookActive") or (_parse_int(data.get("executionNum")) or 0) > 0:
        emit_json({})
    term_reason = str(data.get("terminationReason") or "").strip().lower()
    if term_reason and term_reason not in ("model_stop", "completed", "end_turn"):
        emit_json({})

    conv_id = extract_conversation_id(data)
    cwd = extract_workspace_cwd(data)
    now = time.time()
    state = _load_session_state(now)
    t = _touch_thread(state, conv_id, now, cwd=cwd)
    t_bytes = extract_transcript_bytes(data)
    if t_bytes > 0:
        t["transcript_bytes"] = t_bytes
    _update_thread_peak(t)

    dirty = [p for p in t.get("dirty", []) if isinstance(p, str)]
    retries = int(t.get("stop_retries", 0))
    if not dirty or retries >= 1:
        _save_session_state(state)
        emit_json({})

    errors: list[str] = []
    for raw_path in dirty[-20:]:
        err = _lint_single_file(Path(raw_path), check_conflicts=True)
        if err:
            errors.append(err)

    if errors:
        t["stop_retries"] = retries + 1
        _save_session_state(state)
        summary = "; ".join(errors[:5])
        emit_json({
            "decision": "continue",
            "reason": f"UBH Stop Gate (0 AI quota check): fix broken modified file(s) before stopping: {summary}",
        })

    t["dirty"] = []
    t["stop_retries"] = 0
    _save_session_state(state)
    emit_json({})


def load_ledger(now: float) -> list[dict]:
    if not LEDGER_PATH.is_file():
        return []
    try:
        raw = json.loads(LEDGER_PATH.read_text(encoding="utf-8"))
        return [e for e in raw if isinstance(e, dict) and now - float(e.get("ts", 0)) <= 7 * 86400]
    except Exception:
        return []


def _emit_terminate(msg: str) -> None:
    _notify_os("UBH Quota Hard Stop", msg[:140], force=True)
    emit_json({
        "injectSteps": [{"errorMessage": {"userMessage": msg}}],
        "terminationBehavior": "terminate",
    })


def handle_quota(mode: str, data: dict, raw_len: int) -> None:
    now = time.time()
    conv_id = extract_conversation_id(data)
    cwd = extract_workspace_cwd(data)
    model = str(data.get("modelName") or data.get("model") or "unknown")
    effort = str(data.get("effort") or data.get("thinkingEffort") or "")
    inv_num = _parse_int(data.get("invocationNum")) or 0
    t_bytes = extract_transcript_bytes(data)
    pool, w = model_pool_and_weight(model, effort=effort)
    entries = load_ledger(now)

    state = _load_session_state(now)
    t = _touch_thread(state, conv_id, now, cwd=cwd)
    if raw_len > int(t.get("peak_payload", 0)):
        t["peak_payload"] = raw_len
    if t_bytes > 0:
        t["transcript_bytes"] = t_bytes

    if mode == "post_inv":
        t["inv"] = max(int(t.get("inv", 0)) + 1, inv_num)
        _update_thread_peak(t)
        _save_session_state(state)
        entry: dict = {"ts": now, "model": model, "pool": pool, "w": w, "source": "interactive"}
        if effort:
            entry["effort"] = effort
        entries.append(entry)
        _atomic_write_json(LEDGER_PATH, entries[-2500:])
        emit_json({})

    if inv_num > int(t.get("inv", 0)):
        t["inv"] = inv_num
    est_chars = _update_thread_peak(t)
    _save_session_state(state)

    effective_inv = max(inv_num, int(t.get("inv", 0)))
    hot_count = int(t.get("hot", 0))
    unit = "transcript bytes" if int(t.get("transcript_bytes", 0)) > 0 else "est. chars"

    u5h = sum(
        float(e.get("w", 1.0)) for e in entries
        if e.get("pool", "gemini") == pool and now - float(e.get("ts", 0)) <= 5 * 3600
    )
    u7d = sum(float(e.get("w", 1.0)) for e in entries if e.get("pool", "gemini") == pool)
    other_pool = "Claude/GPT" if pool == "gemini" else "Gemini"

    if HARD_SESSION_CALLS > 0 and effective_inv >= HARD_SESSION_CALLS:
        _emit_terminate(
            f"Quota Governor HARD STOP: thread reached {effective_inv}/{HARD_SESSION_CALLS} calls ({model}). "
            "Run /handoff and start a fresh chat, or raise UBH_HARD_SESSION_CALLS."
        )
    if HARD_5H_UNITS > 0 and u5h >= HARD_5H_UNITS:
        _emit_terminate(
            f"Quota Governor HARD STOP [{pool}]: 5h usage {u5h:.1f}/{HARD_5H_UNITS:.0f} units. "
            f"Switch to the {other_pool} pool or raise UBH_HARD_5H_UNITS."
        )
    if HARD_WEEKLY_UNITS > 0 and u7d >= HARD_WEEKLY_UNITS:
        _emit_terminate(
            f"Quota Governor HARD STOP [{pool}]: 7d usage {u7d:.1f}/{HARD_WEEKLY_UNITS:.0f} units. "
            f"Switch to the {other_pool} pool or raise UBH_HARD_WEEKLY_UNITS."
        )

    candidates: list[tuple[str, str, tuple[str, ...], str]] = []
    if est_chars >= HANDOFF_WARN_CHARS or effective_inv >= HANDOFF_WARN_INV:
        candidates.append((
            "stage:handoff",
            f"Compactor & Handoff Alert: thread reached ~{est_chars // 1000}K {unit} (inv #{effective_inv}, {hot_count} high-cost trigger(s)). "
            "Run `/handoff` now to save `.ubh-handoff.md`, then open a fresh chat (it will auto-load on Turn 1) to stop re-sending bulky history.",
            ("stage:compact",),
            f"Time for /handoff + fresh chat (~{est_chars // 1000}K, inv #{effective_inv})",
        ))
    if effective_inv >= MAX_SESSION_CALLS:
        step = max(1, SESSION_WARN_STEP)
        milestone_idx = (effective_inv - MAX_SESSION_CALLS) // step
        if milestone_idx < MAX_SESSION_ALERTS_PER_THREAD:
            milestone = MAX_SESSION_CALLS + milestone_idx * step
            candidates.append((
                f"session:{milestone}",
                f"Quota Governor: {effective_inv} calls in this thread ({model}). "
                "Run `/handoff` and start a fresh chat now to reset context bloat and protect weekly quota.",
                (),
                f"{effective_inv} calls in thread — run /handoff + fresh chat",
            ))
    if est_chars >= COMPACT_WARN_CHARS or effective_inv >= COMPACT_WARN_INV:
        candidates.append((
            "stage:compact",
            f"Compactor Notice: thread reached ~{est_chars // 1000}K {unit} (inv #{effective_inv}). "
            "Run `/compact` on your next prompt to compress history, or `/handoff` if you are ready to switch to a fresh chat.",
            (),
            f"Time to /compact thread (~{est_chars // 1000}K, inv #{effective_inv})",
        ))
    if u5h >= SOFT_5H_UNITS and w >= 1.5:
        candidates.append((
            f"5h:{pool}",
            f"Quota Governor [{pool}]: 5h={u5h:.1f}/{SOFT_5H_UNITS:.0f}, 7d={u7d:.1f}/{SOFT_WEEKLY_UNITS:.0f} "
            f"on '{model}'. Pause and ask the user whether to continue, drop to a lighter/Flash model, or switch to the separate {other_pool} pool.",
            (),
            f"{pool} 5h quota at {u5h:.1f}/{SOFT_5H_UNITS:.0f}",
        ))
    if u7d >= SOFT_WEEKLY_UNITS and w >= 2.2:
        candidates.append((
            f"7d:{pool}",
            f"Quota Governor [{pool}]: 7d={u7d:.1f}/{SOFT_WEEKLY_UNITS:.0f}. "
            f"Pause and confirm with the user before making a high-tier '{model}' call.",
            (),
            f"{pool} 7d quota at {u7d:.1f}/{SOFT_WEEKLY_UNITS:.0f}",
        ))

    for warn_key, warning, also_mark, toast in candidates:
        if _should_emit_warning(conv_id, warn_key, now, also_mark=also_mark):
            if toast:
                _notify_os("Antigravity Quota Governor", toast)
            emit_json({
                "injectSteps": [
                    {
                        "systemMessage": {
                            "systemMessage": warning,
                            "metadata": {"user_markdown": f"> **{warning}**"},
                        }
                    }
                ],
                "terminationBehavior": "",
            })
    emit_json({})


def _print_router_status_section(entries: list[dict], now: float) -> None:
    cfg_path = Path(__file__).resolve().parent.parent / "config" / "router_config.json"
    cfg: dict = {}
    if cfg_path.is_file():
        try:
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        except Exception:
            cfg = {}
    r_state: dict = {}
    if ROUTER_STATE_PATH.is_file():
        try:
            raw = json.loads(ROUTER_STATE_PATH.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                r_state = raw
        except Exception:
            r_state = {}

    preset = str(cfg.get("active_preset") or "balanced")
    confirm_tier = int(cfg.get("confirm_from_tier", 3))
    enabled_pool = cfg.get("enabled_pool") if isinstance(cfg.get("enabled_pool"), dict) else {}
    pool_parts = [
        f"{m}:{'/'.join(effs)}"
        for m, effs in enabled_pool.items()
        if isinstance(effs, list) and effs
    ]
    cooldown_until = float(r_state.get("cooldown_until", 0) or 0)
    rem_cd = max(0, int(cooldown_until - now))
    routed_calls = sum(1 for e in entries if e.get("source") == "routed")
    interactive_calls = len(entries) - routed_calls

    print("\n--- Model Router (Gemini 4) ---")
    print(
        f"Preset: {preset} | confirm_from_tier: {confirm_tier} | "
        f"cooldown: {f'{rem_cd}s active' if rem_cd > 0 else 'none'}"
    )
    print(f"Pool  : {', '.join(pool_parts) if pool_parts else '(unconfigured)'}")
    print(f"Calls : interactive={interactive_calls} | routed={routed_calls}")


def print_status(audit: bool = False) -> None:
    now = time.time()
    entries = load_ledger(now)
    for pool in ("gemini", "claude_gpt"):
        p_entries = [e for e in entries if e.get("pool", "gemini") == pool]
        u5h = sum(float(e.get("w", 1.0)) for e in p_entries if now - float(e.get("ts", 0)) <= 5 * 3600)
        u7d = sum(float(e.get("w", 1.0)) for e in p_entries)
        print(
            f"[{pool:10s}] 5h [{_bar(u5h, SOFT_5H_UNITS)}] {u5h:5.1f}/{SOFT_5H_UNITS:.0f} | "
            f"7d [{_bar(u7d, SOFT_WEEKLY_UNITS)}] {u7d:5.1f}/{SOFT_WEEKLY_UNITS:.0f} ({len(p_entries)} calls)"
        )

    state = _load_session_state(now)
    savings = load_savings(now)
    s5 = _summarize_window(savings, state["threads"], now, 5 * 3600)
    s7 = _summarize_window(savings, state["threads"], now, 7 * 86400)
    print("\n--- Verifiable Context & Quota Guarded (Lower-Bound Floor) ---")
    for label, s in (("5h guarded", s5), ("7d guarded", s7)):
        avg_str = _fmt_count(s["avg_peak"]) if s["avg_peak"] > 0 else "n/a"
        print(
            f"[{label}] {s['blocks']:3d} blocked | >= {_fmt_count(s['min_tokens']):>6s} min. tok | "
            f"{s['handoffs']:2d} handoffs (-{_fmt_count(s['shed_bytes']):>6s}B) | "
            f"avg peak: {avg_str:>6s} | {s['triages']:2d} local triages"
        )

    print(
        f"\nThresholds : compact={COMPACT_WARN_CHARS // 1000}K/{COMPACT_WARN_INV}inv | "
        f"handoff={HANDOFF_WARN_CHARS // 1000}K/{HANDOFF_WARN_INV}inv | "
        f"os_notify={'on' if OS_NOTIFY_ENABLED else 'off'}"
    )
    if HARD_5H_UNITS > 0 or HARD_WEEKLY_UNITS > 0 or HARD_SESSION_CALLS > 0:
        print(
            f"Hard caps  : 5h={HARD_5H_UNITS or 'off'} | 7d={HARD_WEEKLY_UNITS or 'off'} | "
            f"session_calls={HARD_SESSION_CALLS or 'off'}"
        )

    threads = sorted(state["threads"].items(), key=lambda kv: float(kv[1].get("ts", 0)), reverse=True)
    if threads:
        print("\n--- Recent Thread Context Sizes (7d) ---")
        for cid, t in threads[:3]:
            est = _estimate_thread_chars(t)
            src = "transcript" if int(t.get("transcript_bytes", 0)) > 0 else "est"
            print(
                f"  {cid[:16]:16s} | ~{est // 1000:4d}K ({src:10s}) | "
                f"inv: {int(t.get('inv', 0)):2d} | hot triggers: {int(t.get('hot', 0))}"
            )

    if audit:
        print("\n--- Audit Trail (Last 15 Verifiable Guarded Events) ---")
        if not savings:
            print("  (no guarded events recorded yet)")
        for e in savings[-15:]:
            ts_str = time.strftime("%m-%d %H:%M", time.localtime(float(e.get("ts", 0))))
            b = int(e.get("bytes", 0))
            tok_str = f">={_fmt_count(b // 4)} tok" if b > 0 else "count-only"
            print(f"  {ts_str} | {str(e.get('kind', '')):16s} | {b:7d}B ({tok_str:>10s}) | {e.get('detail', '')}")

    _print_router_status_section(entries, now)

    agy_bin = shutil.which("agy")
    if agy_bin:
        try:
            proc = subprocess.run([agy_bin, "-p", "/usage"], text=True, capture_output=True, timeout=8)
            if proc.returncode == 0 and proc.stdout.strip():
                print("\n--- Live Antigravity /usage ---")
                print(proc.stdout.strip())
        except Exception:
            pass


def print_statusline(data: dict) -> None:
    now = time.time()
    state = _load_session_state(now)
    savings = load_savings(now)
    s5 = _summarize_window(savings, state["threads"], now, 5 * 3600)
    s7 = _summarize_window(savings, state["threads"], now, 7 * 86400)

    parts = []
    quota = data.get("quota") if isinstance(data.get("quota"), dict) else {}
    rem = quota.get("remaining_fraction")
    if isinstance(rem, (int, float)):
        parts.append(f"Quota {int(round(rem * 100))}%")
    parts.append(
        f"5h: {s5['blocks']}blk/>={_fmt_count(s5['min_tokens'])}tok/{s5['handoffs']}ho"
    )
    parts.append(
        f"7d: {s7['blocks']}blk/>={_fmt_count(s7['min_tokens'])}tok/{s7['triages']}tri"
    )
    sys.stdout.write("UBH | " + " | ".join(parts) + "\n")


def main() -> None:
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    if mode == "status":
        print_status(audit=("--audit" in sys.argv[2:]))
        return
    if mode == "statusline":
        raw_sl = "" if sys.stdin.isatty() else sys.stdin.read()
        try:
            sl_data = json.loads(raw_sl) if raw_sl.strip() else {}
        except Exception:
            sl_data = {}
        print_statusline(sl_data if isinstance(sl_data, dict) else {})
        return

    raw_in = sys.stdin.read()
    raw_len = len(raw_in)
    log_debug(f"mode={mode} bytes={raw_len}")
    try:
        data = json.loads(raw_in) if raw_in.strip() else {}
    except Exception:
        data = {}

    if mode == "session_start":
        handle_session_start(data)
    elif mode == "pre_tool":
        handle_pre_tool(data)
    elif mode == "post_tool":
        handle_post_tool(data)
    elif mode == "stop":
        handle_stop(data)
    elif mode in ("pre_inv", "post_inv"):
        handle_quota(mode, data, raw_len)
    emit_json({})


if __name__ == "__main__":
    main()