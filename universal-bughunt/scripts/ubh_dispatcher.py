#!/usr/bin/env python3
"""ToS-hardened headless `agy -p` dispatcher and user-choice logger for universal-bughunt."""

from __future__ import annotations

import json
import math
import re
import shutil
import subprocess
import time
from pathlib import Path

from ubh_router import (
    atomic_write_json,
    get_quota_ledger_path,
    load_router_config,
    load_router_state,
    model_pool_and_weight,
    record_routed_downshift,
    resolve_rung_tier,
    save_router_state,
)

_MODELS_CACHE: dict[str, object] = {"ts": 0.0, "bin": "", "models": set()}
_MODELS_CACHE_TTL_S = 300.0
_SLUG_RE = re.compile(r"\b(gemini-[a-z0-9][a-z0-9._-]*|[a-z0-9]+-[a-z0-9._-]+)\b", re.IGNORECASE)
_RATE_LIMIT_RE = re.compile(r"\b(429|RESOURCE_EXHAUSTED|RATE_LIMIT(?:ED)?)\b", re.IGNORECASE)


def clear_models_cache() -> None:
    _MODELS_CACHE["ts"] = 0.0
    _MODELS_CACHE["bin"] = ""
    _MODELS_CACHE["models"] = set()


def get_supported_models(agy_bin: str, now: float | None = None) -> set[str]:
    ts = time.time() if now is None else float(now)
    if (
        _MODELS_CACHE["bin"] == agy_bin
        and ts - float(_MODELS_CACHE["ts"]) < _MODELS_CACHE_TTL_S
        and isinstance(_MODELS_CACHE["models"], set)
        and _MODELS_CACHE["models"]
    ):
        return set(_MODELS_CACHE["models"])

    try:
        proc = subprocess.run(
            [agy_bin, "models"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=15,
        )
    except Exception:
        return set()

    if proc.returncode != 0:
        return set()

    found: set[str] = set()
    for line in proc.stdout.splitlines():
        for m in _SLUG_RE.findall(line):
            found.add(m.strip().lower())
    if found:
        _MODELS_CACHE["ts"] = ts
        _MODELS_CACHE["bin"] = agy_bin
        _MODELS_CACHE["models"] = set(found)
    return found


def record_user_choice(
    task_id: str,
    choice: str,
    recommended_model: str,
    recommended_effort: str,
    config: dict | None = None,
) -> dict:
    if choice not in ("use_recommended", "use_current_model"):
        return {
            "status": "ERROR",
            "error_code": "INVALID_CHOICE",
            "message": "choice must be 'use_recommended' or 'use_current_model'.",
        }
    now = time.time()
    state = load_router_state()
    state["choices"].append({
        "ts": now,
        "type": "escalation_choice",
        "task_id": str(task_id or ""),
        "choice": choice,
        "recommended_model": str(recommended_model or ""),
        "recommended_effort": str(recommended_effort or ""),
    })
    save_router_state(state)

    if choice == "use_current_model":
        return {
            "status": "OK",
            "action": "continue_in_current_chat",
            "task_id": str(task_id or ""),
            "choice": choice,
        }
    return {
        "status": "OK",
        "action": "proceed_to_dispatch",
        "task_id": str(task_id or ""),
        "choice": choice,
        "model": str(recommended_model or ""),
        "effort": str(recommended_effort or ""),
    }


def _append_routed_quota_entry(model: str, effort: str, usage: dict, now: float) -> None:
    p = get_quota_ledger_path()
    entries: list[dict] = []
    if p.is_file():
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                entries = [
                    e for e in raw
                    if isinstance(e, dict) and now - float(e.get("ts", 0)) <= 7 * 86400
                ]
        except Exception:
            entries = []
    pool, w = model_pool_and_weight(model, effort=effort)
    entry: dict = {
        "ts": now,
        "model": model,
        "effort": effort,
        "pool": pool,
        "w": w,
        "source": "routed",
    }
    if usage:
        entry["usage"] = usage
    entries.append(entry)
    atomic_write_json(p, entries[-2500:])


def _parse_stream_json(stdout_text: str) -> tuple[str, dict, str, bool]:
    """Parse NDJSON stream-json output into (response_text, usage, error_text, is_rate_limited)."""
    chunks: list[str] = []
    final_response: str | None = None
    usage: dict[str, int] = {}
    error_text = ""
    is_rate_limited = False

    for raw_line in stdout_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except Exception:
            if _RATE_LIMIT_RE.search(line):
                is_rate_limited = True
            continue
        if not isinstance(obj, dict):
            continue

        # Check error/status fields
        err = obj.get("error")
        status = str(obj.get("status") or "").lower()
        if err:
            err_str = json.dumps(err) if not isinstance(err, str) else err
            error_text = err_str
            if _RATE_LIMIT_RE.search(err_str):
                is_rate_limited = True
        elif status in ("error", "failed", "rate_limited"):
            msg = str(obj.get("message") or obj.get("reason") or status)
            error_text = msg
            if _RATE_LIMIT_RE.search(msg) or status == "rate_limited":
                is_rate_limited = True

        # Collect usage metrics
        u = obj.get("usage")
        if isinstance(u, dict):
            for k in ("input_tokens", "output_tokens", "thinking_tokens", "cache_read_tokens"):
                if isinstance(u.get(k), (int, float)):
                    usage[k] = int(u[k])

        # Collect response text
        if "response" in obj and isinstance(obj["response"], str):
            final_response = obj["response"]
        elif "delta" in obj and isinstance(obj["delta"], str):
            chunks.append(obj["delta"])
        elif "text" in obj and isinstance(obj["text"], str):
            chunks.append(obj["text"])

    response_text = final_response if final_response is not None else "".join(chunks)
    return response_text, usage, error_text, is_rate_limited


def _wrap_bounded_prompt(task_id: str, handoff_markdown: str) -> str:
    return (
        "Bounded Workspace Engineering Task (Universal Bug Hunter Router)\n"
        f"Task ID: {task_id}\n"
        "Constraints: Operate strictly on the scoped files and verification command below. "
        "Do not perform unrelated refactors or touch credentials. Keep your final reply terse (<=5 lines).\n\n"
        "--- HANDOFF ---\n"
        f"{handoff_markdown.strip()}\n"
        "--- END HANDOFF ---"
    )


def dispatch_headless(
    task_id: str,
    model: str,
    effort: str,
    handoff_markdown: str,
    workspace_dir: str | Path,
    config: dict | None = None,
    user_approved: bool = False,
) -> dict:
    now = time.time()
    cfg = config if isinstance(config, dict) else load_router_config(workspace_dir=workspace_dir)
    guardrails = cfg.get("guardrails") if isinstance(cfg.get("guardrails"), dict) else {}
    confirm_from_tier = int(cfg.get("confirm_from_tier", 3))
    handoff_max = int(guardrails.get("handoff_max_chars", 4500))
    cooldown_s = int(guardrails.get("cooldown_seconds_on_429", 300))

    state = load_router_state()
    cooldown_until = float(state.get("cooldown_until", 0.0) or 0.0)
    if now < cooldown_until:
        rem = int(math.ceil(cooldown_until - now))
        return {
            "status": "RATE_LIMITED",
            "error_code": "COOLDOWN_ACTIVE",
            "cooldown_remaining_s": rem,
            "message": f"Rate-limit circuit breaker active ({rem}s remaining).",
        }

    tier = resolve_rung_tier(model, effort, cfg)
    if tier >= confirm_from_tier and not user_approved:
        return {
            "status": "ERROR",
            "error_code": "USER_APPROVAL_REQUIRED",
            "tier": tier,
            "model": model,
            "effort": effort,
            "message": f"Tier {tier} ({model}:{effort}) requires explicit user approval before dispatch.",
        }

    enabled_pool = cfg.get("enabled_pool") if isinstance(cfg.get("enabled_pool"), dict) else {}
    allowed_efforts = enabled_pool.get(model)
    if not isinstance(allowed_efforts, list) or effort not in allowed_efforts:
        return {
            "status": "ERROR",
            "error_code": "MODEL_NOT_IN_POOL",
            "model": model,
            "effort": effort,
            "message": f"({model}, {effort}) is not enabled in router_config.json.",
        }

    handoff = (handoff_markdown or "").strip()
    if not handoff:
        return {
            "status": "ERROR",
            "error_code": "EMPTY_HANDOFF",
            "message": "handoff_markdown must be a non-empty bounded task handoff.",
        }
    if len(handoff) > handoff_max:
        return {
            "status": "ERROR",
            "error_code": "HANDOFF_TOO_LARGE",
            "length": len(handoff),
            "max_chars": handoff_max,
            "message": f"handoff_markdown exceeds {handoff_max} chars ({len(handoff)}).",
        }

    agy_bin = shutil.which("agy")
    if not agy_bin:
        return {
            "status": "ERROR",
            "error_code": "AGY_CLI_NOT_FOUND",
            "message": "Official 'agy' CLI binary not found on PATH.",
        }

    supported = get_supported_models(agy_bin, now=now)
    if supported and model.lower() not in supported:
        return {
            "status": "ERROR",
            "error_code": "UNKNOWN_MODEL_SLUG",
            "model": model,
            "supported_models": sorted(supported),
            "message": f"Model '{model}' not listed by `agy models`.",
        }

    bounded_prompt = _wrap_bounded_prompt(task_id, handoff)
    cmd = [
        agy_bin,
        "-p",
        bounded_prompt,
        "--model",
        model,
        "--effort",
        effort,
        "--output-format",
        "stream-json",
    ]
    ws_path = str(Path(workspace_dir).resolve()) if workspace_dir else str(Path.cwd().resolve())

    try:
        proc = subprocess.run(
            cmd,
            cwd=ws_path,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=600,
        )
    except subprocess.TimeoutExpired:
        strikes = int(state["strikes"].get(task_id, 0)) + 1
        state["strikes"][task_id] = strikes
        save_router_state(state)
        return {
            "status": "ERROR",
            "error_code": "DISPATCH_TIMEOUT",
            "strikes": strikes,
            "message": "Headless agy dispatch timed out after 600s.",
        }
    except Exception as exc:
        strikes = int(state["strikes"].get(task_id, 0)) + 1
        state["strikes"][task_id] = strikes
        save_router_state(state)
        return {
            "status": "ERROR",
            "error_code": "DISPATCH_EXEC_ERROR",
            "strikes": strikes,
            "message": str(exc)[:240],
        }

    response_text, usage, stream_error, stream_rate_limited = _parse_stream_json(proc.stdout or "")
    stderr_text = (proc.stderr or "").strip()

    if stream_rate_limited or _RATE_LIMIT_RE.search(stderr_text):
        state["cooldown_until"] = time.time() + cooldown_s
        state["dispatches"].append({
            "ts": now,
            "task_id": task_id,
            "model": model,
            "effort": effort,
            "status": "RATE_LIMITED",
        })
        save_router_state(state)
        return {
            "status": "RATE_LIMITED",
            "error_code": "RATE_LIMITED",
            "cooldown_seconds": cooldown_s,
            "message": f"Rate limit encountered (429/RESOURCE_EXHAUSTED). Circuit breaker set for {cooldown_s}s (0 retries).",
        }

    if proc.returncode != 0:
        strikes = int(state["strikes"].get(task_id, 0)) + 1
        state["strikes"][task_id] = strikes
        state["dispatches"].append({
            "ts": now,
            "task_id": task_id,
            "model": model,
            "effort": effort,
            "status": "CLI_NONZERO_EXIT",
            "returncode": proc.returncode,
        })
        save_router_state(state)
        return {
            "status": "ERROR",
            "error_code": "CLI_NONZERO_EXIT",
            "returncode": proc.returncode,
            "strikes": strikes,
            "stderr": stderr_text[-400:],
            "message": f"agy exited with status {proc.returncode}.",
        }

    if stream_error or not response_text.strip():
        strikes = int(state["strikes"].get(task_id, 0)) + 1
        state["strikes"][task_id] = strikes
        state["dispatches"].append({
            "ts": now,
            "task_id": task_id,
            "model": model,
            "effort": effort,
            "status": "STREAM_DROP_OR_FAILURE",
        })
        save_router_state(state)
        return {
            "status": "ERROR",
            "error_code": "STREAM_DROP_OR_FAILURE",
            "strikes": strikes,
            "message": stream_error or "Empty response received from stream-json output.",
        }

    state["strikes"][task_id] = 0
    state["dispatches"].append({
        "ts": now,
        "task_id": task_id,
        "model": model,
        "effort": effort,
        "status": "SUCCESS",
        "usage": usage,
    })
    save_router_state(state)

    _append_routed_quota_entry(model, effort, usage, now=time.time())
    if tier <= 1:
        record_routed_downshift(f"{model}:{effort} ({task_id})")

    return {
        "status": "SUCCESS",
        "task_id": task_id,
        "model": model,
        "effort": effort,
        "tier": tier,
        "usage": usage,
        "response": response_text,
    }
