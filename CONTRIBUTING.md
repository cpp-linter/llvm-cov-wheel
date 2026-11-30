# Contributing

Thanks for your interest in contributing to `llvm-cov-wheel`! Open an
[issue](https://github.com/cpp-linter/llvm-cov-wheel/issues), start a discussion in
[cpp-linter Discussions](https://github.com/orgs/cpp-linter/discussions), or submit a pull
request.

## Setup

```bash
git clone https://github.com/cpp-linter/llvm-cov-wheel.git
cd llvm-cov-wheel
python -m pip install --group dev   # pip 25.1 or later
pre-commit install
```

## Building the wheels

The wheels are built with [hatchling](https://hatch.pypa.io/latest/) from `pyproject.toml`. The
build hooks in `hatch_build.py` download `llvm-cov`, `llvm-profdata` and LLVM's license for one
LLVM version and one platform from the
[clang-tools-static-binaries](https://github.com/cpp-linter/clang-tools-static-binaries) releases,
check them against the SHA-512 pinned in `sources.json` and check the binaries' format, and put
them into the wheel. The version comes from `llvm_version.txt`, or from `LLVM_VERSION`.

```bash
python -m build --wheel                                    # this machine, llvm_version.txt
LLVM_PLATFORM=windows-arm64 python -m build --wheel        # another platform
LLVM_VERSION=18.1.8 python -m build --wheel                # another LLVM version
python hatch_build.py platforms                            # list the platforms
python hatch_build.py versions                             # list the versions in sources.json
python hatch_build.py update                               # pin new releases in sources.json
```

`update` reads the static binaries' `index.json`, cross-checks it against the `SHA512SUMS` of
each release, and adds the newest release of every LLVM major version that `sources.json` does
not have yet. Entries already pinned never change: those releases are immutable.

`pip install .` builds and installs the wheel for this machine. The same input always gives the
same wheels.

## Running Tests

```bash
python -m venv .venv
.venv/bin/python -m pip install --no-index --find-links dist llvm-cov
PATH="$PWD/.venv/bin:$PATH" .venv/bin/python tests/smoke_test.py --version "$(cat llvm_version.txt)"
```

The test checks that `llvm-cov` and `llvm-profdata` come from the environment and report the
right version, and that `llvm-profdata` merges a profile. With `--clang clang-18` (and an LLVM 18
wheel) it also builds a program with coverage, runs it and checks the `llvm-cov` report. CI runs
it with pip and uv on Linux, macOS and Windows (x86_64 and arm64), in Alpine and manylinux2014
containers, and the full coverage run with Ubuntu's clang 18.

## Code Style

We use [ruff](https://docs.astral.sh/ruff/) for linting and formatting, through pre-commit:

```bash
pre-commit run --all-files
```

## Releasing

1. When the static binaries have a new LLVM release, a daily workflow opens a PR titled
   `feat: package LLVM <version>` that pins it in `sources.json` and sets `llvm_version.txt`.
   PR titles follow [Conventional Commits](https://www.conventionalcommits.org/).
2. Close and reopen that PR to start its CI (GitHub does not start CI on a PR that a workflow
   opened), then merge it.
3. After the merge, Release Drafter drafts the `v<version>` release. The version always comes from
   `llvm_version.txt`.
4. Optional: run the **Upload Python Package** workflow on `main` to upload the wheels to TestPyPI.
5. Publish the draft release. The workflow tests the wheels again, attaches them to the release,
   adds build provenance attestations, and uploads them to PyPI with trusted publishing.

Wheels of other versions in `sources.json` (older LLVM majors) have no GitHub release: run
**Upload Python Package** on `main` with those versions, for example
`12.0.1 13.0.1 14.0.6 15.0.7 16.0.6 17.0.6 18.1.8 19.1.7 20.1.8 21.1.8 22.1.8`, and check
**pypi**.
