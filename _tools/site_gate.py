"""Build and check the published site in one command, or audit a published folder.

Usage:
  python _tools/site_gate.py build            six steps, stops at the first that fails
  python _tools/site_gate.py audit [folder] [--json result.json] [--offsite]
                                             crawl the folder and write the audit's result

build runs, in order, from the repository root and without a shell:

  clean-publish     delete publish/wwwroot when it exists: an old prerendered shell
                    stops the next publish from copying the real one (prerender.py
                    refuses to run on a prerendered shell), and the publish only
                    adds files, so a file of an earlier build would ship with this one
  test              dotnet test tests/Cv.Tests/Cv.Tests.csproj --configuration Release
  publish           dotnet publish src/Cv.Web/Cv.Web.csproj --configuration Release --output publish
  cv-pdf            make_cv_pdf.py renders the CV from the published build, on a port
                    the operating system picks
  ats-check         ats_check.py reads that PDF's text layer
  prerender         prerender.py writes every route's page, with the site's base URL

The Python steps run under this same interpreter. Each step has 20 minutes; when
one runs out, the step and everything it started are stopped.

The gate prints 'STEP OK <name>' per step, or 'STEP FAIL <name>' followed by the
last 80 lines of that step's output, and exits 1. It exits 0 only when all six
passed. With --verbose a passed step's output is printed as well.

audit runs _tools/site_audit.py on publish/wwwroot, or on the folder given (a
copy can be audited too), and writes the result to _temp/site-audit/audit.json
or to the file given with --json: the folder is made and an old file is deleted
first. Off-site links are not requested unless --offsite is given; the audit
lists each as not requested. It exits 0 when the site is clean, 3 when the audit
found problems and 2 when the crawler itself failed.
"""

from __future__ import annotations

import argparse
import os
import shutil
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
WWWROOT = "publish/wwwroot"
PDF = f"{WWWROOT}/Bahaa-Aldeen-Mohamed-CV.pdf"
AUDIT_SCRIPT = "_tools/site_audit.py"
DEFAULT_AUDIT_JSON = REPO_ROOT / "_temp" / "site-audit" / "audit.json"   # _temp/ is ignored, so the result stays private

STEP_LIMIT_S = 20 * 60
FAIL_TAIL_LINES = 80

EXIT_OK = 0
EXIT_BUILD_FAILED = 1
EXIT_AUDIT_FAILED = 2
EXIT_AUDIT_PROBLEMS = 3

# Piped Python output is UTF-8 on every machine, so a title with a dot or a dash
# in it cannot stop a step on a console code page that lacks the character.
PYTHON_ENV = {**os.environ, "PYTHONUTF8": "1"}


@dataclass(frozen=True)
class Step:
    name: str
    command: tuple[str, ...] = ()      # started without a shell, from the repository root
    delete: tuple[str, ...] = ()       # repository-relative files or folders to delete first, when they exist
    python: bool = False               # run with PYTHON_ENV


STEPS = (
    Step("clean-publish", delete=(WWWROOT,)),
    Step("test", ("dotnet", "test", "tests/Cv.Tests/Cv.Tests.csproj", "--configuration", "Release")),
    Step("publish", ("dotnet", "publish", "src/Cv.Web/Cv.Web.csproj", "--configuration", "Release", "--output", "publish")),
    Step("cv-pdf", (sys.executable, "_tools/make_cv_pdf.py", WWWROOT, PDF), python=True),
    Step("ats-check", (sys.executable, "_tools/ats_check.py", PDF), python=True),
    Step("prerender", (sys.executable, "_tools/prerender.py", WWWROOT, "--base-url", "https://bahaa37.github.io"), python=True),
)


def remove_output(path: Path) -> None:
    """Delete what an earlier run left: a folder with everything in it, or one file.

    A symlink or junction is removed as a link and never followed, so what it points at stays.
    """
    is_junction = getattr(path, "is_junction", lambda: False)   # only Python 3.12 and later have it
    if path.is_dir() and not path.is_symlink() and not is_junction():
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)


def stop_step(process: subprocess.Popen) -> None:
    """End the step and everything it started: MSBuild workers, a test host, a static server."""
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True, check=False)
    else:
        os.killpg(process.pid, signal.SIGKILL)
    process.kill()


def run_step(step: Step) -> tuple[bool, str, int | str]:
    """(passed, output, exit code or 'timed out')."""
    for name in step.delete:
        try:
            remove_output(REPO_ROOT / name)
        except OSError as error:
            return False, f"[site_gate] {name} could not be deleted: {error}", "delete"
    if not step.command:
        return True, "", 0

    options = {"start_new_session": True} if os.name != "nt" else {}
    process = subprocess.Popen(
        step.command,
        cwd=REPO_ROOT,
        shell=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=PYTHON_ENV if step.python else None,
        **options,
    )
    try:
        output, _ = process.communicate(timeout=STEP_LIMIT_S)
    except subprocess.TimeoutExpired:
        stop_step(process)
        try:
            output, _ = process.communicate(timeout=30)
        except subprocess.TimeoutExpired:
            output = ""
        return False, f"{output}\n[site_gate] stopped after {STEP_LIMIT_S // 60} minutes, together with everything it started.", "timed out"
    except KeyboardInterrupt:
        stop_step(process)
        raise
    return process.returncode == 0, output, process.returncode


def tail(output: str, lines: int | None = FAIL_TAIL_LINES) -> list[str]:
    rows = output.replace("\r\n", "\n").rstrip().split("\n")
    if rows == [""]:
        return []
    return rows if lines is None else rows[-lines:]


def build(verbose: bool) -> int:
    print(f"site_gate: building in {REPO_ROOT}", flush=True)
    clock = time.monotonic()
    for number, step in enumerate(STEPS, start=1):
        started = time.monotonic()
        passed, output, code = run_step(step)
        seconds = time.monotonic() - started
        if passed:
            print(f"STEP OK {step.name} ({seconds:.0f} s)", flush=True)
            if verbose:
                for row in tail(output, None):
                    print(f"  | {row}", flush=True)
            continue
        print(f"STEP FAIL {step.name} (exit {code}, {seconds:.0f} s); the last {FAIL_TAIL_LINES} lines of its output:", flush=True)
        for row in tail(output):
            print(f"  | {row}", flush=True)
        print(f"BUILD FAILED at step {number} of {len(STEPS)} ({step.name}); {number - 1} of {len(STEPS)} passed", flush=True)
        return EXIT_BUILD_FAILED
    print(f"BUILD OK: {len(STEPS)} of {len(STEPS)} steps passed in {time.monotonic() - clock:.0f} s", flush=True)
    return EXIT_OK


def audit(folder: Path, json_path: Path, offsite: bool) -> int:
    json_path.parent.mkdir(parents=True, exist_ok=True)
    json_path.unlink(missing_ok=True)   # an old result must not be mistaken for this run's
    command = [sys.executable, AUDIT_SCRIPT, str(folder), "--json", str(json_path)]
    if not offsite:
        command.append("--no-offsite")  # the off-site links, LinkedIn among them, are not requested unless asked
    code = subprocess.run(command, cwd=REPO_ROOT, shell=False, env=PYTHON_ENV).returncode
    if code in (EXIT_OK, EXIT_AUDIT_PROBLEMS):
        return code
    print(f"AUDIT FAILED: the crawler exited with code {code} (2 means it could not finish; its lines above say why)", flush=True)
    return EXIT_AUDIT_FAILED


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    build_parser = commands.add_parser("build", help="run the six build steps")
    build_parser.add_argument("--verbose", "-v", action="store_true", help="also print the output of each step that passed")
    audit_parser = commands.add_parser("audit", help="crawl a published folder and write the audit's result")
    audit_parser.add_argument("folder", nargs="?", default=WWWROOT, help="the published wwwroot to audit (default: publish/wwwroot)")
    audit_parser.add_argument("--json", type=Path, default=DEFAULT_AUDIT_JSON,
                              help="where to write the result (default: _temp/site-audit/audit.json under the repository root)")
    audit_parser.add_argument("--offsite", action="store_true",
                              help="also request each off-site link once; without it they are listed as not requested")
    args = parser.parse_args(argv)

    if args.command == "build":
        return build(args.verbose)
    # A relative path means what the caller typed, so it is resolved from the working directory.
    return audit(Path(args.folder).resolve(), args.json.resolve(), args.offsite)


if __name__ == "__main__":
    raise SystemExit(main())
