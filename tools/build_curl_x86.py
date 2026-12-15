"""Build the reviewed 32-bit curl_cffi wheel in an isolated Windows environment."""

import argparse
import base64
from hashlib import sha256
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit
from urllib.request import urlopen
from zipfile import ZipFile, ZipInfo

LOCK = Path(__file__).with_name("curl-x86.lock.json")
PACKAGE = "curl_cffi-0.17.1"
TAG = "cp312-cp312-win32"
DLL = "libcurl-impersonate.dll"
PYTHON = [sys.executable, "-I", "-B"]


def verified_input(pin, work, cache):
    """Copy even cached inputs to private scratch. Consume only the verified copy."""
    url = urlsplit(pin["url"])
    if url.scheme != "https" or url.hostname not in {"github.com", "files.pythonhosted.org"}:
        raise ValueError("Unexpected build input origin")
    target = work / Path(url.path).name
    digest = sha256()
    with ((cache / target.name).open("rb") if cache else urlopen(pin["url"], timeout=180)) as source:
        with target.open("xb") as out:
            while chunk := source.read(1024 * 1024):
                if out.tell() + len(chunk) > pin["size"]:
                    raise ValueError(f"Oversized build input: {target.name}")
                out.write(chunk)
                digest.update(chunk)
    if target.stat().st_size != pin["size"] or digest.hexdigest() != pin["sha256"]:
        raise ValueError(f"Build input checksum mismatch: {target.name}")
    return target


def install(work, *requirements):
    subprocess.run([*PYTHON, "-m", "pip", "--isolated", "--disable-pip-version-check", "install",
                    "--no-index", "--no-deps", "--no-cache-dir", "--force-reinstall",
                    "--only-binary=:all:", "--find-links", work, *requirements], check=True)


def build_binding(work, files):
    for key in ("curl_cffi", "libcurl"):
        with tarfile.open(files[key], "r:gz") as archive:
            if any(not (item.isfile() or item.isdir()) for item in archive):
                raise ValueError(f"Unexpected archive member in {key}")
            archive.extractall(work, filter="data")
    with ZipFile(files["ziglang"]) as compiler:
        for name in compiler.namelist():
            if name.startswith("ziglang/"):
                compiler.extract(name, work)
    source = work / PACKAGE
    library = work / "lib" / DLL
    # Upstream's build script would download the DLL if it were absent.
    if not library.is_file():
        raise ValueError("Missing pinned i686 library")
    env = dict(os.environ, IMPERSONATE_BUILD_DIR=str(library.parent), IMPERSONATE_LINK_TYPE="dynamic",
               CURL_CFFI_TARGET_MACHINE="AMD64", CURL_CFFI_TARGET_POINTER_SIZE="32",
               ZIG_GLOBAL_CACHE_DIR=str(work / "global"), ZIG_LOCAL_CACHE_DIR=str(work / "local"))
    subprocess.run([*PYTHON, "-c", "import sys; sys.path.insert(0, '.'); "
                    "from scripts.build import ffibuilder; ffibuilder.emit_c_code('binding.c')"],
                   cwd=source, env=env, check=True)
    python = Path(sys.base_prefix)
    subprocess.run([work / "ziglang/zig.exe", "cc", "-target", "x86-windows-gnu", "-shared",
                    "-s", "-O2", "-DPy_NO_LINK_LIB", "-I" + str(python / "include"), "-Iinclude",
                    "-Iffi", "-I" + str(work / "include"), "binding.c", "ffi/shim.c",
                    python / "libs/python312.lib", library, "-o", work / "_wrapper.pyd"],
                   cwd=source, env=env, check=True)


def native_bytes(path):
    data = path.read_bytes()
    pe = int.from_bytes(data[60:64], "little")
    if not data.startswith(b"MZ") or data[pe:pe + 6] != b"PE\0\0\x4c\x01":
        raise ValueError(f"Expected x86 PE file: {path.name}")
    return data


def wheel_entries(work):
    source = work / PACKAGE
    dist = PACKAGE + ".dist-info/"
    entries = {p.relative_to(source).as_posix(): p.read_bytes()
               for p in (source / "curl_cffi").rglob("*") if p.suffix in {".py", ".typed"}}
    entries["curl_cffi/_wrapper.pyd"] = native_bytes(work / "_wrapper.pyd")
    entries["curl_cffi/" + DLL] = native_bytes(work / "lib" / DLL)
    entries[dist + "METADATA"] = (source / "PKG-INFO").read_bytes()
    entries[dist + "licenses/LICENSE"] = (source / "LICENSE").read_bytes()
    entries[dist + "licenses/zig/LICENSE"] = (work / "ziglang/LICENSE").read_bytes()
    entries[dist + "licenses/mingw/COPYING"] = (work / "ziglang/lib/libc/mingw/COPYING").read_bytes()
    entries[dist + "entry_points.txt"] = b"[console_scripts]\ncurl-cffi = curl_cffi.cli:main\n"
    entries[dist + "WHEEL"] = (
        f"Wheel-Version: 1.0\nGenerator: Limdex\nRoot-Is-Purelib: false\nTag: {TAG}\n").encode()
    return entries


def write_wheel(work, entries, expected):
    """Use stable member order, permissions, timestamps and uncompressed bytes."""
    wheel = work / f"{PACKAGE}-{TAG}.whl"
    record = PACKAGE + ".dist-info/RECORD"
    rows = []
    with ZipFile(wheel, "x") as archive:
        for name, data in sorted(entries.items()):
            digest = base64.urlsafe_b64encode(sha256(data).digest()).rstrip(b"=").decode()
            rows.append(f"{name},sha256={digest},{len(data)}\n")
            archive.writestr(ZipInfo(name), data)
        archive.writestr(ZipInfo(record), "".join(rows) + record + ",,\n")
    digest = sha256(wheel.read_bytes()).hexdigest()
    if digest != expected:
        raise ValueError(f"Unreviewed wheel SHA-256: {digest}")
    print(f"{wheel.name} SHA-256 {digest}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, help="Read all six pinned inputs from an offline directory")
    args = parser.parse_args()
    if (sys.platform != "win32" or sys.version_info[:3] != (3, 12, 16)
            or struct.calcsize("P") != 4 or sys.prefix == sys.base_prefix):
        raise SystemExit("Use the x86 release virtual environment on a 64-bit Windows build host.")
    lock = json.loads(LOCK.read_bytes())
    with TemporaryDirectory(prefix="market-x86-") as folder:
        work = Path(folder)
        files = {key: verified_input(pin, work, args.cache) for key, pin in lock["inputs"].items()}
        install(work, "cffi", "pycparser", "certifi")
        build_binding(work, files)
        write_wheel(work, wheel_entries(work), lock["wheel_sha256"])
        install(work, "curl_cffi==0.17.1")
    subprocess.run([*PYTHON, "-c", "import curl_cffi; curl_cffi.Curl().close(); "
                    "print(curl_cffi.__version__, curl_cffi.__curl_version__)"], check=True)


if __name__ == "__main__":
    main()
