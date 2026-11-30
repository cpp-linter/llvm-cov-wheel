"""Hatchling build hooks that package llvm-cov and llvm-profdata as a wheel.

The binaries come from the cpp-linter/clang-tools-static-binaries releases,
unchanged. sources.json pins the SHA-512 of every file this repository can
package; the build refuses a download that does not match.

The metadata hook downloads and checks the files for one LLVM version and one
platform and stages them in upstream/. The build hook hands the binaries to
hatchling as shared scripts, so pip and uv install them unchanged into the
environment's bin/ (Scripts\\ on Windows), with no Python wrapper in between.

The wheel version comes from llvm_version.txt, or from LLVM_VERSION when it is
set. Pick the platform with LLVM_PLATFORM (one of `python hatch_build.py
platforms`); without it, the platform of the build machine is used:

    LLVM_VERSION=18.1.8 LLVM_PLATFORM=windows-amd64 python -m build --wheel

`python hatch_build.py update` adds the newest release of every LLVM major
version from the static binaries' index.json to sources.json.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform as host
import re
import shutil
import struct
import sys
import time
import urllib.request
from pathlib import Path
from typing import NamedTuple

ROOT = Path(__file__).resolve().parent
# Files for the wheel being built; pyproject.toml takes the license from here.
STAGE = ROOT / "upstream"
CACHE = ROOT / ".cache" / "downloads"
SOURCES = ROOT / "sources.json"
VERSION_FILE = ROOT / "llvm_version.txt"
REPOSITORY = "cpp-linter/clang-tools-static-binaries"
DOWNLOAD_URL = f"https://github.com/{REPOSITORY}/releases/download/{{tag}}/{{name}}"
INDEX_URL = "https://cpp-linter.github.io/clang-tools-static-binaries/index.json"
# The tools in the wheel. The first one names the package.
TOOLS = ["llvm-cov", "llvm-profdata"]
LICENSE_FILE = "LICENSE.TXT"
# The oldest LLVM major version that `update` adds to sources.json.
MIN_MAJOR = 12


class Platform(NamedTuple):
    name: str  # platform name in the static binaries release
    tag: str  # wheel platform tag; {macos} is filled in from the binary
    check: str  # expected binary format, see check_binary()


# The Linux binaries are fully static, so one wheel serves glibc and musl
# distributions alike. The macOS tag carries the minimum macOS version that
# the binaries declare.
PLATFORMS = [
    Platform(
        "linux-amd64",
        "manylinux_2_17_x86_64.manylinux2014_x86_64.musllinux_1_1_x86_64",
        "elf-x86_64",
    ),
    Platform(
        "linux-arm64",
        "manylinux_2_17_aarch64.manylinux2014_aarch64.musllinux_1_1_aarch64",
        "elf-aarch64",
    ),
    Platform("macos-amd64", "macosx_{macos}_x86_64", "macho-x86_64"),
    Platform("macos-arm64", "macosx_{macos}_arm64", "macho-arm64"),
    Platform("windows-amd64", "win_amd64", "pe-x86_64"),
    Platform("windows-arm64", "win_arm64", "pe-arm64"),
]


def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def http_get(url: str) -> bytes:
    headers = {"User-Agent": "cpp-linter-llvm-cov-wheel"}
    last_error: Exception | None = None
    for attempt in range(4):
        try:
            with urllib.request.urlopen(
                urllib.request.Request(url, headers=headers), timeout=120
            ) as resp:
                return resp.read()
        except OSError as exc:  # network hiccup (URLError, timeout): retry with backoff
            last_error = exc
            time.sleep(2 ** (attempt + 1))
    raise RuntimeError(f"failed to download {url}: {last_error}")


# --- versions and sources ---------------------------------------------------


def wheel_version() -> str:
    """The wheel version: LLVM_VERSION, else llvm_version.txt."""
    version = os.environ.get("LLVM_VERSION") or VERSION_FILE.read_text().strip()
    if not re.fullmatch(r"\d+\.\d+\.\d+(\.[1-9]\d*)?", version):
        raise ValueError(
            f"bad version {version!r}: expected the LLVM version, e.g. 23.1.6, "
            "or the LLVM version and a packaging revision, e.g. 23.1.6.1"
        )
    return version


def llvm_version(version: str) -> str:
    """The LLVM version inside a wheel version: 23.1.6.1 -> 23.1.6."""
    return ".".join(version.split(".")[:3])


def load_sources() -> dict:
    return json.loads(SOURCES.read_text(encoding="utf-8"))


def source_entry(llvm: str) -> dict:
    versions = load_sources()["versions"]
    if llvm not in versions:
        raise ValueError(
            f"LLVM {llvm} is not in sources.json; run `python hatch_build.py update`"
            f" (known: {', '.join(versions)})"
        )
    return versions[llvm]


def file_name(tool: str, llvm: str, platform: Platform) -> str:
    exe = ".exe" if platform.name.startswith("windows") else ""
    return f"{tool}-{llvm.split('.')[0]}_{platform.name}{exe}"


def download_verified(tag: str, name: str, sha512: str) -> bytes:
    """Download a release file once, and check it against its pinned SHA-512."""
    path = CACHE / tag / name
    if not path.is_file():
        log(f"downloading {tag}/{name}")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(http_get(DOWNLOAD_URL.format(tag=tag, name=name)))
    data = path.read_bytes()
    digest = hashlib.sha512(data).hexdigest()
    if digest != sha512:
        path.unlink()
        raise ValueError(
            f"{tag}/{name}: SHA-512 {digest} does not match sources.json ({sha512})"
        )
    log(f"  SHA-512 OK: {tag}/{name}")
    return data


# --- binary checks ----------------------------------------------------------


def check_binary(data: bytes, expected: str) -> str | None:
    """Fail if a file is not a binary for the expected platform.

    Returns the minimum macOS version ("11_0") of a Mach-O binary.
    """
    kind, _, arch = expected.partition("-")
    if kind == "elf":
        machines = {"x86_64": 62, "aarch64": 183}
        if data[:4] != b"\x7fELF":
            raise ValueError("not an ELF file")
        machine = struct.unpack("<H", data[18:20])[0]
        if machine != machines[arch]:
            raise ValueError(f"ELF machine {machine}, expected {expected}")
        if b"/lib/ld-" in data[:4096] or b"/lib64/ld-" in data[:4096]:
            raise ValueError("expected a static binary, found a program interpreter")
        return None
    if kind == "macho":
        cpus = {"x86_64": 0x01000007, "arm64": 0x0100000C}
        if data[:4] != b"\xcf\xfa\xed\xfe":
            raise ValueError("not a 64-bit Mach-O binary")
        if struct.unpack("<I", data[4:8])[0] != cpus[arch]:
            raise ValueError(f"not an {arch} Mach-O binary")
        ncmds = struct.unpack("<I", data[16:20])[0]
        offset = 32
        for _ in range(ncmds):
            cmd, size = struct.unpack("<II", data[offset : offset + 8])
            if cmd == 0x32:  # LC_BUILD_VERSION: platform, minos, ...
                minos = struct.unpack("<I", data[offset + 12 : offset + 16])[0]
                return f"{minos >> 16}_{(minos >> 8) & 0xFF}"
            if cmd == 0x24:  # LC_VERSION_MIN_MACOSX: version, sdk
                minos = struct.unpack("<I", data[offset + 8 : offset + 12])[0]
                return f"{minos >> 16}_{(minos >> 8) & 0xFF}"
            offset += size
        raise ValueError("Mach-O binary declares no minimum macOS version")
    if kind == "pe":
        machines = {"x86_64": 0x8664, "arm64": 0xAA64}
        if data[:2] != b"MZ":
            raise ValueError("not a PE file")
        pe = struct.unpack("<I", data[0x3C:0x40])[0]
        if (
            data[pe : pe + 4] != b"PE\0\0"
            or struct.unpack("<H", data[pe + 4 : pe + 6])[0] != machines[arch]
        ):
            raise ValueError(f"not an {arch} PE file")
        return None
    raise ValueError(f"unknown check {expected}")


# --- platforms --------------------------------------------------------------


def host_platform() -> Platform:
    machine = host.machine().lower()
    arch = "arm64" if machine in ("arm64", "aarch64") else "amd64"
    if sys.platform == "darwin":
        name = f"macos-{arch}"
    elif sys.platform == "win32":
        name = f"windows-{arch}"
    elif sys.platform.startswith("linux") and machine in ("x86_64", "aarch64"):
        name = f"linux-{arch}"
    else:
        name = f"{sys.platform}-{machine}"
    return get_platform(name)


def get_platform(name: str) -> Platform:
    for platform in PLATFORMS:
        if platform.name == name:
            return platform
    choices = ", ".join(p.name for p in PLATFORMS)
    raise ValueError(f"no static binaries for {name!r}; choose one of {choices}")


def selected_platform() -> Platform:
    name = os.environ.get("LLVM_PLATFORM")
    return get_platform(name) if name else host_platform()


def stage(platform: Platform, llvm: str) -> str:
    """Put the binaries and the license in STAGE; return the wheel's platform tag."""
    entry = source_entry(llvm)
    tag, files = entry["tag"], entry["files"][platform.name]
    binaries: dict[str, bytes] = {}
    macos: set[str] = set()
    for tool in TOOLS:
        name = file_name(tool, llvm, platform)
        data = download_verified(tag, name, files[tool])
        minimum = check_binary(data, platform.check)
        if minimum:
            macos.add(minimum)
        binaries[tool] = data
    license_text = download_verified(tag, LICENSE_FILE, entry["license"])

    shutil.rmtree(STAGE, ignore_errors=True)
    (STAGE / "bin").mkdir(parents=True)
    exe = ".exe" if platform.name.startswith("windows") else ""
    for tool, data in binaries.items():
        path = STAGE / "bin" / f"{tool}{exe}"
        path.write_bytes(data)
        path.chmod(0o755)
    (STAGE / LICENSE_FILE).write_bytes(license_text)

    if "{macos}" not in platform.tag:
        return platform.tag
    # A wheel can only claim the newest minimum of all its binaries.
    newest = max(macos, key=lambda v: tuple(map(int, v.split("_"))))
    major = newest.split("_")[0]
    # Since macOS 11 the minor version is not part of the wheel tag.
    return platform.tag.format(macos=f"{major}_0" if int(major) >= 11 else newest)


# --- sources.json -----------------------------------------------------------


def update_sources() -> list[str]:
    """Add the newest release of each LLVM major in index.json to sources.json.

    Entries already in sources.json stay as they are: the static binaries
    releases are immutable, so a pinned file never changes. Returns the
    LLVM versions that were added.
    """
    index = json.loads(http_get(INDEX_URL))
    sources = load_sources() if SOURCES.is_file() else {"versions": {}}
    added = []
    for major, release in index["versions"].items():
        if int(major) < MIN_MAJOR or release["version"] in sources["versions"]:
            continue
        # Cross-check the index against the SHA512SUMS of the release itself.
        sums = {}
        for line in http_get(release["sha512sums_url"]).decode().splitlines():
            if line.strip():
                digest, name = line.split()
                sums[name.lstrip("*")] = digest.lower()
        files: dict[str, dict[str, str]] = {}
        for platform in PLATFORMS:
            files[platform.name] = {}
            for tool in TOOLS:
                entry = release["tools"][tool][platform.name]
                if sums.get(entry["name"]) != entry["sha512"]:
                    raise ValueError(
                        f"{release['tag']}: SHA512SUMS disagrees on {entry['name']}"
                    )
                files[platform.name][tool] = entry["sha512"]
        if sums.get(LICENSE_FILE) != release["license"]["sha512"]:
            raise ValueError(
                f"{release['tag']}: SHA512SUMS disagrees on {LICENSE_FILE}"
            )
        sources["versions"][release["version"]] = {
            "tag": release["tag"],
            "license": release["license"]["sha512"],
            "files": files,
        }
        added.append(release["version"])

    def key(version: str) -> tuple[int, ...]:
        return tuple(int(part) for part in version.split("."))

    sources = {
        "comment": (
            "SHA-512 of the files packaged from the cpp-linter/clang-tools-static-"
            "binaries releases, from its index.json. Written by "
            "`python hatch_build.py update`."
        ),
        "tools": TOOLS,
        "versions": dict(
            sorted(sources["versions"].items(), key=lambda kv: key(kv[0]), reverse=True)
        ),
    }
    SOURCES.write_text(json.dumps(sources, indent=2) + "\n", encoding="utf-8")
    return added


# --- hatchling hooks --------------------------------------------------------

try:
    from hatchling.builders.hooks.plugin.interface import BuildHookInterface
    from hatchling.metadata.plugin.interface import MetadataHookInterface
except ImportError:  # running as a script
    BuildHookInterface = MetadataHookInterface = object  # type: ignore[assignment,misc]


class CustomMetadataHook(MetadataHookInterface):  # type: ignore[misc,valid-type]
    """Set the version and stage the files before hatchling reads `license-files`."""

    def update(self, metadata: dict) -> None:
        version = wheel_version()
        platform = selected_platform()
        log(f"{TOOLS[0]} {version} for {platform.name}")
        metadata["version"] = version
        tag = stage(platform, llvm_version(version))
        (STAGE / "TAG").write_text(tag)


class CustomBuildHook(BuildHookInterface):  # type: ignore[misc,valid-type]
    """Put the staged binaries into the wheel."""

    def initialize(self, version: str, build_data: dict) -> None:
        if self.target_name != "wheel":
            raise RuntimeError(f"{TOOLS[0]} is published as wheels only")
        tag_file = STAGE / "TAG"
        if not tag_file.is_file():
            raise RuntimeError(f"{tag_file} is missing; the metadata hook did not run")
        build_data["pure_python"] = False
        build_data["tag"] = f"py3-none-{tag_file.read_text()}"
        for binary in sorted((STAGE / "bin").iterdir()):
            build_data["shared_scripts"][str(binary)] = binary.name


def main(argv: list[str]) -> int:
    if argv == ["platforms"]:
        print("\n".join(p.name for p in PLATFORMS))
    elif argv == ["versions"]:
        print("\n".join(load_sources()["versions"]))
    elif argv == ["update"]:
        added = update_sources()
        print("\n".join(added))
    else:
        print(
            "usage: python hatch_build.py platforms | versions | update",
            file=sys.stderr,
        )
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
