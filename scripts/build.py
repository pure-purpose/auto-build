import json
import os
import re
import shutil
import statistics
import subprocess
import time
import zipfile
from pathlib import Path

from common import ROOT, capture, run, save, sha
from install import download
from qt_source import prepare_sources
from qt_host import restore
from diagnostics import mark, record, ninja
from diagnostics.artifacts import inventory
from qt_performance import archive_sdk, configure_storage, executable_sizes, gcc_probe, jobs, gcc_link_env

DIST = Path(os.environ.get("AB_DIST", ROOT / "dist"))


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


def report_sizes(build):
    data = inventory(build)
    record("artifact-sizes", "build", data)
    record("ninja-stats", "build", ninja.inspect(build))
    sizes = {k: v["bytes"] for k, v in data["extensions"].items()
             if k in {".obj", ".lib", ".a", ".pch", ".gch", ".pdb", ".exe"}}
    print("Logical build sizes (before NTFS compression):", flush=True)
    for ext, size in sizes.items():
        print(f"{ext}: {size/2**20:.1f} MiB")
    for size, path in data["largest"].get("libraries", [])[:10]:
        print(f"{path}: {size/2**20:.1f} MiB")
    return dict(sizes)


def compile_qt(build, env, parallel):
    args = ["cmake", "--build", build, "--parallel", str(parallel)]
    with subprocess.Popen(args, env=env) as proc:
        while proc.poll() is None:
            print(f"Build disk {build.drive}: {shutil.disk_usage(build).free/2**30:.1f} GiB free", flush=True)
            try:
                proc.wait(timeout=120)
            except subprocess.TimeoutExpired:
                continue
        if proc.returncode:
            raise subprocess.CalledProcessError(proc.returncode, args)


def preset_env(work, plan, target):
    static = plan["runtime"] == "static"
    microsoft = target in ("msvc", "clang-cl")
    pch = {"msvc": plan.get("msvc_pch", False), "mingw-gcc": plan.get("gcc_pch", True)}.get(target, True)
    return dict(os.environ, AB_ROOT=work.as_posix(), AB_PROFILE=plan["profile"],
                AB_LLVM_LTO=plan.get("llvm_lto", "thin"),
                AB_DISABLE_PCH="OFF" if pch else "ON",
                AB_PRESETS_DIR=(ROOT / "cmake/presets").as_posix(),
                AB_VERSION=plan["version"], AB_LTO="ON" if plan["lto"] else "OFF",
                AB_CRT_SUFFIX="" if static else "DLL",
                AB_STATIC_CRT="ON" if microsoft and static else "OFF",
                AB_MINGW_RUNTIME="-static" if static else "",
                QT_HOST_PATH=(work / "host").as_posix(),
                QT_BUILD_SUBMODULES=";".join(plan["modules"]))


def verify_flags(build, target, plan):
    commands = json.loads((build / "compile_commands.json").read_bytes())
    core = next(e["command"] for e in commands if Path(e["file"]).name == "qcoreapplication.cpp")
    flags = core.split()
    isa = {"msvc": "/arch:AVX2", "clang-cl": "/clang:-march=x86-64-v3"}.get(target, "-march=x86-64-v3")
    lto = [f for f in flags if f in ("-GL", "/GL") or f.startswith("-flto")]
    if isa not in flags or bool(lto) != plan["lto"]:
        raise ValueError(f"Unexpected ISA or LTO in {core}")
    if target in ("clang-cl", "llvm-mingw") and plan["lto"]:
        expected = "-flto=" + plan.get("llvm_lto", "thin")
        if not lto or any(flag != expected for flag in lto):
            raise ValueError(f"Expected {expected} in {core}")
    result = [isa, *lto]
    if target in ("msvc", "clang-cl"):
        crt = "MT" if plan["runtime"] == "static" else "MD"
        if not any(f in ("-" + crt, "/" + crt) for f in flags):
            raise ValueError(f"Expected {crt} in {core}")
        result.append("/" + crt)
    else:
        if "-O3" not in flags:
            raise ValueError(f"Expected -O3 in {core}")
        result.append("-O3")
        if target == "mingw-gcc" and plan["lto"]:
            if "-Wa,-mbig-obj" not in flags:
                raise ValueError(f"Expected BigObj in {core}")
            result.append("-Wa,-mbig-obj")
    return result


def check_origins(work):
    seen = set()
    for line in (work / "app/origins.txt").read_text().splitlines():
        kind, path = line.split("=", 1)
        seen.add(kind)
        if not Path(path).resolve(strict=True).is_relative_to((work / kind).resolve()):
            raise ValueError(f"Unexpected {kind} input: {path}")
        print(line)
    if seen != {"host", "verify"}:
        raise ValueError("Expected both host tools and target libraries")


def known_gcc_duplicates(output):
    if "COFF object format mismatch" in output:
        return False
    errors = [line for line in output.splitlines() if "multiple definition" in line]
    for line in errors:
        sections = re.findall(r"\(symbol from plugin\):\(\.gnu\.linkonce\.t\.([^\[)]+)", line)
        if len(sections) != 2 or sections[0] != sections[1]:
            return False
        if not re.search(
            r"multiple definition of `(?:non-virtual thunk to )?"
            r"(?:QComObject<[^']+>::(?:Release|AddRef)|QAccessibleLineEdit::~QAccessibleLineEdit"
            r"|QQuickPopupWindow::~QQuickPopupWindow|QQmlPrivate::QQmlElement<QQuickWindowQmlImpl>::~QQmlElement)"
            r"\(\)'", line
        ):
            return False
    return bool(errors)


def verify_consumer(work, plan, target, env, workaround):
    project = ROOT / "packages/qt/tests"
    app = work / "app"
    mark("consumer.configure")
    options = ["-DQT_GCC_COMDAT_WORKAROUND=ON"] if workaround else []
    if target == "mingw-gcc" and plan["lto"]:
        parallel = int(env["AB_JOBS"])
        gcc_link_env(env, parallel)
        options.append(f"-DGCC_LTO_JOBS={parallel}")
    if target in ("clang-cl", "llvm-mingw") and plan["lto"] and env["AB_LLVM_LTO"] == "thin":
        options.append("-DTHINLTO_JOBS=" + env["AB_JOBS"])
    run("cmake", "--preset", "test-" + target, *options, cwd=project, env=env)
    check_origins(work)
    cmd = ["cmake", "--build", app, "--verbose"]
    mark("consumer.build")
    if target == "mingw-gcc" and plan["lto"]:
        for entry in json.loads((app / "compile_commands.json").read_bytes()):
            if "-Wa,-mbig-obj" not in entry["command"].split():
                raise ValueError(f"Missing GCC LTO BigObj option for {entry['file']}")
    if target == "mingw-gcc" and plan["lto"] and not workaround:
        result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, errors="replace", env=env)
        print(result.stdout, flush=True)
        if result.returncode:
            if not known_gcc_duplicates(result.stdout):
                result.check_returncode()
            print("::warning::Retrying GCC smoke link for known Qt COMDAT duplicates")
            mark("consumer.retry")
            log = app / ".ninja_log"
            if log.is_file():
                record("ninja-stats", "first_attempt", ninja.inspect(app))
                record("ninja-stats", "retry_offset", log.stat().st_size)
            run("cmake", "-S", project, "-B", app, "-DQT_GCC_COMDAT_WORKAROUND=ON", env=env)
            run(*cmd, env=env)
            workaround = True
    else:
        run(*cmd, env=env)
    mark("consumer.imports")
    exe = app / "smoke.exe"
    if target == "msvc":
        imports = capture("dumpbin", "/dependents", exe)
    else:
        imports = capture("objdump" if target == "mingw-gcc" else "llvm-objdump", "-p", exe)
    dlls = sorted(set(re.findall(r"[\w.+-]+\.dll\b", imports, re.I)))
    print("smoke.exe imports:", dlls, flush=True)
    runtime = r"(libgcc.*|libstdc\+\+.*|libwinpthread.*|libc\+\+.*|libunwind.*|msvcp14.*|vcruntime14.*)\.dll"
    static = plan["runtime"] == "static"
    if any(d.lower().startswith("qt6") or (static and re.fullmatch(runtime, d, re.I)) for d in dlls):
        raise ValueError(f"Unexpected dynamic dependency: {dlls}")
    windows = Path(os.environ["SystemRoot"])
    paths = [windows / "System32", windows]
    if not static and target in ("mingw-gcc", "llvm-mingw"):
        paths.append(Path(shutil.which("g++" if target == "mingw-gcc" else "clang++")).parent)
    mark("consumer.execute")
    runtime_env = dict(os.environ, PATH=os.pathsep.join(map(str, paths)))
    run(exe, cwd=app, env=runtime_env)
    mark("consumer.benchmark")
    run(exe, "--benchmark", cwd=app, env=runtime_env)
    benchmark = json.loads((app / "benchmark.json").read_bytes())
    for data in benchmark.values():
        data["median_ms"] = statistics.median(data["samples_ms"])
    print("Runtime benchmark:", benchmark, flush=True)
    mark("consumer.measure")
    verification = dict(benchmark=benchmark, imports=dlls, gcc_comdat_workaround=workaround, exe_bytes=exe.stat().st_size)
    verification.update(executable_sizes(exe, target))
    for key, value in verification.items():
        record("verification", key, value)
    return verification


def qt(plan, target, installed):
    work = Path(os.environ["AB_ROOT"])
    src, build, sdk, test = (work / name for name in ("src", "b", "sdk", "verify"))
    workaround = target == "mingw-gcc" and plan["lto"] and gcc_probe(work)
    mark("host.verify")
    host = restore(work, plan)
    archive = work / plan["source"]["url"].split("/")[-1]
    download(plan["source"], archive, "source")
    mark("source.extract")
    extract_qt(archive, src, plan["modules"])
    archive.unlink()
    mark("source.patch")
    patches = prepare_sources(src, plan, target)
    configure_storage(work, plan["ntfs"])
    parallel = jobs(plan["parallel"])
    record("settings", "parallel", parallel)
    mark("configure")
    preset = "qt-" + target
    env = preset_env(work, plan, target)
    env["AB_JOBS"] = str(parallel)
    record("settings", "pch_requested", env["AB_DISABLE_PCH"] == "OFF")
    save(src / "CMakeUserPresets.json", dict(version=8, include=[
        (ROOT / "packages/qt/CMakePresets.json").as_posix()]))
    run("cmake", "--preset", preset, cwd=src, env=env)
    flags = verify_flags(build, target, plan)
    record("settings", "flags", flags)
    mark("compile")
    compile_qt(build, env, parallel)
    mark("build.inventory")
    sizes = report_sizes(build)
    mark("install")
    run("cmake", "--install", build, env=env)
    programs = [p.relative_to(sdk).as_posix() for p in sdk.rglob("*") if p.suffix.lower() in (".exe", ".dll")]
    if programs:
        raise ValueError(f"Unexpected executables or dynamic libraries in target SDK: {programs}")
    mark("cleanup")
    if os.getenv("RUNNER_ENVIRONMENT") == "github-hosted" and build.resolve() == work.resolve() / "b":
        shutil.rmtree(build)
    for module in plan["modules"]:
        folder = src / module / "LICENSES"
        if folder.exists():
            shutil.copytree(folder, sdk / "licenses" / module, dirs_exist_ok=True)
    info = dict(**plan, target=target, installed=installed["info"], preset=preset, flags=flags,
                patches=patches, host=host, build_bytes_by_extension=sizes,
                cmake=capture("cmake", "--version").splitlines()[0], ninja=capture("ninja", "--version"))
    info["tools"] = installed["tools"]
    save(sdk / "build-info.json", info)
    save(sdk / "toolchain.lock.json", {"tools": installed["tools"]})
    isa = "avx2" if target == "msvc" else "v3"
    opt = "thinlto" if "-flto=thin" in flags else ("lto" if plan["lto"] else "no-lto")
    if "-flto=full" in flags:
        opt = "fulllto"
    version = installed["tools"][target]["version"]
    name = (f"qt-{plan['version']}-{plan['profile']}-win-x64-{isa}-{target}-{version}"
            f"-static-{plan['runtime']}-crt-{opt}.7z")
    archive = DIST / name
    archive_sdk(sdk, archive, test, plan["archive"], target == "msvc" and plan["lto"])
    info["verification"] = verify_consumer(work, plan, target, env, workaround)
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
    mark("checksum")
    info["assets"] = {p.name: sha(p) for p in DIST.iterdir()}
    save(DIST / f"{target}.json", info)
