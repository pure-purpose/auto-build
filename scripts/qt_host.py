"""Stage same-version official Qt Windows tools once per workflow."""
import json
import os
import re
import xml.etree.ElementTree as ET
from pathlib import Path

from common import capture, run, save, sha
from install import download
from diagnostics import mark

REPO = "https://download.qt.io/online/qtsdkrepository/windows_x86/desktop"


def fetch(url, dest):
    checksum = capture("curl.exe", "-fsSL", "--retry", "3", url + ".sha256").split()[0]
    if not re.fullmatch("[0-9a-f]{64}", checksum):
        raise ValueError(f"Invalid SHA256 for {url}")
    spec = dict(url=url, sha256=checksum)
    download(spec, dest)
    return spec


def archives(index, version, arch, modules):
    wanted = set(modules) & {"qtbase", "qtdeclarative", "qttools", "qtsvg", "qtshadertools"}
    prefix = "qt.qt6." + version.replace(".", "") + "."
    result = {}
    for package in ET.parse(index).findall("PackageUpdate"):
        name = package.findtext("Name")
        if name not in (prefix + arch, prefix + "addons.qtshadertools." + arch):
            continue
        revision = package.findtext("Version")
        if not revision.startswith(version + "-"):
            raise ValueError(revision)
        for item in package.findtext("DownloadableArchives", "").split(","):
            item = item.strip()
            module = item.partition("-")[0]
            if module in wanted:
                if not re.fullmatch(r"[\w.+-]+\.7z", revision + item) or module in result:
                    raise ValueError(item)
                result[module] = f"{name}/{revision}{item}"
    if wanted != result.keys():
        raise ValueError(f"Missing official host packages: {wanted - result.keys()}")
    return result


def check(root, plan):
    programs = ["moc", "rcc", "uic"]
    if "qtdeclarative" in plan["modules"]:
        programs += ["qmlcachegen", "qmlimportscanner", "qsb", "lrelease"]
    for name in programs:
        exe = root / "bin" / (name + ".exe")
        if not exe.is_file():
            raise FileNotFoundError(exe)
    if capture(root / "bin/moc.exe", "-v").split()[-1] != plan["version"]:
        raise ValueError("Qt host version mismatch")
    for package in ("Qt6CoreTools", "Qt6HostInfo"):
        if not (root / f"lib/cmake/{package}/{package}Config.cmake").is_file():
            raise ValueError(f"Missing host CMake package {package}")


def prepare(work, plan):
    version = plan["version"]
    minor = int(version.split(".")[1])
    abi = "msvc2022_64" if minor >= 8 else "msvc2019_64"
    arch = "win64_" + abi
    series = "qt6_" + version.replace(".", "")
    folders = [series + "/" + series + "_" + abi, series + "/" + series, series]
    index = work / "Updates.xml"
    for folder in folders:
        base = f"{REPO}/{folder}"
        # The Qt Online Installer has used both per-ABI and combined indexes.
        if capture("curl.exe", "-sSL", "--retry", "3", "-o", os.devnull,
                   "-w", "%{http_code}", base + "/Updates.xml.sha256") != "404":
            break
    meta = dict(version=version, arch=arch, index=fetch(base + "/Updates.xml", index), packages={})
    for module, path in archives(index, version, arch, plan["modules"]).items():
        file = work / (module + ".7z")
        meta["packages"][module] = fetch(f"{base}/{path}", file)
        run("7z", "x", "-y", file, f"-o{work / 'qt'}")
        file.unlink()
    host = work / "qt"
    if not (host / "bin/moc.exe").is_file():
        host = host / version / abi
    bundle_host(work, host, plan, meta)


def bundle_host(work, host, plan, meta):
    (host / "bin/qt.conf").write_text("[Paths]\nPrefix=..\n")
    check(host, plan)
    share = work / "share"
    share.mkdir()
    bundle = share / "host.7z"
    run("7z", "a", "-mx1", bundle, ".", cwd=host)
    meta["sha256"] = sha(bundle)
    save(share / "host.json", meta)


def restore(work, plan):
    share = work / "share"
    meta = json.loads((share / "host.json").read_bytes())
    bundle = share / "host.7z"
    if meta["version"] != plan["version"] or sha(bundle) != meta["sha256"]:
        raise ValueError("Unexpected host archive")
    mark("host.extract")
    run("7z", "x", "-y", bundle, f"-o{work / 'host'}")
    check(work / "host", plan)
    bundle.unlink()
    return meta


if __name__ == "__main__":
    prepare(Path(os.environ["AB_ROOT"]), json.loads(Path("plan.json").read_bytes()))
