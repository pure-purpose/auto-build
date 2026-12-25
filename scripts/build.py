import json
import os
import re
import shutil
import subprocess
import time
import zipfile
from collections import Counter
from pathlib import Path

from common import ROOT, capture, run, save, sha
from install import download
from qt_source import prepare_sources, sdk_options, verify_tools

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


def extract_qt(archive, src, modules):
    started = time.monotonic()
    staging = archive.parent
    free = shutil.disk_usage(staging).free
    print(f"Extracting {archive} to {src} with 7-Zip", flush=True)
    # Only exclude top-level repositories. Nested qt* directories can be dependencies.
    with zipfile.ZipFile(archive) as z:
        repos = {name.split("/")[1] for name in z.namelist()
                 if name.startswith(archive.stem + "/qt") and name.count("/") >= 2}
    excludes = [f"-x!{archive.stem}/{name}" for name in sorted(repos.difference(modules))]
    args = ["7z", "x", "-y", *excludes, archive, f"-o{staging}"]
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


def build_directory():
    # GitHub Windows images can have a separate workspace volume.
    drives = sorted({Path("C:/"), Path(ROOT.anchor)})
    for drive in drives:
        print(f"{drive} has {shutil.disk_usage(drive).free/2**30:.1f} GiB free", flush=True)
    return max(drives, key=lambda d: shutil.disk_usage(d).free) / "b"


def report_sizes(build):
    sizes = Counter()
    libraries = []
    for folder, _, files in os.walk(build):
        for name in files:
            path = Path(folder) / name
            ext = path.suffix.lower()
            if ext not in {".obj", ".lib", ".a", ".pch", ".gch", ".pdb", ".exe"}:
                continue
            try:
                size = path.stat().st_size
            except OSError:
                continue
            sizes[ext] += size
            if ext in (".lib", ".a"):
                libraries.append((size, path))
    print("Logical build sizes (before NTFS compression):", flush=True)
    for ext, size in sizes.most_common():
        print(f"{ext}: {size/2**20:.1f} MiB")
    for size, path in sorted(libraries, reverse=True)[:10]:
        print(f"{path}: {size/2**20:.1f} MiB")
    return dict(sizes)


def compile_qt(build):
    args = ["cmake", "--build", build, "--parallel", "4"]
    with subprocess.Popen(args) as proc:
        while proc.poll() is None:
            print(f"Build disk {build.drive}: {shutil.disk_usage(build).free/2**30:.1f} GiB free", flush=True)
            try:
                proc.wait(timeout=120)
            except subprocess.TimeoutExpired:
                continue
        if proc.returncode:
            raise subprocess.CalledProcessError(proc.returncode, args)


def qt(plan, target, installed):
    src, sdk, test = map(Path, ["C:/src", "C:/sdk", "C:/verify"])
    archive = Path("C:/tc") / plan["source"]["url"].split("/")[-1]
    download(plan["source"], archive)
    extract_qt(archive, src, plan["modules"])
    archive.unlink()
    patches = prepare_sources(src, plan["modules"], target, plan["lto"])
    build = build_directory()
    for folder in (build, sdk, test):
        folder.mkdir()
        # Mark only newly created directories; descendants inherit NTFS compression.
        if subprocess.run(["compact.exe", "/C", "/Q", folder]).returncode:
            print(f"::warning::Compression unavailable on {folder}")
    flags = cmake_flags(target, plan["lto"])
    options = sdk_options(plan["modules"])
    args = ["-release", "-static", "-prefix", sdk.as_posix(), "-nomake", "examples",
            "-nomake", "tests", "-submodules", ",".join(plan["modules"]),
            "-schannel", "-qt-sqlite", "-sql-sqlite"]
    if target in ("msvc", "clang-cl"):
        args.append("-static-runtime")
    if target == "msvc":
        args.append("-no-pch")
    run(src / "configure.bat", *args, "--", *flags, *options, "-DCMAKE_JOB_POOLS=link=1",
        "-DCMAKE_JOB_POOL_LINK=link", "-DCMAKE_EXPORT_COMPILE_COMMANDS=ON",
        cwd=build, env=dict(os.environ, CMAKE_GENERATOR="Ninja"))
    # Check the actual generated commands, including options that Qt may override.
    commands = json.loads((build / "compile_commands.json").read_bytes())
    if any("qlitehtml" in Path(entry["file"]).parts for entry in commands):
        raise ValueError("Unexpected Qt Assistant dependency: qlitehtml")
    core = next(entry["command"] for entry in commands if Path(entry["file"]).name == "qcoreapplication.cpp")
    del commands
    for flag in next(arg for arg in flags if arg.startswith("-DCMAKE_CXX_FLAGS=")).split("=", 1)[1].split():
        if flag not in core:
            raise ValueError(f"Missing Qt Core compiler flag: {flag}")
    try:
        compile_qt(build)
    finally:
        sizes = report_sizes(build)
    run("cmake", "--install", build)
    programs = verify_tools(sdk, plan["modules"])
    # Release build trees can be larger than the entire installed SDK.
    # Keep them for diagnosis until the install succeeds.
    if build.resolve() in (Path("C:/b"), Path(ROOT.anchor) / "b") and os.getenv("RUNNER_ENVIRONMENT") == "github-hosted":
        shutil.rmtree(build)
    for module in plan["modules"]:
        folder = src / module / "LICENSES"
        if folder.exists():
            shutil.copytree(folder, sdk / "licenses" / module, dirs_exist_ok=True)
    info = dict(**plan, target=target, installed=installed["info"], configure=args, flags=flags + options,
                patches=patches, programs=programs, build_bytes_by_extension=sizes,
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
    if target == "msvc":
        imports = capture("dumpbin", "/dependents", exe)
    elif target == "mingw-gcc":
        imports = capture("objdump", "-p", exe)
    else:
        imports = capture("llvm-objdump", "-p", exe)
    print("smoke.exe imports:", sorted(set(re.findall(r"[\w.+-]+\.dll\b", imports, re.I))), flush=True)
    if re.search(r"(Qt6\w+|libgcc\S*|libstdc\+\+\S*|libwinpthread\S*|libc\+\+|msvcp14\w*|vcruntime14\w*)\.dll", imports, re.I):
        raise ValueError("Unexpected dynamic dependency:\n" + imports)
    # Do not pick up unrelated DLLs from the runner's developer tools.
    windows = Path(os.environ["SystemRoot"])
    env = dict(os.environ, PATH=os.pathsep.join(map(str, [windows / "System32", windows])))
    try:
        run(exe, cwd=exe.parent, env=env)
    except subprocess.CalledProcessError as exc:
        print(f"smoke.exe exit: 0x{exc.returncode & 0xffffffff:08X}\n{imports}", flush=True)
        raise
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
