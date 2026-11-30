"""Check an installed llvm-cov wheel the way a user would use it.

Run it with the Python of the environment the wheel was installed into:

    python tests/smoke_test.py --version 23.1.6 [--clang clang-23]

It checks that `llvm-cov` and `llvm-profdata` on PATH are the binaries from
this environment and report the expected LLVM version, and that
`llvm-profdata` merges a profile. With --clang (a clang of the same major
version), it also builds a program with coverage, runs it and checks the
`llvm-cov report` of it.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import sysconfig
import tempfile
from pathlib import Path

WINDOWS = sys.platform == "win32"
TOOLS = ["llvm-cov", "llvm-profdata"]

# A profile in the text format, which every LLVM version reads.
PROFTEXT = """\
main
# Func Hash:
0
# Num Counters:
1
# Counter Values:
7
"""

PROGRAM = """\
int square(int x) { return x * x; }
int unused(int x) { return x + 1; }
int main(void) { return square(3) == 9 ? 0 : 1; }
"""


def run(*cmd: str, cwd: Path | None = None, env: dict | None = None) -> str:
    print("+", " ".join(cmd), flush=True)
    result = subprocess.run(
        cmd, cwd=cwd, env=env, capture_output=True, text=True, check=False
    )
    if result.returncode != 0:
        print(result.stdout, result.stderr, sep="\n")
        raise SystemExit(f"command failed with exit code {result.returncode}")
    return result.stdout


def check_installed(tool: str, llvm: str) -> str:
    """Return the path of *tool*, after checking it is this environment's."""
    scripts = Path(sysconfig.get_path("scripts"))
    expected = scripts / (f"{tool}.exe" if WINDOWS else tool)
    found = shutil.which(tool, path=str(scripts) + os.pathsep + os.environ["PATH"])
    if (
        not expected.is_file()
        or found is None
        or Path(found).resolve() != expected.resolve()
    ):
        raise SystemExit(f"{tool} on PATH is {found}, expected {expected}")
    # `llvm-profdata --version` only exists since LLVM 13; the subcommand
    # form works in every version.
    out = run(found, *(["merge"] if tool == "llvm-profdata" else []), "--version")
    if f"LLVM version {llvm}" not in out:
        raise SystemExit(f"{tool} --version does not report LLVM {llvm}:\n{out}")
    print(f"ok: {found} is LLVM {llvm}")
    return found


def check_profdata(profdata: str, work: Path) -> None:
    (work / "default.proftext").write_text(PROFTEXT)
    run(profdata, "merge", "-o", "default.profdata", "default.proftext", cwd=work)
    out = run(
        profdata, "show", "-all-functions", "-counts", "default.profdata", cwd=work
    )
    if "main" not in out or "Function count: 7" not in out:
        raise SystemExit(f"unexpected `llvm-profdata show` output:\n{out}")
    print("ok: llvm-profdata merges and reads a profile")


def check_coverage(clang: str, profdata: str, cov: str, work: Path) -> None:
    (work / "app.c").write_text(PROGRAM)
    exe = work / ("app.exe" if WINDOWS else "app")
    run(
        clang,
        "-fprofile-instr-generate",
        "-fcoverage-mapping",
        "app.c",
        "-o",
        str(exe),
        cwd=work,
    )
    env = dict(os.environ, LLVM_PROFILE_FILE=str(work / "app.profraw"))
    run(str(exe), cwd=work, env=env)
    run(profdata, "merge", "-sparse", "app.profraw", "-o", "app.profdata", cwd=work)
    out = run(cov, "report", str(exe), "-instr-profile=app.profdata", cwd=work)
    print(out)
    # 3 functions, 2 of them executed.
    total = [line for line in out.splitlines() if line.startswith("TOTAL")]
    if not total or not re.search(r"\b3\s+1\s+66\.67%", total[0]):
        raise SystemExit("unexpected `llvm-cov report` totals")
    lcov = run(
        cov, "export", str(exe), "-instr-profile=app.profdata", "-format=lcov", cwd=work
    )
    if "FNDA:1,square" not in lcov or "FNDA:0,unused" not in lcov:
        raise SystemExit(f"unexpected lcov export:\n{lcov}")
    print("ok: llvm-cov reports the coverage of a clang build")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--version", required=True, help="wheel or LLVM version")
    parser.add_argument("--clang", help="clang of the same major version")
    args = parser.parse_args()

    llvm = ".".join(args.version.split(".")[:3])
    cov, profdata = (check_installed(tool, llvm) for tool in TOOLS)
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        check_profdata(profdata, work)
        if args.clang:
            check_coverage(args.clang, profdata, cov, work)
    return 0


if __name__ == "__main__":
    sys.exit(main())
