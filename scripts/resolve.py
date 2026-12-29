"""Resolve distributions once, before expanding the Windows matrix."""
import json
import os
import re
from pathlib import Path

from common import capture, config, output, save

REGISTRY = config("toolchains/registry.toml")


def visual_studio(html, version):
    for row in html.split("</tr>"):
        cells = re.findall(r"<td>([^<]+)</td>", row)
        url = re.search(r'https://download\.visualstudio\.microsoft\.com/download/pr/[\w-]+/([a-f0-9]{64})/vs_BuildTools\.exe', row, re.I)
        if not url or len(cells) < 4 or cells[0] != "Stable":
            continue
        if version not in ("latest", cells[1]) or not re.fullmatch(r"18\.\d+\.\d+", cells[1]):
            continue
        # VS 2026 lists only the build suffix, vswhere uses major.minor.build.revision.
        prefix = cells[1].rsplit(".", 1)[0]
        build = cells[-1]
        if re.fullmatch(r"\d+\.\d+", build):
            build = f"{prefix}.{build}"
        if not re.fullmatch(re.escape(prefix) + r"\.\d+\.\d+", build):
            raise ValueError(f"Unexpected VS 2026 build number: {build}")
        return dict(version=cells[1], build=build, url=url[0], sha256=url[1].lower())
    raise ValueError(f"VS 2026 Stable Build Tools installer unavailable: {version}")


def asset_for(name, releases, requested):
    for release in releases:
        tag = release["tag_name"]
        if release["draft"] or release["prerelease"] or requested not in ("latest", tag):
            continue
        for item in release["assets"]:
            if re.fullmatch(REGISTRY[name]["pattern"], item["name"]):
                digest = (item.get("digest") or "").removeprefix("sha256:")
                return dict(version=tag, url=item["browser_download_url"], sha256=digest)
    raise ValueError(f"No stable Windows x64 distribution: {name} {requested}")


def resolve(name, version):
    spec = REGISTRY[name]
    if name == "msvc":
        return visual_studio(capture("curl", "-fsSL", "--retry", "3", spec["history"]), version)
    if not re.fullmatch(r"[\w.-]+", version):
        raise ValueError(version)
    if name == "clang-cl" and version != "latest" and not version.startswith("llvmorg-"):
        version = "llvmorg-" + version
    path = "?per_page=30" if version == "latest" else "/tags/" + version
    data = json.loads(capture("gh", "api", f"repos/{spec['repo']}/releases{path}"))
    return asset_for(name, data if isinstance(data, list) else [data], version)


def source(package, version, cfg):
    if package == "qt":
        if not re.fullmatch(r"6\.\d+\.\d+", version) or int(version.split(".")[1]) < 5:
            raise ValueError("The QML smoke test requires Qt 6.5 or newer")
        url = f"https://download.qt.io/archive/qt/{version.rsplit('.', 1)[0]}/{version}/single/qt-everywhere-src-{version}.zip"
        checksum = capture("curl", "-fsSL", "--retry", "3", url + ".sha256").split()[0]
        if not re.fullmatch("[0-9a-f]{64}", checksum):
            raise ValueError("Invalid Qt checksum")
        return version, dict(url=url, sha256=checksum)
    tags = capture("git", "ls-remote", "--tags", cfg["upstream"], "refs/tags/v*")
    refs = {ref.removeprefix("refs/tags/v"): commit for commit, ref in map(str.split, tags.splitlines())}
    if not version:
        version = max((v for v in refs if re.fullmatch(r"\d+\.\d+\.\d+", v)),
                      key=lambda v: tuple(map(int, v.split("."))))
    if not re.fullmatch(r"\d+\.\d+\.\d+(-[\w.-]+)?", version):
        raise ValueError("Invalid SkiaSharp version")
    return version, dict(url=cfg["upstream"], commit=refs.get(version + "^{}") or refs[version])


def plan(package, opts):
    cfg = config(f"packages/{package}/package.toml")
    version, src = source(package, opts.get("version", "").strip(), cfg)
    targets = cfg["targets"]
    selected = opts.get("toolchain", "all")
    if package == "qt" and selected == "llvm":
        targets = ["clang-cl", "llvm-mingw"]
    elif selected != "all":
        if selected not in targets:
            raise ValueError(selected)
        targets = [selected]
    if os.getenv("SCHEDULE") == "true":
        tags = capture("gh", "api", "--paginate", "repos/{owner}/{repo}/releases?per_page=100",
                       "--jq", '.[] | select(.draft == false and (.assets | length) >= 6) | .tag_name').splitlines()
        if f"skiasharp/v{version}" in tags:
            return None
    lock = opts.get("lock", "")
    if lock:
        if not re.fullmatch(r"[\w.-]+\.json", lock):
            raise ValueError("Expected a file name in toolchains/locks")
        pins = json.loads(Path("toolchains/locks", lock).read_text())["tools"]
    tools = {}
    required = (["msvc"] if "clang-cl" in targets else []) + targets
    for name in dict.fromkeys(required):
        requested = opts.get(name.replace("-", "_") + "_version") or "latest"
        if lock:
            if requested != "latest":
                raise ValueError("Do not combine lock and version overrides")
            requested = pins[name]["version"]
        tool = resolve(name, requested)
        if lock:
            if tool["url"] != pins[name]["url"] or not pins[name]["sha256"]:
                raise ValueError(f"Unexpected distribution for {name}")
            tool["sha256"] = pins[name]["sha256"]
        tools[name] = dict(requested=requested, **tool)
    result = dict(package=package, version=version, source=src, targets=targets, tools=tools,
                  commit=os.environ["GITHUB_SHA"], run=os.environ["GITHUB_RUN_ID"])
    if package == "qt":
        profile = opts.get("profile", "essentials")
        runtime = opts.get("runtime", "static")
        if runtime not in ("static", "dynamic"):
            raise ValueError(runtime)
        result.update(profile=profile, modules=cfg["profiles"][profile], lto=opts.get("lto", True),
                      runtime=runtime)
        result["llvm_lto"] = opts.get("llvm_lto", "thin")
        if result["llvm_lto"] not in ("thin", "full"):
            raise ValueError("llvm_lto")
        for key, default in (("msvc_pch", False), ("gcc_pch", True)):
            result[key] = opts.get(key, default)
            if not isinstance(result[key], bool):
                raise ValueError(key)
        for key, choices in {"ntfs": ("auto", "on", "off"), "parallel": ("auto", "2", "4", "6", "8"),
                             "archive": ("auto", "1", "3", "5", "compare")}.items():
            value = opts.get(key, "auto")
            if value not in choices:
                raise ValueError(key)
            result[key] = value
    return result


if __name__ == "__main__":
    result = plan(os.environ["PACKAGE"], json.loads(os.environ["OPTIONS"] or "{}"))
    output("build", bool(result))
    if result:
        save("plan.json", result)
        output("cross", "msvc" in result["targets"] and result.get("lto", False) and result.get("msvc_pch", False))
        output("matrix", {"target": result["targets"]})
