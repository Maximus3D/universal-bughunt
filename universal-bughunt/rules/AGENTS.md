---
description: Reproduce-First bug hunting, minimal context/output caps, bare-minimum replies, 2-strike stop, and phase-boundary Gemini 4 model routing with user escalation choice.
---
# Universal Engineering, Quota & Routing Rules
1. **All Bugs in Changed Files:** Check all changed files (staged, unstaged, untracked) for all bugs, fix every one found, and verify all fixes. Avoid unrelated refactors outside changed files.
2. **Reproduce First:** Run the exact repro command before editing. Never weaken tests.
3. **Minimal Context:** Use grep/rg first, then `read_file`/`view_file` with `<=200` lines. Never read lockfiles/binaries/build dirs.
4. **Capped Output:** Always use `-q`/`--stat` or cap command logs (`| tail -n 50` on macOS/Linux, `| Select-Object -Last 50` in PowerShell).
5. **Bare-Minimum Replies (All Models):** Regardless of which Gemini or other model is active, keep every answer to the absolute bare minimum (<=5 lines when possible: answer, root cause, files changed, or verification result). No filler, preamble, recaps, or unrequested explanations—only provide longer or more detailed answers when the user explicitly asks for them.
6. **Handoff Only When Needed:** Do not suggest `/compact` or a fresh chat on routine git actions, MCP calls, or `SKILL.md`/rule edits. Suggest `/handoff` at most once when a thread becomes genuinely heavy/noisy or when the user asks to reset context.
7. **Phase-Boundary Routing & Escalation Choice:** For multi-file tasks, bug fixes, or complex engineering phases, classify first via `ubh_plan_route` (`skills/smart-route/SKILL.md`). Always pause and ask the user whether to escalate or stay on their active chat model whenever `requires_user_choice` is `true` (Tier 3+ by default).
- **Sub-agents:** Keep tasks under 3 files in the main thread. Max 1 sub-agent per task, never nested; spawn only for isolated high-noise work or non-trivial diff reviews. Pass exact `file:line` paths and known facts (or `git diff` only for reviews) and require a compact summary—no raw files or logs.
- **2-strike stop:** If a fix or command fails twice, stop and ask the user with the exact error instead of retrying variations.
