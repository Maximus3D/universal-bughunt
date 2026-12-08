# Universal Bug Hunter, Quota Governor & Model Router (`universal-bughunt` v2.6.0)

Language-agnostic Reproduce-First bug hunter with test-harness lock, single-file syntax/FFI lint, bare-minimum replies across all models, quiet 5h/weekly quota governor, `/handoff` auto-resume, and a zero-token, ToS-compliant Gemini 4 model & thinking-effort router (`ubh-router` MCP server).

## Super-Easy Install (No Terminal Commands Required)

1. **Unzip** this archive anywhere (for example, in your `Downloads` folder).
2. **Double-click the installer for your OS:**
   - **macOS:** Double-click **`Install-Mac.command`**
     *(If macOS shows an "unidentified developer" prompt the first time, right-click `Install-Mac.command` -> **Open** -> **Open**.)*
   - **Windows:** Double-click **`Install-Windows.bat`**
     *(If Windows SmartScreen appears, click **More info** -> **Run anyway**.)*
3. **Restart Google Antigravity**, then open **Customizations -> Installed** to confirm **Universal Bug Hunter, Quota Governor & Model Router** is enabled.

> **Requirement:** Python 3.9+ (standard library only — zero `pip install` steps).

## Optional CLI Flags (Power Users)
- **Install into a single project instead of globally:**
  - macOS / Linux: `bash Install-Mac.command --workspace /path/to/repo`
  - Windows (PowerShell): `powershell -ExecutionPolicy Bypass -File .\install.ps1 -Workspace "C:\path\to\repo"`
- **Uninstall:**
  - macOS / Linux: `bash Install-Mac.command --uninstall`
  - Windows (PowerShell): `powershell -ExecutionPolicy Bypass -File .\install.ps1 -Uninstall`

## Useful Commands
- Check quota & model router status:
  `python3 ~/.gemini/config/plugins/universal-bughunt/scripts/ubh_hooks.py status`
- Run zero-quota local triage on changed files:
  `python3 ~/.gemini/config/plugins/universal-bughunt/scripts/ubh_triage.py --changed .`
- Run plugin verification tests:
  `python3 -m unittest ~/.gemini/config/plugins/universal-bughunt/scripts/test_ubh_v26.py`
