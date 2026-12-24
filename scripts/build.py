import json
import os
import re
import shutil
import subprocess
import time
import zipfile
from pathlib import Path

from common import ROOT, capture, run, save, sha
from install import download

DIST = ROOT / "dist"


def cmake_flags(target, lto):
    cc, cxx, ar, arch, opt = {
        "msvc": ("cl", "cl", "lib", "/arch:AVX2", "/GL"),
        "clang-cl": ("clang-cl", "clang-cl", "llvm-lib", "/clang:-march=x86-64-v3", "-flto=thin"),
        "mingw-gcc": ("gcc", "g++", "gcc-ar", "-march=x86-64-v3", "-flto"),
        "llvm-mingw": ("clang", "clang++", "llvm-ar", "-march=x86-64-v3", "-flto=thin"),
    }[target]
    compile_flags = arch + (" " + opt if lto else "")
    link = ""
    flags = ["-DCMAKE_BUILD_TYPE=Release"]
    if target in ("msvc", "clang-cl"):
        flags.append("-DCMAKE_MSVC_RUNTIME_LIBRARY=MultiThreaded")
        if target == "clang-cl":
            flags.append("-DCMAKE_LINKER_TYPE=LLD")
        elif lto:
            link = "/LTCG"
    else:
        link = "-static" + (" " + opt if lto else "")
        if target == "llvm-mingw":
            link += " -fuse-ld=lld"
        flags.append("-DCMAKE_RANLIB=" + ("gcc-ranlib" if target == "mingw-gcc" else "llvm-ranlib"))
    flags += [f"-DCMAKE_C_COMPILER={cc}", f"-DCMAKE_CXX_COMPILER={cxx}",
              f"-DCMAKE_AR={ar}", f"-DCMAKE_C_FLAGS={compile_flags}",
              f"-DCMAKE_CXX_FLAGS={compile_flags}", f"-DCMAKE_EXE_LINKER_FLAGS={link}"]
    return flags


def extract_qt(archive, src):
    # Keep the short source prefix and the same exclusions as the tar.xz build.
    started = time.monotonic()
    staging = archive.parent
    free = shutil.disk_usage(staging).free
    print(f"Extracting {archive} to {src} with 7-Zip", flush=True)
    args = ["7z", "x", "-y", "-xr!qtwebengine", "-xr!qtquick3d", archive, f"-o{staging}"]
    with subprocess.Popen(args) as process:
        while True:
            try:
                code = process.wait(timeout=30)
                break
            except subprocess.TimeoutExpired:
                elapsed = time.monotonic() - started
                remaining = shutil.disk_usage(staging).free
                print(f"Extracting Qt: {elapsed:.0f}s, disk usage change {(free-remaining)/2**20:.0f} MiB, "
                      f"{remaining/2**30:.1f} GiB free", flush=True)
        if code:
            raise subprocess.CalledProcessError(code, args)
    root = staging / archive.stem
    if not (root / "configure.bat").is_file() or not (root / "qtbase/CMakeLists.txt").is_file():
        raise ValueError(f"Unexpected Qt ZIP layout in {root}")
    root.rename(src)
    print(f"Qt extracted in {time.monotonic() - started:.1f}s", flush=True)


def qt(plan, target, installed):
    src, build, sdk, test = map(Path, ["C:/src", "C:/b", "C:/sdk", "C:/verify"])
    for folder in (build, sdk, test):
        folder.mkdir()
    archive = Path("C:/tc") / plan["source"]["url"].split("/")[-1]
    download(plan["source"], archive)
    extract_qt(archive, src)
    archive.unlink()
    flags = cmake_flags(target, plan["lto"])
    args = ["-release", "-static", "-prefix", sdk.as_posix(), "-nomake", "examples",
            "-nomake", "tests", "-submodules", ",".join(plan["modules"]),
            "-schannel", "-qt-sqlite", "-sql-sqlite"]
    if target in ("msvc", "clang-cl"):
        args += ["-static-runtime"]
    run(src / "configure.bat", *args, "--", *flags, "-DCMAKE_JOB_POOLS=link=1",
        "-DCMAKE_JOB_POOL_LINK=link", "-DCMAKE_EXPORT_COMPILE_COMMANDS=ON",
        cwd=build, env=dict(os.environ, CMAKE_GENERATOR="Ninja"))
    # Check the actual generated commands, including options that Qt may override.
    commands = json.loads((build / "compile_commands.json").read_bytes())
    core = next(entry["command"] for entry in commands if Path(entry["file"]).name == "qcoreapplication.cpp")
    del commands
    for flag in next(arg for arg in flags if arg.startswith("-DCMAKE_CXX_FLAGS=")).split("=", 1)[1].split():
        if flag not in core:
            raise ValueError(f"Missing Qt Core compiler flag: {flag}")
    run("cmake", "--build", build, "--parallel", "4")
    run("cmake", "--install", build)
    # Release build trees can be larger than the entire installed SDK.
    # Keep them for diagnosis until the install succeeds.
    if build.resolve() == Path("C:/b") and os.getenv("RUNNER_ENVIRONMENT") == "github-hosted":
        shutil.rmtree(build)
    for module in plan["modules"]:
        folder = src / module / "LICENSES"
        if folder.exists():
            shutil.copytree(folder, sdk / "licenses" / module, dirs_exist_ok=True)
    info = dict(**plan, target=target, installed=installed["info"], configure=args, flags=flags,
                cmake=capture("cmake", "--version").splitlines()[0], ninja=capture("ninja", "--version"))
    info["tools"] = installed["tools"]
    save(sdk / "build-info.json", info)
    save(sdk / "toolchain.lock.json", {"tools": installed["tools"]})
    isa = "avx2" if target == "msvc" else "v3"
    opt = ("thinlto" if target in ("clang-cl", "llvm-mingw") else "lto") if plan["lto"] else "no-lto"
    version = installed["tools"][target]["version"]
    name = f"qt-{plan['version']}-{plan['profile']}-win-x64-{isa}-{target}-{version}-static-{opt}.7z"
    archive = DIST / name
    run("7z", "a", "-mx5", "-v1900m", archive, ".", cwd=sdk)
    archive = Path(str(archive) + ".001")
    # Keep the original install prefix unavailable during the consumer build.
    sdk.rename(Path("C:/original-sdk"))
    run("7z", "x", archive, f"-o{test}")
    run("cmake", "-G", "Ninja", "-S", ROOT / "packages/qt/tests", "-B", test / "app",
        *flags, f"-DCMAKE_PREFIX_PATH={test.as_posix()}", f"-DPROFILE={plan['profile']}")
    run("cmake", "--build", test / "app", "--verbose")
    exe = test / "app/smoke.exe"
    run(exe)
    if target == "msvc":
        imports = capture("dumpbin", "/dependents", exe)
    elif target == "mingw-gcc":
        imports = capture("objdump", "-p", exe)
    else:
        imports = capture("llvm-objdump", "-p", exe)
    if re.search(r"(Qt6\w+|libgcc\S*|libstdc\+\+\S*|libwinpthread\S*|libc\+\+|msvcp14\w*|vcruntime14\w*)\.dll", imports, re.I):
        raise ValueError("Unexpected dynamic dependency:\n" + imports)
    if not (DIST / (name + ".002")).exists():
        archive.rename(DIST / name)
    return info


def skiasharp(plan, target, installed):
    for prefix in ("SkiaSharp", "HarfBuzzSharp"):
        file = ROOT / (os.environ[prefix + "Name"] + ".7z")
        run("7z", "t", file)
        shutil.copy(file, DIST)
    package = ROOT / (os.environ["PackageName"] + ".nupkg")
    with zipfile.ZipFile(package) as z:
        for lib in ("skia", "SkiaSharp", "libHarfBuzzSharp"):
            if z.getinfo(f"runtimes/win-x64/native/{lib}.lib").file_size == 0:
                raise ValueError(lib)
    shutil.copy(package, DIST)
    return dict(**plan, target=target, installed=installed["info"])


if __name__ == "__main__":
    plan = json.loads(Path("plan.json").read_text())
    installed = json.loads(Path("installed.json").read_text())
    target = os.environ["TARGET"]
    DIST.mkdir()
    info = {"qt": qt, "skiasharp": skiasharp}[plan["package"]](plan, target, installed)
    info["tools"] = installed["tools"]
    info["assets"] = {p.name: sha(p) for p in DIST.iterdir()}
    save(DIST / f"{target}.json", info)
