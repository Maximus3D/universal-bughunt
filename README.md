# Universal Bug Hunter, Quota Governor & Model Router (`universal-bughunt` v2.6.0)

Universal Bug Hunter, Quota Governor & Model Router (`universal-bughunt` v2.6.0) is an all-in-one Google Antigravity plugin that finds bugs, protects your 5-hour and weekly AI limits, and routes tasks to the right Gemini 4 model so you don't burn heavy credits on simple work. It runs on macOS and Windows using standard Python 3.9+ with no extra packages to install.

## What It Does

### 1. Smart Gemini 4 Model Routing (With You in Control)

- **Starts cheap, scales only when needed:** Simple single-file edits and cleanup go to lightweight tiers (`Hydrogen`), standard multi-file work uses `Neon`, and heavy architecture or stubborn bugs can step up to deeper thinking (`Neon high` or `Carbon`). Pure verification checks run locally for zero AI quota.
- **Asks before using expensive models:** Whenever a task needs a heavier model or high thinking effort, the plugin pauses, shows your current 5-hour and weekly usage, and lets you pick: **(1) Escalate** for that task, or **(2) Keep your current model**.
- **Custom presets:** Switch between `eco`, `balanced`, `precision`, or `custom` modes, and enable or disable specific models and thinking levels.
- **Built on official Antigravity surfaces:** Uses Antigravity's built-in CLI and plugin system with automatic rate-limit cooldowns.

### 2. Automatic Quota & Context Protection

- **Blocks token waste in the background:** Prevents the AI from scanning huge build folders (`node_modules`, `target`, `.git`, `.gradle`), opening binary or lock files, reading massive files all at once, or dumping huge terminal logs into chat.
- **Short, focused replies:** Keeps answers concise (around 5 lines when possible) across all models unless you explicitly ask for a detailed explanation.
- **Tracks 5-hour & 7-day usage:** Monitors both your Gemini and Claude/GPT usage pools locally and tracks how many tokens were saved.
- **Stops endless retry loops:** If a fix or command fails twice, the AI stops and asks you with the exact error instead of burning quota retrying guesses.

### 3. Honest, Reproduce-First Bug Hunting

- **Free local pre-scan:** Checks your project locally (using 0 AI quota) for Git merge conflicts, broken JSON/TOML files, Rust FFI safety issues, and failing tests across Python, Rust, JavaScript/TypeScript, Go, and Android/Gradle.
- **Protects your tests:** Locks test files against accidental edits or deletion so the AI fixes your actual code instead of weakening the tests.
- **Automatic safety checks:** Checks modified files for syntax errors right after each edit and runs a final check before the AI finishes a turn.

### 4. Fresh Chats Without Losing Context

- **One-command handoff:** Typing `/handoff` saves a tiny checkpoint of your goal, progress, and next step. When you open a new chat, the plugin loads it automatically on Turn 1 and cleans up the temporary file.

## Commands & How to Use It

### Inside Antigravity Chat (Everyday Use)

| What you want to do | Command or Prompt to Type |
| --- | --- |
| Route a task to the cheapest capable Gemini 4 tier | `/smart-route` (or ask: `"Route this task using the cheapest capable Gemini 4 tier and ask me before escalating"`) |
| Save progress & start a fresh chat | `/handoff` (then open a new chat—it resumes automatically) |
| Find & fix bugs in modified files | `Check all changed files for bugs and fix every issue found` |
| Check your 5-hour & 7-day quota + router status | `Check my 5-hour and 7-day quota usage` |

### In Your Terminal (Optional Tools)

Check your 5h/7d quota bars, saved tokens, and router status:

- **macOS:**
  ```bash
  python3 ~/.gemini/config/plugins/universal-bughunt/scripts/ubh_hooks.py status
  ```
- **Windows:**
  ```powershell
  python %USERPROFILE%\.gemini\config\plugins\universal-bughunt\scripts\ubh_hooks.py status
  ```
- Add `--audit` to the end of either command to view the last 15 blocked or guarded events.

Run a zero-quota local bug scan (creates `BUG_TRIAGE_REPORT.md`):

- **Changed files only (fastest):**
  ```bash
  # macOS
  python3 ~/.gemini/config/plugins/universal-bughunt/scripts/ubh_triage.py --changed
  ```
  ```powershell
  # Windows
  python %USERPROFILE%\.gemini\config\plugins\universal-bughunt\scripts\ubh_triage.py --changed
  ```
- **Full repository scan:** Run the same command without `--changed`.

### Optional Settings (Environment Variables)

- `UBH_ALLOW_TEST_EDITS=1` — Temporarily unlocks test files when you intentionally want the AI to edit tests.
- `UBH_OS_NOTIFY=1` — Turns desktop popup notifications on for quota warnings (off by default in v2.6.0).
- `UBH_HARD_5H_UNITS` / `UBH_HARD_WEEKLY_UNITS` — Sets strict hard-stop caps if you want the plugin to halt execution at a chosen limit.

## 1-Minute Setup

1. Unzip the plugin archive.
2. Double-click the installer for your OS:
   - **macOS:** `Install-Mac.command` (first time: right-click -> **Open** -> **Open**).
   - **Windows:** `Install-Windows.bat` (if SmartScreen appears: **More info** -> **Run anyway**).
3. Restart Google Antigravity, then open **Customizations -> Installed** to confirm it is enabled.

### Install for one project only or uninstall later

- **Single project (macOS):** `bash Install-Mac.command --workspace /path/to/repo`
- **Single project (Windows):** `powershell -ExecutionPolicy Bypass -File .\install.ps1 -Workspace "C:\path\to\repo"`
- **Uninstall (macOS):** `bash Install-Mac.command --uninstall`
- **Uninstall (Windows):** `powershell -ExecutionPolicy Bypass -File .\install.ps1 -Uninstall`
