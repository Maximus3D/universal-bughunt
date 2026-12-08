---
name: handoff
description: Save a compact <=25-line session handoff checkpoint (.ubh-handoff.md) so the next fresh chat resumes cleanly with minimal token usage.
---
Create a minimal, clean-window handoff checkpoint without running shell commands or reading extra files:
1. Write `.ubh-handoff.md` in the workspace root (`<=25` lines, `<=1500` chars) with only these sections:
   - **Goal:** 1 sentence on the active objective.
   - **Done:** bullet list of verified changes/fixes (include exact file paths).
   - **State:** current passing/failing test or build status (1-2 lines).
   - **Decisions/Constraints:** key rules or traps the next thread must not repeat.
   - **Next Step:** exact first action for the fresh chat.
2. Do not include raw logs, code dumps, or long history recaps.
3. Reply in `<=3` lines confirming `.ubh-handoff.md` is saved and tell the user to open a **new chat** (the `SessionStart` hook will auto-load and archive it on Turn 1).