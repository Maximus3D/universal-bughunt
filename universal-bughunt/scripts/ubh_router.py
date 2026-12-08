#!/usr/bin/env python3
"""Zero-token deterministic Gemini 4 model & thinking-effort router for universal-bughunt."""

from __future__ import annotations

import copy
import json
import math
import os
import re
import time
from pathlib import Path

DEFAULT_CONFIG: dict = {
    "schema_version": "1.0.0",
    "active_preset": "balanced",
    "confirm_from_tier": 3,
    "enabled_pool": {
        "gemini-4-hydrogen": ["low", "medium"],
        "gemini-4-neon": ["medium", "high"],
        "gemini-4-carbon": ["high", "xhigh"],
    },
    "presets": {
        "eco": {
            "description": "Maximum quota conservation; caps automatic routing at Neon medium and disables Carbon.",
            "default_ceiling": {"model": "gemini-4-neon", "effort": "medium"},
            "allow_carbon_escalation": False,
        },
        "balanced": {
            "description": "Cheapest-first across Hydrogen and Neon; pauses for user choice at Tier 3+ (Neon high / Carbon).",
            "default_ceiling": {"model": "gemini-4-neon", "effort": "high"},
            "allow_carbon_escalation": True,
        },
        "precision": {
            "description": "Starts standard multi-file coding at Neon medium and promotes complex/FFI/GPU tasks to Neon high (with user choice).",
            "default_ceiling": {"model": "gemini-4-neon", "effort": "high"},
            "allow_carbon_escalation": True,
        },
        "custom": {
            "description": "User-defined pool, ceiling, and confirmation tier.",
            "default_ceiling": {"model": "gemini-4-neon", "effort": "high"},
            "allow_carbon_escalation": True,
        },
    },
    "escalation_ladder": [
        {"tier": 0, "model": "local", "effort": "none"},
        {"tier": 1, "model": "gemini-4-hydrogen", "effort": "low"},
        {"tier": 1, "model": "gemini-4-hydrogen", "effort": "medium"},
        {"tier": 2, "model": "gemini-4-neon", "effort": "medium"},
        {"tier": 3, "model": "gemini-4-neon", "effort": "high"},
        {"tier": 4, "model": "gemini-4-carbon", "effort": "high"},
        {"tier": 4, "model": "gemini-4-carbon", "effort": "xhigh"},
    ],
    "guardrails": {
        "max_strikes_before_carbon_gate": 2,
        "soft_cap_downgrade_pct": 80,
        "cooldown_seconds_on_429": 300,
        "handoff_max_chars": 4500,
    },
}

COMPLEX_KEYWORDS_RE = re.compile(
    r"\b(ffi|unsafe|wgsl|glsl|hlsl|shader|cuda|wgpu|vulkan|simd|avx|solver|integrator|"
    r"fracture|collision|jacobian|matrix|quaternion|deadlock|race condition|memory leak|"
    r"abi|architecture|contract lock|camera2|isp|raw pipeline|bayer)\b",
    re.IGNORECASE,
)
SIMPLE_KEYWORDS_RE = re.compile(
    r"\b(lint|format|typo|docstring|rename|boilerplate|whitespace|comment)\b",
    re.IGNORECASE,
)
COMPLEX_EXTS = {".rs", ".wgsl", ".cu", ".cpp", ".c", ".h"}
MAX_AUDIT_ENTRIES = 200


def get_state_dir() -> Path:
    return Path.home() / ".gemini"


def get_quota_ledger_path() -> Path:
    return get_state_dir() / "ubh_quota_ledger.json"


def get_savings_ledger_path() -> Path:
    return get_state_dir() / "ubh_savings_ledger.json"


def get_router_state_path() -> Path:
    return get_state_dir() / "ubh_router_state.json"


def atomic_write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.{os.getpid()}.{int(time.time() * 1000)}.tmp"
    try:
        tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _deep_merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def load_router_config(
    plugin_root: Path | str | None = None,
    workspace_dir: Path | str | None = None,
) -> dict:
    root = Path(plugin_root) if plugin_root else Path(
        os.environ.get("UBH_PLUGIN_ROOT") or Path(__file__).resolve().parent.parent
    )
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    default_cfg_path = root / "config" / "router_config.json"
    if default_cfg_path.is_file():
        try:
            loaded = json.loads(default_cfg_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                cfg = _deep_merge(cfg, loaded)
        except Exception:
            pass
    if workspace_dir:
        ws_cfg_path = Path(workspace_dir) / ".agents" / "router_config.json"
        if ws_cfg_path.is_file():
            try:
                loaded = json.loads(ws_cfg_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    cfg = _deep_merge(cfg, loaded)
            except Exception:
                pass
    return cfg


def load_router_state() -> dict:
    state = {"cooldown_until": 0.0, "strikes": {}, "choices": [], "dispatches": []}
    p = get_router_state_path()
    if not p.is_file():
        return state
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return state
    if not isinstance(raw, dict):
        return state
    state["cooldown_until"] = float(raw.get("cooldown_until", 0.0) or 0.0)
    if isinstance(raw.get("strikes"), dict):
        state["strikes"] = {str(k): int(v) for k, v in raw["strikes"].items() if isinstance(v, (int, float))}
    if isinstance(raw.get("choices"), list):
        state["choices"] = [x for x in raw["choices"] if isinstance(x, dict)][-MAX_AUDIT_ENTRIES:]
    if isinstance(raw.get("dispatches"), list):
        state["dispatches"] = [x for x in raw["dispatches"] if isinstance(x, dict)][-MAX_AUDIT_ENTRIES:]
    return state


def save_router_state(state: dict) -> None:
    clean = {
        "cooldown_until": float(state.get("cooldown_until", 0.0) or 0.0),
        "strikes": dict(state.get("strikes") or {}),
        "choices": list(state.get("choices") or [])[-MAX_AUDIT_ENTRIES:],
        "dispatches": list(state.get("dispatches") or [])[-MAX_AUDIT_ENTRIES:],
    }
    atomic_write_json(get_router_state_path(), clean)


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


def compute_live_quota(now: float | None = None) -> dict:
    ts = time.time() if now is None else float(now)
    soft_5h = float(os.environ.get("UBH_SOFT_5H_UNITS", "60.0"))
    soft_7d = float(os.environ.get("UBH_SOFT_WEEKLY_UNITS", "220.0"))
    entries: list[dict] = []
    p = get_quota_ledger_path()
    if p.is_file():
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                entries = [
                    e for e in raw
                    if isinstance(e, dict) and ts - float(e.get("ts", 0)) <= 7 * 86400
                ]
        except Exception:
            entries = []

    gemini_entries = [e for e in entries if e.get("pool", "gemini") == "gemini"]
    u5h = sum(float(e.get("w", 1.0)) for e in gemini_entries if ts - float(e.get("ts", 0)) <= 5 * 3600)
    u7d = sum(float(e.get("w", 1.0)) for e in gemini_entries)
    routed_calls = sum(1 for e in entries if e.get("source") == "routed")
    interactive_calls = len(entries) - routed_calls

    return {
        "five_hour_units": round(u5h, 2),
        "weekly_units": round(u7d, 2),
        "soft_5h_units": soft_5h,
        "soft_weekly_units": soft_7d,
        "five_hour_pct": round((u5h / soft_5h) * 100.0, 1) if soft_5h > 0 else 0.0,
        "weekly_pct": round((u7d / soft_7d) * 100.0, 1) if soft_7d > 0 else 0.0,
        "interactive_calls": interactive_calls,
        "routed_calls": routed_calls,
    }


def record_routed_downshift(detail: str) -> None:
    now = time.time()
    p = get_savings_ledger_path()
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
    entries.append({"ts": now, "kind": "routed_downshift", "bytes": 0, "detail": detail[:120]})
    atomic_write_json(p, entries[-2500:])


def resolve_rung_tier(model: str, effort: str, config: dict) -> int:
    for rung in config.get("escalation_ladder", []):
        if rung.get("model") == model and rung.get("effort") == effort:
            return int(rung.get("tier", 0))
    m = (model or "").lower()
    e = (effort or "").lower()
    if m == "local":
        return 0
    if "carbon" in m:
        return 4
    if "neon" in m:
        return 3 if e in ("high", "xhigh") else 2
    if "hydrogen" in m:
        return 1
    return 2


def _ladder_index(ladder: list[dict], model: str, effort: str) -> int:
    for idx, rung in enumerate(ladder):
        if rung.get("model") == model and rung.get("effort") == effort:
            return idx
    return 0


def _resolve_from_pool(
    ladder: list[dict],
    desired_idx: int,
    enabled_pool: dict,
    allow_carbon: bool,
) -> tuple[dict | None, str]:
    def is_enabled(rung: dict) -> bool:
        m = str(rung.get("model") or "")
        e = str(rung.get("effort") or "")
        if not allow_carbon and "carbon" in m.lower():
            return False
        effs = enabled_pool.get(m)
        return isinstance(effs, list) and e in effs

    for idx in range(desired_idx, len(ladder)):
        if is_enabled(ladder[idx]):
            note = "" if idx == desired_idx else f"promoted to next enabled rung ({ladder[idx]['model']}:{ladder[idx]['effort']})"
            return ladder[idx], note

    for idx in range(desired_idx - 1, -1, -1):
        if is_enabled(ladder[idx]):
            note = f"fell back to highest enabled rung ({ladder[idx]['model']}:{ladder[idx]['effort']})"
            return ladder[idx], note

    return None, "EMPTY_POOL"


def plan_route(
    task_description: str,
    task_id: str = "",
    task_type: str = "code_edit",
    target_files: list[str] | None = None,
    estimated_loc: int = 0,
    has_failing_tests: bool = False,
    is_critical_review: bool = False,
    workspace_dir: str | Path | None = None,
    preset_override: str | None = None,
    config: dict | None = None,
    now: float | None = None,
) -> dict:
    ts = time.time() if now is None else float(now)
    cfg = copy.deepcopy(config) if isinstance(config, dict) else load_router_config(workspace_dir=workspace_dir)
    state = load_router_state()
    quota = compute_live_quota(now=ts)

    active_preset = str(preset_override or cfg.get("active_preset") or "balanced")
    presets = cfg.get("presets") if isinstance(cfg.get("presets"), dict) else {}
    preset_cfg = presets.get(active_preset) or presets.get("balanced") or DEFAULT_CONFIG["presets"]["balanced"]
    allow_carbon = bool(preset_cfg.get("allow_carbon_escalation", True))
    confirm_from_tier = int(cfg.get("confirm_from_tier", 3))
    guardrails = cfg.get("guardrails") if isinstance(cfg.get("guardrails"), dict) else {}
    max_strikes = int(guardrails.get("max_strikes_before_carbon_gate", 2))
    soft_cap_pct = float(guardrails.get("soft_cap_downgrade_pct", 80))

    task_strikes = int(state.get("strikes", {}).get(task_id, 0)) if task_id else 0
    cooldown_until = float(state.get("cooldown_until", 0.0) or 0.0)
    if ts < cooldown_until:
        rem = int(math.ceil(cooldown_until - ts))
        return {
            "status": "BLOCKED",
            "blocked_reason": "COOLDOWN_ACTIVE",
            "cooldown_remaining_s": rem,
            "task_id": task_id,
            "active_preset": active_preset,
            "tier": None,
            "model": None,
            "effort": None,
            "requires_user_choice": False,
            "confirm_from_tier": confirm_from_tier,
            "task_strikes": task_strikes,
            "max_strikes": max_strikes,
            "five_hour_pct": quota["five_hour_pct"],
            "weekly_pct": quota["weekly_pct"],
            "reason": f"Rate-limit circuit breaker active ({rem}s remaining).",
        }

    files = [str(f) for f in (target_files or []) if str(f).strip()]
    t_type = (task_type or "code_edit").strip().lower()
    desc = (task_description or "").strip()

    # Tier 0: Local zero-token verification
    if t_type == "verify_only":
        return {
            "status": "OK",
            "blocked_reason": "",
            "cooldown_remaining_s": 0,
            "task_id": task_id,
            "active_preset": active_preset,
            "tier": 0,
            "model": "local",
            "effort": "none",
            "requires_user_choice": False,
            "confirm_from_tier": confirm_from_tier,
            "task_strikes": task_strikes,
            "max_strikes": max_strikes,
            "five_hour_pct": quota["five_hour_pct"],
            "weekly_pct": quota["weekly_pct"],
            "local_command": "python3 scripts/ubh_triage.py --changed .",
            "reason": "verify_only task: run local zero-token triage/tests.",
        }

    ladder = [r for r in cfg.get("escalation_ladder", DEFAULT_CONFIG["escalation_ladder"]) if int(r.get("tier", 0)) >= 1]
    enabled_pool = cfg.get("enabled_pool") if isinstance(cfg.get("enabled_pool"), dict) else {}

    has_complex_ext = any(Path(f).suffix.lower() in COMPLEX_EXTS for f in files)
    has_complex_kw = bool(COMPLEX_KEYWORDS_RE.search(desc))
    is_complex = has_complex_ext or has_complex_kw or t_type == "architecture" or len(files) >= 5 or int(estimated_loc) > 300
    max_quota_pct = max(float(quota["five_hour_pct"]), float(quota["weekly_pct"]))

    reasons: list[str] = []
    if task_strikes >= max_strikes or is_critical_review:
        if allow_carbon:
            desired_model = "gemini-4-carbon"
            desired_effort = "xhigh" if (is_critical_review and task_strikes >= max_strikes) else "high"
            reasons.append(
                "critical review + max strikes" if (is_critical_review and task_strikes >= max_strikes)
                else ("2+ prior strikes" if task_strikes >= max_strikes else "critical review requested")
            )
        else:
            ceil_cfg = preset_cfg.get("default_ceiling") or {"model": "gemini-4-neon", "effort": "medium"}
            desired_model = str(ceil_cfg.get("model", "gemini-4-neon"))
            desired_effort = str(ceil_cfg.get("effort", "medium"))
            reasons.append(f"Carbon disabled by '{active_preset}' preset; capped at {desired_model}:{desired_effort}")
    elif is_complex:
        if max_quota_pct >= soft_cap_pct and task_strikes < max_strikes:
            desired_model = "gemini-4-neon"
            desired_effort = "medium"
            reasons.append(f"complex task clamped Tier 3 -> Tier 2 (quota {max_quota_pct:.0f}% >= {soft_cap_pct:.0f}%)")
        else:
            desired_model = "gemini-4-neon"
            desired_effort = "high"
            reasons.append("complex domain/compiled/multi-file/large-LOC task")
    elif (2 <= len(files) <= 4) or has_failing_tests or task_strikes == 1 or active_preset == "precision":
        desired_model = "gemini-4-neon"
        desired_effort = "medium"
        reasons.append("multi-file, failing tests, strike 1, or precision preset")
    else:
        is_simple = (
            len(files) <= 1
            and int(estimated_loc) <= 60
            and not has_failing_tests
            and (t_type == "lint_format" or bool(SIMPLE_KEYWORDS_RE.search(desc)))
        )
        desired_model = "gemini-4-hydrogen"
        desired_effort = "low" if is_simple else "medium"
        reasons.append("single-file trivial edit/lint" if is_simple else "contained single-file edit/triage")

    # Apply preset ceiling for non-Carbon-escalation presets (e.g., eco caps Tier 3 at Neon medium)
    ceil_cfg = preset_cfg.get("default_ceiling")
    if isinstance(ceil_cfg, dict) and not allow_carbon:
        ceil_idx = _ladder_index(ladder, str(ceil_cfg.get("model", "")), str(ceil_cfg.get("effort", "")))
        des_idx = _ladder_index(ladder, desired_model, desired_effort)
        if des_idx > ceil_idx:
            desired_model = str(ladder[ceil_idx]["model"])
            desired_effort = str(ladder[ceil_idx]["effort"])
            reasons.append(f"capped by '{active_preset}' ceiling ({desired_model}:{desired_effort})")

    desired_idx = _ladder_index(ladder, desired_model, desired_effort)
    chosen, pool_note = _resolve_from_pool(ladder, desired_idx, enabled_pool, allow_carbon=allow_carbon)
    if chosen is None:
        return {
            "status": "BLOCKED",
            "blocked_reason": "EMPTY_POOL",
            "cooldown_remaining_s": 0,
            "task_id": task_id,
            "active_preset": active_preset,
            "tier": None,
            "model": None,
            "effort": None,
            "requires_user_choice": False,
            "confirm_from_tier": confirm_from_tier,
            "task_strikes": task_strikes,
            "max_strikes": max_strikes,
            "five_hour_pct": quota["five_hour_pct"],
            "weekly_pct": quota["weekly_pct"],
            "reason": "No enabled (model, effort) pair available in router_config.json.",
        }

    if pool_note:
        reasons.append(pool_note)

    final_tier = int(chosen["tier"])
    return {
        "status": "OK",
        "blocked_reason": "",
        "cooldown_remaining_s": 0,
        "task_id": task_id,
        "active_preset": active_preset,
        "tier": final_tier,
        "model": str(chosen["model"]),
        "effort": str(chosen["effort"]),
        "requires_user_choice": final_tier >= confirm_from_tier,
        "confirm_from_tier": confirm_from_tier,
        "task_strikes": task_strikes,
        "max_strikes": max_strikes,
        "five_hour_pct": quota["five_hour_pct"],
        "weekly_pct": quota["weekly_pct"],
        "reason": "; ".join(reasons),
    }


def get_router_status(workspace_dir: str | Path | None = None, config: dict | None = None) -> dict:
    now = time.time()
    cfg = copy.deepcopy(config) if isinstance(config, dict) else load_router_config(workspace_dir=workspace_dir)
    state = load_router_state()
    quota = compute_live_quota(now=now)
    cooldown_until = float(state.get("cooldown_until", 0.0) or 0.0)
    return {
        "status": "OK",
        "active_preset": str(cfg.get("active_preset") or "balanced"),
        "confirm_from_tier": int(cfg.get("confirm_from_tier", 3)),
        "enabled_pool": cfg.get("enabled_pool", {}),
        "cooldown_remaining_s": max(0, int(math.ceil(cooldown_until - now))),
        "active_strikes": state.get("strikes", {}),
        "quota": quota,
        "recent_choices_count": len(state.get("choices", [])),
        "recent_dispatches_count": len(state.get("dispatches", [])),
    }


if __name__ == "__main__":
    print(json.dumps(get_router_status(), indent=2))
