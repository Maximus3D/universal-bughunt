---
name: smart-route
description: Phase-boundary Gemini 4 model & thinking-effort router with zero-token classification and mandatory user choice before Tier 3+ escalations.
---
Follow `rules/AGENTS.md` Rule 5 (bare-minimum replies) and this exact phase-boundary workflow:

1. **Classify First (Zero Tokens):** At the start of a multi-file task, bug fix, or complex engineering phase, call `ubh_plan_route` with `task_description`, `task_id`, `task_type`, `target_files`, `estimated_loc`, `has_failing_tests`, `is_critical_review`, and `workspace_dir`.
2. **Tier 0 (`local` / `none`):** Run `python3 ~/.gemini/config/plugins/universal-bughunt/scripts/ubh_triage.py --changed . | tail -n 50` or local tests directly (0 tokens).
3. **Tier 1–2 (`requires_user_choice == false`):** Call `ubh_dispatch_routed` with a compact Markdown handoff (`<= 4500` chars) containing only:
   - `Goal`
   - `Target Files`
   - `Constraints`
   - `Verification Command`
4. **Tier 3+ (`requires_user_choice == true` — Neon high / Carbon):**
   - **STOP before calling `ubh_dispatch_routed`.**
   - Present this 4-line choice prompt:
     - **Recommended:** `<model>` (`<effort>` thinking) — `<reason>`
     - **Quota & Strikes:** 5h `<five_hour_pct>%` | 7d `<weekly_pct>%` | Strikes `<task_strikes>/2`
     - **Choose:** **`1` Escalate** (run `<model>:<effort>` on this bounded task) or **`2` Keep current model** (continue directly in this chat).
   - Once the user responds, call `ubh_record_choice`:
     - If `use_recommended`: call `ubh_dispatch_routed(..., user_approved=True)`.
     - If `use_current_model`: continue directly in the host chat without spawning `agy -p`.
5. **2-Strike Stop Rule:** If `task_strikes >= 2` and the user declines Tier 4 escalation (or Tier 4 fails), stop immediately and report the exact error to the user.
