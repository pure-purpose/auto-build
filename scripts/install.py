"""Prepare isolated Windows toolchains and export only required environment variables."""
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

from common import capture, run, save, sha
from diagnostics import mark

TC = Path(os.getenv("AB_ROOT", "C:/")) / "tc"


def download(spec, path, phase="toolchain"):
    mark(phase + ".download")
    run("curl.exe", "-fL", "--retry", "3", "-o", path, spec["url"])
    mark(phase + ".verify")
    digest = sha(path)
    if spec["sha256"] and spec["sha256"] != digest:
        raise ValueError(f"Digest mismatch for {path}")
    spec["sha256"] = digest
    if phase == "toolchain":
        mark("toolchain.install")


def linker_version(link):
    # Microsoft LINK prints a valid version banner but can return 1100 for /?.
    result = subprocess.run([link, "/?"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, errors="replace")
    if result.returncode not in (0, 1100):
        result.check_returncode()
    banner = result.stdout.strip().partition("\n")[0]
    if not re.search(r"\b\d+\.\d+\.\d+(?:\.\d+)?\b", banner):
        raise ValueError(f"Missing linker version from {link}: {banner}")
    return banner


def install_vs(spec):
    where = Path(os.environ["ProgramFiles(x86)"]) / "Microsoft Visual Studio/Installer/vswhere.exe"

    def locate():
        results = json.loads(capture(where, "-products", "*", "-requires",
                                     "Microsoft.VisualStudio.Component.VC.Tools.x86.x64", "-format", "json"))
        return next((Path(v["installationPath"]) for v in results
                     if v["installationVersion"] == spec["build"]), None)

    root = locate()
    if not root:
        exe = TC / "vs_BuildTools.exe"
        download(spec, exe)
        result = subprocess.run([exe, "--quiet", "--wait", "--norestart", "--installPath", TC / "vs",
                                 "--add", "Microsoft.VisualStudio.Workload.VCTools",
                                 "--add", "Microsoft.VisualStudio.Component.VC.Tools.x86.x64",
                                 "--add", "Microsoft.VisualStudio.Component.Windows11SDK.26100"])
        if result.returncode not in (0, 3010):
            result.check_returncode()
        root = locate()
    if not root:
        raise ValueError(f"VS build {spec['build']} not found after installation")
    batch = TC / "env.cmd"
    batch.write_text(f'@call "{root}/VC/Auxiliary/Build/vcvars64.bat" >nul && set\n')
    env = capture("cmd", "/d", "/c", batch)
    for line in env.splitlines():
        key, _, val = line.partition("=")
        if key.upper().startswith(("VC", "VS", "WINDOWS", "UCRT", "UNIVERSALCRT", "LIB", "INCLUDE", "PATH", "FRAMEWORK")):
            os.environ[key] = val
    tools = Path(os.environ["VCToolsInstallDir"]) / "bin/Hostx64/x64"
    for name in ("cl.exe", "link.exe"):
        found = shutil.which(name)
        if not tools.is_relative_to(root) or not found or Path(found) != tools / name:
            raise ValueError(f"Expected {tools / name}, found {found}")
    return dict(msvc=os.environ["VCToolsVersion"], sdk=os.environ["WindowsSDKVersion"].strip("\\"),
                cl=capture(tools / "cl.exe").splitlines()[0], link=linker_version(tools / "link.exe"))


def install_archive(name, spec):
    file = TC / spec["url"].split("/")[-1]
    download(spec, file)
    dest = TC / ("llvm" if name == "clang-cl" else name)
    if file.suffix == ".exe":
        run(file, "/S", f"/D={dest}")
    elif file.suffix == ".msi":
        run("msiexec.exe", "/a", file, "/qn", f"TARGETDIR={TC / 'extract'}")
        root = next((TC / "extract").rglob("clang-cl.exe")).parent.parent
        shutil.move(root, dest)
    else:
        run("7z", "x", "-y", file, f"-o{dest}")
    file.unlink()
    compiler = {"clang-cl": "clang-cl", "mingw-gcc": "g++", "llvm-mingw": "clang++"}[name]
    binary = next(dest.rglob(compiler + ".exe"))
    os.environ["PATH"] = str(binary.parent) + os.pathsep + os.environ["PATH"]
    version = capture(binary, "--version").splitlines()[0]
    if name == "clang-cl" and spec["version"].removeprefix("llvmorg-") not in version:
        raise ValueError(version)
    if name == "mingw-gcc" and capture(binary, "-dumpfullversion") != spec["version"].split("-")[0]:
        raise ValueError(version)
    linker = {"clang-cl": "lld-link", "mingw-gcc": "ld", "llvm-mingw": "ld.lld"}[name]
    return dict(compiler=version, linker=capture(binary.parent / (linker + ".exe"), "--version").splitlines()[0])


def main():
    TC.mkdir()
    plan = json.loads(Path("plan.json").read_text())
    target = os.environ["TARGET"]
    tools = plan["tools"]
    before = os.environ.copy()
    info = {}
    if target in ("msvc", "clang-cl"):
        info.update(install_vs(tools["msvc"]))
    if target != "msvc":
        info.update(install_archive(target, tools[target]))
    else:
        info.update(compiler=info["cl"], linker=info["link"])
    with open(os.environ["GITHUB_ENV"], "a", encoding="utf-8") as f:
        if plan["package"] == "skiasharp":
            print("SkiaSharpVersion=" + plan["version"], file=f)
            print("SkiaSharpRef=" + plan["source"]["commit"], file=f)
        for key, value in os.environ.items():
            if before.get(key) != value:
                print(f"{key}={value}", file=f)
    print(info)
    save("installed.json", dict(info=info, tools={k: tools[k] for k in
         (["msvc", target] if target == "clang-cl" else [target])}))


if __name__ == "__main__":
    main()
