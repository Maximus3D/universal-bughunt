#!/usr/bin/env python3
"""Zero-quota universal local bug triage script. Auto-detects stack & writes BUG_TRIAGE_REPORT.md."""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

try:
    import tomllib
except ImportError:
    tomllib = None

SKIP_DIRS = {
    ".git", "target", "node_modules", ".venv", "venv",
    "dist", "build", "__pycache__", ".next", ".gradle", ".cxx",
}
CONFLICT_RE = re.compile(r"^(<<<<<<< |=======$|>>>>>>> )", re.M)
EXTERN_C_RE = re.compile(r'\bextern\s+"C(?:-unwind)?"')
FFI_UNSAFE_PANIC_RE = re.compile(r"\.(unwrap|expect)\s*\(|panic!\s*\(")
TEXT_EXTS = {
    ".py", ".rs", ".js", ".ts", ".tsx", ".jsx", ".go", ".c", ".cpp", ".h",
    ".kt", ".kts", ".java", ".xml", ".gradle", ".wgsl", ".sh",
    ".json", ".toml", ".yaml", ".yml", ".md",
}
ANDROID_EXTS = {".kt", ".kts", ".java", ".xml", ".gradle", ".pro"}
ANDROID_CFG_NAMES = {"AndroidManifest.xml", "gradle.properties", "libs.versions.toml"}


def run_cmd(cmd: list[str], cwd: Path, timeout: int = 180) -> tuple[int, str]:
    try:
        p = subprocess.run(cmd, cwd=str(cwd), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=timeout)
        return p.returncode, p.stdout
    except FileNotFoundError:
        return -1, f"Tool not found: {cmd[0]}"
    except subprocess.TimeoutExpired:
        return 124, f"Timed out after {timeout}s: {' '.join(cmd)}"


def tail_lines(text: str, limit: int = 40) -> str:
    lines = [ln for ln in text.splitlines() if ln.strip()]
    return "\n".join(lines[-limit:])


def record_local_triage(repo_name: str, findings_count: int, scope_label: str) -> None:
    path = Path.home() / ".gemini" / "ubh_savings_ledger.json"
    now = time.time()
    entries: list[dict] = []
    if path.is_file():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            entries = [e for e in raw if isinstance(e, dict) and now - float(e.get("ts", 0)) <= 7 * 86400]
        except Exception:
            entries = []
    entries.append({
        "ts": now,
        "kind": "local_triage",
        "bytes": 0,
        "detail": f"{repo_name}: {findings_count} issue(s) ({scope_label})"[:90],
    })
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{time.time_ns()}.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(entries[-2500:]), encoding="utf-8")
        os.replace(tmp, path)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except Exception:
            pass


def get_changed_files(repo: Path) -> tuple[bool, list[Path]]:
    git_bin = shutil.which("git")
    if not git_bin:
        return False, []
    rc, out = run_cmd([git_bin, "status", "--porcelain", "-uall"], repo, timeout=20)
    if rc != 0:
        return False, []
    files: list[Path] = []
    seen: set[Path] = set()
    for line in out.splitlines():
        if len(line) < 4:
            continue
        status = line[:2]
        if "D" in status:
            continue
        rel = line[3:].strip()
        if " -> " in rel:
            rel = rel.split(" -> ", 1)[1].strip()
        rel = rel.strip('"')
        p = (repo / rel).resolve()
        if p.is_file() and not any(part in SKIP_DIRS for part in p.parts) and p not in seen:
            seen.add(p)
            files.append(p)
    return True, files


def scan_merge_conflicts(repo: Path, target_files: list[Path] | None) -> list[str]:
    hits = []
    if target_files is not None:
        candidates = [p for p in target_files if p.suffix.lower() in TEXT_EXTS]
    else:
        candidates = []
        for root, dirs, files in os.walk(repo):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
            for fn in files:
                p = Path(root) / fn
                if p.suffix.lower() in TEXT_EXTS:
                    candidates.append(p)
    for p in candidates:
        try:
            if p.stat().st_size > 400_000:
                continue
            if CONFLICT_RE.search(p.read_text(encoding="utf-8", errors="ignore")):
                hits.append(str(p.relative_to(repo)))
        except OSError:
            pass
    return hits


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


def scan_rs_ffi_panics(repo: Path, rs_files: list[Path]) -> list[str]:
    hits = []
    for p in rs_files:
        rel = p.relative_to(repo)
        if any(part in ("tests", "test", "benches", "examples") for part in rel.parts) or p.name.endswith("_test.rs"):
            continue
        try:
            txt = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if not EXTERN_C_RE.search(txt):
            continue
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
                hits.append(f"{rel}:{idx}: {raw_ln.strip()}")
            if saw_brace and depth <= 0:
                in_ffi = False
                saw_brace = False
                depth = 0
            elif not saw_brace and ";" in code:
                in_ffi = False
                depth = 0
    return hits


def is_android_gradle_repo(repo: Path) -> bool:
    manifest_candidates = [
        repo / "app" / "src" / "main" / "AndroidManifest.xml",
        repo / "src" / "main" / "AndroidManifest.xml",
    ]
    if any(m.is_file() for m in manifest_candidates):
        return True
    for name in ("build.gradle", "build.gradle.kts", "app/build.gradle", "app/build.gradle.kts"):
        p = repo / name
        if p.is_file():
            try:
                txt = p.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            if "com.android." in txt or "android {" in txt:
                return True
    return False


def main() -> None:
    parser = argparse.ArgumentParser(description="Zero-quota local bug triage.")
    parser.add_argument("repo", nargs="?", default=".", help="Repository path (default: .)")
    parser.add_argument("--changed", action="store_true", help="Scope checks to all git-changed/untracked files")
    args = parser.parse_args()

    repo = Path(args.repo).resolve()
    changed_files: list[Path] | None = None
    if args.changed:
        is_git, detected = get_changed_files(repo)
        if is_git:
            changed_files = detected

    findings: list[tuple[str, str, str, str]] = []

    custom_env = os.environ.get("UBH_CUSTOM_TRIAGE", "").strip()
    custom_hunter = Path(custom_env) if custom_env else (repo / "tools" / "ubh_custom_triage.py")
    if custom_hunter.is_file() and changed_files is None:
        cmd = [sys.executable, str(custom_hunter), "--repo", str(repo)]
        rc, out = run_cmd(cmd, repo, timeout=300)
        if (repo / "BUG_TRIAGE_REPORT.md").is_file():
            record_local_triage(repo.name, 0, "custom harness")
            print(f"Custom harness wrote BUG_TRIAGE_REPORT.md (rc={rc}, 0 AI quota spent).")
            return
        findings.append(("HIGH", custom_hunter.stem, " ".join(cmd), tail_lines(out, 25)))

    conflicts = scan_merge_conflicts(repo, changed_files)
    if conflicts:
        findings.append(("CRITICAL", "Unresolved Git merge conflicts", "git diff --check", "\n".join(conflicts)))

    if changed_files is not None:
        rs_files = [p for p in changed_files if p.suffix.lower() == ".rs"]
    else:
        rs_files = [
            p for p in repo.rglob("*.rs")
            if not any(part in SKIP_DIRS for part in p.relative_to(repo).parts)
        ]
    cargo_relevant = (
        changed_files is None
        or any(p.suffix.lower() == ".rs" or p.name in ("Cargo.toml", "Cargo.lock") for p in changed_files)
    )
    if rs_files:
        ffi_hits = scan_rs_ffi_panics(repo, rs_files)
        if ffi_hits:
            findings.append(("CRITICAL", "Rust FFI panic/unwrap detected", "rg -n 'unwrap|expect|panic!'", "\n".join(ffi_hits)))
    cargo_bin = shutil.which("cargo")
    if cargo_relevant and cargo_bin:
        cargo_tomls = [p for p in (repo / "Cargo.toml", repo / "engine" / "Cargo.toml") if p.is_file()]
        for ct in cargo_tomls:
            cdir = ct.parent
            rc, out = run_cmd([cargo_bin, "test", "--quiet"], cdir, timeout=240)
            if rc > 0:
                findings.append(("CRITICAL", f"Cargo tests ({cdir.name})", f"cd {shlex.quote(str(cdir))} && cargo test -q", tail_lines(out, 35)))
            rc2, out2 = run_cmd([cargo_bin, "clippy", "--quiet", "--", "-D", "warnings"], cdir, timeout=180)
            if rc2 > 0:
                findings.append(("LOW", f"Cargo clippy ({cdir.name})", f"cd {shlex.quote(str(cdir))} && cargo clippy -q", tail_lines(out2, 30)))

    if changed_files is not None:
        py_files = [p for p in changed_files if p.suffix.lower() == ".py"]
    else:
        py_files = [
            p for p in repo.rglob("*.py")
            if not any(part in SKIP_DIRS for part in p.relative_to(repo).parts)
        ]
    if py_files:
        ruff_bin = shutil.which("ruff")
        pytest_bin = shutil.which("pytest")
        if changed_files is not None:
            rel_py = [str(p.relative_to(repo)) for p in py_files]
            rc, out = run_cmd([sys.executable, "-m", "py_compile", *rel_py], repo)
            if rc > 0:
                findings.append(("CRITICAL", "Python syntax (changed files)", f"python -m py_compile {shlex.join(rel_py)}", tail_lines(out, 30)))
            if ruff_bin:
                rc, out = run_cmd([ruff_bin, "check", "--output-format=concise", *rel_py], repo)
                if rc > 0:
                    findings.append(("LOW", "Ruff lint (changed files)", f"ruff check --output-format=concise {shlex.join(rel_py)}", tail_lines(out, 40)))
        else:
            rc, out = run_cmd(
                [sys.executable, "-m", "compileall", "-q", "-x", r"(\.git|node_modules|target|\.venv|venv)", "."],
                repo,
            )
            if rc > 0:
                findings.append(("CRITICAL", "Python syntax (compileall)", "python -m compileall -q .", tail_lines(out, 30)))
            if ruff_bin:
                rc, out = run_cmd([ruff_bin, "check", "--output-format=concise", "."], repo)
                if rc > 0:
                    findings.append(("LOW", "Ruff lint", "ruff check --output-format=concise .", tail_lines(out, 40)))
        if pytest_bin and any((repo / d).exists() for d in ("tests", "test", "pyproject.toml", "pytest.ini")):
            rc, out = run_cmd([pytest_bin, "-q", "--tb=short"], repo, timeout=180)
            if rc not in (0, 5):
                findings.append(("HIGH", "Pytest suite", "pytest -q --tb=short", tail_lines(out, 40)))

    pkg_json = repo / "package.json"
    node_relevant = (
        changed_files is None
        or any(p.suffix.lower() in {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".json"} for p in changed_files)
    )
    if pkg_json.is_file() and node_relevant:
        npx_bin = shutil.which("npx")
        npm_bin = shutil.which("npm")
        if (repo / "tsconfig.json").is_file() and npx_bin:
            rc, out = run_cmd([npx_bin, "--no-install", "tsc", "--noEmit"], repo, timeout=120)
            if rc > 0:
                findings.append(("HIGH", "TypeScript typecheck", "npx --no-install tsc --noEmit", tail_lines(out, 35)))
        try:
            scripts = json.loads(pkg_json.read_text(encoding="utf-8")).get("scripts", {})
        except Exception:
            scripts = {}
        if "test" in scripts and "no test specified" not in str(scripts["test"]) and npm_bin:
            rc, out = run_cmd([npm_bin, "test", "--silent"], repo, timeout=180)
            if rc > 0:
                findings.append(("HIGH", "npm test", "npm test --silent", tail_lines(out, 35)))

    go_relevant = changed_files is None or any(p.suffix.lower() == ".go" or p.name in ("go.mod", "go.sum") for p in changed_files)
    go_bin = shutil.which("go")
    if (repo / "go.mod").is_file() and go_relevant and go_bin:
        rc, out = run_cmd([go_bin, "test", "./..."], repo, timeout=180)
        if rc > 0:
            findings.append(("HIGH", "Go tests", "go test ./...", tail_lines(out, 35)))

    gradlew = repo / ("gradlew.bat" if os.name == "nt" else "gradlew")
    has_gradle = gradlew.is_file() or any(
        (repo / f).is_file() for f in ("build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts")
    )
    gradle_relevant = (
        changed_files is None
        or any(p.suffix.lower() in ANDROID_EXTS or p.name in ANDROID_CFG_NAMES for p in changed_files)
    )
    if has_gradle and gradle_relevant:
        gradle_cmd: list[str] | None = None
        gradle_label = "gradlew.bat" if os.name == "nt" else "./gradlew"
        if gradlew.is_file():
            if os.name == "nt" or os.access(gradlew, os.X_OK):
                gradle_cmd = [str(gradlew)]
            else:
                gradle_cmd = ["sh", str(gradlew)]
        else:
            gradle_bin = shutil.which("gradle")
            if gradle_bin:
                gradle_cmd = [gradle_bin]
                gradle_label = "gradle"

        if gradle_cmd is not None:
            is_android = is_android_gradle_repo(repo)
            task = "testDebugUnitTest" if is_android else "test"
            rc, out = run_cmd([*gradle_cmd, task, "--quiet", "--console=plain"], repo, timeout=240)
            if rc > 0:
                title = "Android unit tests & compile (Gradle)" if is_android else "Gradle tests"
                findings.append(
                    ("HIGH", title, f"{gradle_label} {task} -q --console=plain", tail_lines(out, 40))
                )

    if changed_files is not None:
        bad_cfg = []
        for p in changed_files:
            ext = p.suffix.lower()
            if ext == ".json":
                try:
                    json.loads(p.read_text(encoding="utf-8"))
                except Exception as exc:
                    bad_cfg.append(f"{p.relative_to(repo)}: {exc}")
            elif ext == ".toml" and tomllib is not None:
                try:
                    tomllib.loads(p.read_text(encoding="utf-8"))
                except Exception as exc:
                    bad_cfg.append(f"{p.relative_to(repo)}: {exc}")
        if bad_cfg:
            findings.append(("CRITICAL", "Invalid JSON/TOML in changed files", "python -m json.tool <file>", "\n".join(bad_cfg)))

    order = {"CRITICAL": 0, "HIGH": 1, "MEDIUM": 2, "LOW": 3}
    findings.sort(key=lambda x: order.get(x[0], 9))

    report = repo / "BUG_TRIAGE_REPORT.md"
    scope_label = f"{len(changed_files)} changed file(s)" if changed_files is not None else "full repo"
    lines = [
        f"# Bug Triage Report ({repo.name})",
        f"_Generated locally (0 AI quota, scope: {scope_label}) at {time.strftime('%Y-%m-%d %H:%M:%S')}_",
        "",
    ]
    if changed_files:
        lines.append("**Changed files checked:** " + ", ".join(f"`{p.relative_to(repo)}`" for p in changed_files[:30]))
        lines.append("")
    if not findings:
        lines.append("Status: **[PASS]** — 0 failures detected across active stack checks.")
    else:
        lines.append(f"Status: **[FAIL]** — {len(findings)} issue group(s) detected.")
        lines.append("")
        for idx, (sev, name, repro, snip) in enumerate(findings, 1):
            lines.extend([
                f"## {idx}. `[{sev}]` {name}",
                f"- **Repro:** `{repro}`",
                "```text",
                snip or "(no output)",
                "```",
                "",
            ])
    report.write_text("\n".join(lines), encoding="utf-8")
    record_local_triage(repo.name, len(findings), scope_label)
    print(f"Wrote {report} ({len(findings)} issue group(s), scope={scope_label}, 0 AI quota spent).")


if __name__ == "__main__":
    main()