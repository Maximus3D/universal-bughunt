[CmdletBinding()]
param(
    [string]$Workspace = "",
    [switch]$Uninstall,
    [switch]$Help
)

$ErrorActionPreference = "Stop"

$PluginName = "universal-bughunt"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$SrcDir = Join-Path $ScriptDir $PluginName
$TargetBase = if ($Workspace) {
    Join-Path $Workspace ".agents\plugins"
} else {
    Join-Path $env:USERPROFILE ".gemini\config\plugins"
}
$DestDir = Join-Path $TargetBase $PluginName

if ($Help) {
    Write-Host "Usage: powershell -ExecutionPolicy Bypass -File .\install.ps1 [-Workspace C:\path\to\repo] [-Uninstall]"
    exit 0
}

function Fail([string]$Message) {
    Write-Host ""
    Write-Error $Message
    exit 1
}

if ($Uninstall) {
    if (Test-Path -LiteralPath $DestDir) {
        Remove-Item -LiteralPath $DestDir -Recurse -Force
        Write-Host "Removed $DestDir"
    } else {
        Write-Host "Nothing to remove at $DestDir"
    }
    exit 0
}

Write-Host "====================================================================="
Write-Host "  Installing Universal Bug Hunter, Quota Governor & Router (v2.6.0)"
Write-Host "====================================================================="
Write-Host ""

$SrcManifest = Join-Path $SrcDir "plugin.json"
if (-not (Test-Path -LiteralPath $SrcManifest)) {
    Fail "Could not find $SrcManifest. Make sure you extracted the entire ZIP archive first."
}

function Resolve-RealPython {
    $candidates = @(
        @{ Exe = "py";      Prefix = @("-3") },
        @{ Exe = "python";  Prefix = @() },
        @{ Exe = "python3"; Prefix = @() }
    )

    foreach ($cand in $candidates) {
        $cmd = Get-Command $cand.Exe -ErrorAction SilentlyContinue
        if (-not $cmd) { continue }

        # Skip Microsoft Store alias stubs in WindowsApps
        if ($cmd.Source -like "*\Microsoft\WindowsApps\*") { continue }

        try {
            $argsList = @($cand.Prefix) + @("-c", "import sys; raise SystemExit(0 if sys.version_info >= (3, 9) else 1)")
            & $cmd.Source @argsList *> $null
            if ($LASTEXITCODE -eq 0) {
                $pathArgs = @($cand.Prefix) + @("-c", "import sys; print(sys.executable)")
                $resolved = (& $cmd.Source @pathArgs 2>$null | Select-Object -First 1).Trim()
                if ($resolved -and (Test-Path -LiteralPath $resolved) -and ($resolved -notlike "*\Microsoft\WindowsApps\*")) {
                    return $resolved
                }
            }
        } catch {
            continue
        }
    }
    return $null
}

$PythonExe = Resolve-RealPython
if (-not $PythonExe) {
    Fail "Python 3.9+ was not found (Microsoft Store stubs are ignored). Install Python from https://www.python.org/downloads/windows/ and re-run."
}

New-Item -ItemType Directory -Path $TargetBase -Force | Out-Null
if (Test-Path -LiteralPath $DestDir) {
    Remove-Item -LiteralPath $DestDir -Recurse -Force
}
Copy-Item -LiteralPath $SrcDir -Destination $DestDir -Recurse -Force

# Bind exact Python executable into hooks.json and mcp_config.json safely via Python's json module
$PatchScript = @'
import json
import sys
from pathlib import Path

dest_dir = Path(sys.argv[1])
py_exe = sys.argv[2]
quoted_py = f'"{py_exe}"' if " " in py_exe else py_exe

hooks_path = dest_dir / "hooks.json"
if hooks_path.is_file():
    raw = hooks_path.read_text(encoding="utf-8")
    data = json.loads(raw)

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
'@

& $PythonExe -c $PatchScript $DestDir $PythonExe
if ($LASTEXITCODE -ne 0) {
    Fail "Failed to bind Python executable into hooks.json / mcp_config.json."
}

# Isolated smoke tests (never touches real ~/.gemini)
$TmpHome = Join-Path ([System.IO.Path]::GetTempPath()) ("ubh_smoke_" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $TmpHome -Force | Out-Null

$OrigUserProfile = $env:USERPROFILE
$OrigHome = $env:HOME
try {
    $env:USERPROFILE = $TmpHome
    $env:HOME = $TmpHome

    $HooksPy = Join-Path $DestDir "scripts\ubh_hooks.py"
    $PreOut = ('{"toolCall":{"name":"read_file","args":{"Path":"README.md"}}}' | & $PythonExe $HooksPy pre_tool) -join "`n"
    if ($PreOut -notlike '*"decision"*') {
        Fail "Hook pre_tool self-test failed: $PreOut"
    }

    $StopOut = ('{"conversationId":"smoke","executionNum":0}' | & $PythonExe $HooksPy stop) -join "`n"
    if ($StopOut.Trim() -ne "{}") {
        Fail "Hook stop self-test failed: $StopOut"
    }

    $McpPy = Join-Path $DestDir "scripts\ubh_mcp_server.py"
    if (Test-Path -LiteralPath $McpPy) {
        $McpReq = @(
            '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}',
            '{"jsonrpc":"2.0","id":2,"method":"tools/list","params":{}}'
        ) -join "`n"
        $env:UBH_PLUGIN_ROOT = $DestDir
        $McpOut = ($McpReq | & $PythonExe $McpPy) -join "`n"
        Remove-Item Env:UBH_PLUGIN_ROOT -ErrorAction SilentlyContinue
        if ($McpOut -notlike '*"ubh_plan_route"*') {
            Fail "MCP server smoke test failed: $McpOut"
        }
    }
} finally {
    $env:USERPROFILE = $OrigUserProfile
    if ($null -eq $OrigHome) {
        Remove-Item Env:HOME -ErrorAction SilentlyContinue
    } else {
        $env:HOME = $OrigHome
    }
    Remove-Item -LiteralPath $TmpHome -Recurse -Force -ErrorAction SilentlyContinue
}

$AgyCmd = Get-Command agy -ErrorAction SilentlyContinue
if ($AgyCmd) {
    Write-Host "Validating plugin with agy plugin validate --strict..."
    & $AgyCmd.Source plugin validate --strict $DestDir
    if ($LASTEXITCODE -ne 0) {
        Write-Warning "'agy plugin validate --strict' reported a warning or error above."
    }
}

Write-Host ""
Write-Host "SUCCESS! Installed to:"
Write-Host "  $DestDir"
Write-Host "Configured Python:"
Write-Host "  $PythonExe"
Write-Host ""
& $PythonExe (Join-Path $DestDir "scripts\ubh_hooks.py") status
Write-Host ""
Write-Host "Next step: Restart Google Antigravity, then check Customizations -> Installed."