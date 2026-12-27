"""Qt build experiments. Keep compatibility flags local to the smoke link."""
import ctypes
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from common import ROOT, run
from diagnostics import mark, record
from diagnostics.artifacts import inventory


def jobs(setting):
    if setting != "auto":
        return int(setting)
    # MEMORYSTATUSEX starts with two DWORDs followed by seven ULONGLONGs.
    mem = (ctypes.c_uint64 * 8)()
    mem[0] = ctypes.sizeof(mem)
    if os.name != "nt" or not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(mem)):
        return min(os.cpu_count() or 1, 4)
    return max(1, min(os.cpu_count() or 1, (mem[2] - 2 * 2**30) // (3 * 2**30)))


def configure_storage(work, mode):
    free = shutil.disk_usage(work).free
    compression = {}
    for name in ("b", "sdk", "verify"):
        folder = work / name
        folder.mkdir()
        enable = mode == "on" or (mode == "auto" and name == "b" and free < 96 * 2**30)
        if enable or getattr(folder.stat(), "st_file_attributes", 0) & 0x800:
            if subprocess.run(["compact.exe", "/C" if enable else "/U", "/Q", folder]).returncode:
                print(f"::warning::Cannot change compression on {folder}")
        compression[name] = bool(getattr(folder.stat(), "st_file_attributes", 0) & 0x800)
    record("settings", "ntfs", compression)
    print(f"Free {free/2**30:.1f} GiB, NTFS compression {compression}")


def probe_failure(output):
    errors = [line for line in output.splitlines() if "multiple definition" in line]
    return bool(errors) and all(
        line.count("(symbol from plugin):(.gnu.linkonce.t._ZN1XD0Ev[") == 2
        and re.search(r"multiple definition of .(?:non-virtual thunk to )?X::~X\(\)", line)
        for line in errors
    )


def gcc_probe(work):
    mark("toolchain.probe")
    src = ROOT / "packages/qt/tests/gcc-probe"
    with tempfile.TemporaryDirectory(dir=work) as temp:
        exe = Path(temp) / "probe.exe"
        cmd = ["g++", "-O3", "-flto=auto", "-Wa,-mbig-obj", src / "factory.cpp", src / "main.cpp", "-o", exe]
        result = subprocess.run(cmd, cwd=temp, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, errors="replace")
        affected = bool(result.returncode)
        if affected:
            print(result.stdout, flush=True)
            if not probe_failure(result.stdout):
                result.check_returncode()
            run(*cmd, "-Wl,--allow-multiple-definition", cwd=temp)
            print("::warning::GCC LTO probe reproduced thunk duplicates. Relaxing smoke link only.")
        run(exe, cwd=temp)
        record("settings", "gcc_probe", "affected" if affected else "passed")
        return affected


def archive_sdk(sdk, archive, test, setting, fast):
    level = (1 if fast else 5) if setting in ("auto", "compare") else int(setting)
    record("settings", "archive_level", level)
    mark("sdk.inventory")
    sizes = inventory(sdk)
    record("artifact-sizes", "sdk", sizes)
    raw = sizes["total"]["bytes"]

    def compress(dest, mx, stage):
        mark(stage)
        start = time.monotonic()
        run("7z", "a", f"-mx{mx}", "-v1900m", dest, ".", cwd=sdk)
        elapsed = time.monotonic() - start
        parts = list(dest.parent.glob(dest.name + ".*"))
        size = sum(p.stat().st_size for p in parts)
        return dict(bytes=size, parts=len(parts), ratio=round(raw/size, 3),
                    compress_s=round(elapsed, 3), compress_mib_s=round(raw/2**20/elapsed, 2))

    def extract(dest, folder, mx, stage, data):
        mark(stage)
        start = time.monotonic()
        run("7z", "x", str(dest) + ".001", f"-o{folder}")
        elapsed = time.monotonic() - start
        data.update(extract_s=round(elapsed, 3), extract_mib_s=round(raw/2**20/elapsed, 2))
        record("archive-benchmark", f"mx{mx}", data)
        print(f"7z mx{mx} {data}", flush=True)

    if setting == "compare":
        for mx in (1, 3, 5):
            if mx == level:
                continue
            with tempfile.TemporaryDirectory(dir=sdk.parent) as tmp:
                dest = Path(tmp) / "test.7z"
                data = compress(dest, mx, f"benchmark.mx{mx}.compress")
                extract(dest, Path(tmp) / "test", mx, f"benchmark.mx{mx}.extract", data)
    data = compress(archive, level, "compress")
    sdk.rename(sdk.parent / "original-sdk")
    extract(archive, test, level, "extract", data)
    if data["parts"] == 1:
        Path(str(archive) + ".001").rename(archive)
