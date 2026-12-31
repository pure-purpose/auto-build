"""Validate the original plan and every asset before granting release visibility."""
import json
import os
import re
import shutil
import sys
from pathlib import Path

from common import capture, run, save, sha
from diagnostics.report import aggregate, read

OUT = Path("release")


def validate_run(meta, branch, current):
    workflows = {f".github/workflows/{p}.yml": p for p in ("qt", "skiasharp")}
    if (meta["head_branch"] != branch or meta["event"] not in ("schedule", "workflow_dispatch")
            or meta["head_repository"]["full_name"] != os.environ["GITHUB_REPOSITORY"]
            or (not current and meta["conclusion"] != "success")):
        raise ValueError("Expected a trusted default-branch build")
    return workflows[meta["path"]]


def collect(plan, folder):
    tools, reports = {}, []
    summaries = {}
    for target in plan["targets"]:
        directory = folder / f"sdk-{target}"
        summary = read(directory / "summary.json")
        if summary and summary.get("target") == target and summary.get("run") == plan["run"]:
            summaries[target] = summary
        report = json.loads((directory / f"{target}.json").read_text())
        for key in plan.keys() - {"tools"}:
            if report[key] != plan[key]:
                raise ValueError(f"Plan mismatch: {target} {key}")
        if report["target"] != target or not report["assets"]:
            raise ValueError(target)
        for name, spec in report["tools"].items():
            expected = plan["tools"][name]
            if any(expected[k] and expected[k] != spec[k] for k in expected):
                raise ValueError(name)
            if tools.setdefault(name, spec) != spec:
                raise ValueError("Conflicting tooling")
        for file, digest in report["assets"].items():
            if not re.fullmatch(r"[\w.+-]+\.(7z(\.\d+)?|nupkg)", file):
                raise ValueError(file)
            path = directory / file
            if sha(path) != digest or (OUT / file).exists():
                raise ValueError(f"Conflicting or corrupt asset: {file}")
            shutil.move(path, OUT / file)
        reports.append(report)
    if tools.keys() != plan["tools"].keys():
        raise ValueError("Incomplete toolchain set")
    if plan.get("package") == "qt" and "runtime" in plan:
        host = reports[0].get("host")
        if not host or host["version"] != plan["version"] or any(r.get("host") != host for r in reports):
            raise ValueError("Inconsistent Qt host tool archives")
    save(OUT / "toolchains.lock.json", {"tools": tools})
    save(OUT / "manifest.json", reports)
    if summaries:
        aggregate(plan, summaries, OUT)
    sums = "".join(f"{sha(f)}  {f.name}\n" for f in sorted(OUT.iterdir()))
    (OUT / "SHA256SUMS").write_text(sums)
    return reports, tools


def qt_matrix(plan, reports):
    lines = [f"Static Qt · {plan['profile']} · Release · {plan['runtime']} CRT",
             ", ".join(plan["modules"]), "",
             "| SDK | CPU and compiler flags | Archive parts |",
             "| --- | --- | ---: |"]
    for report in reports:
        flags = " ".join(f"`{flag}`" for flag in report.get("flags", [])) or "—"
        lines.append(f"| {report['target']} | {flags} | {len(report['assets'])} |")
    lines += ["", "Choose the SDK matching your compiler, CPU and runtime. "
              "For split archives, download all parts together and extract from `.7z.001`.", ""]
    if plan["lto"]:
        lines += ["**LTO enabled.** Match the compiler and linker versions listed below. "
                  "Use `toolchains.lock.json` from this release to reproduce the toolchain selection.", ""]
        if "msvc" in plan["targets"]:
            lines += ["MSVC `/GL` requires exactly matching build tools, including minor updates. "
                      "Link with `/LTCG`.", ""]
        if "clang-cl" in plan["targets"]:
            lines += ["Use `lld-link` for clang-cl. Keep LLVM bitcode separate from MSVC `/GL` objects.", ""]
    if {"mingw-gcc", "llvm-mingw"}.intersection(plan["targets"]):
        lines += ["Do not mix MinGW GCC (libstdc++) and LLVM-MinGW (libc++).", ""]
    return lines


def prepare():
    env = os.environ
    source = env["SOURCE_RUN"]
    branch = env["DEFAULT_BRANCH"]
    if not source.isdecimal() or env["GITHUB_REF"] != f"refs/heads/{branch}":
        raise ValueError("Release only from the default branch")
    meta = json.loads(capture("gh", "api", "repos/{owner}/{repo}/actions/runs/" + source))
    package = validate_run(meta, branch, source == env["GITHUB_RUN_ID"])
    folder = Path("incoming")
    run("gh", "run", "download", source, "--dir", folder, "--pattern", "plan", "--pattern", "sdk-*")
    plan = json.loads((folder / "plan/plan.json").read_text())
    if (plan["commit"], plan["package"], plan["run"]) != (meta["head_sha"], package, source):
        raise ValueError("Unexpected source")
    OUT.mkdir()
    reports, tools = collect(plan, folder)
    lines = [f"Windows x64 · [Build {source}]({meta['html_url']}) · {plan['commit']}", ""]
    if package == "qt":
        lines += qt_matrix(plan, reports)
        if "host" in reports[0]:
            host = reports[0]["host"]
            lines += [f"Target runtime: {plan['runtime']}. Build tools are external.",
                      f"Install Qt {host['version']} ({host['arch']}) and pass its root as QT_HOST_PATH.",
                      "Host components: " + ", ".join(sorted(host["packages"])),
                      "Set QT_FORCE_FIND_TOOLS=ON and CMAKE_PREFIX_PATH to the extracted static SDK only.", ""]
    for r in reports:
        lines += ["### " + r["target"]]
        if "-Wa,-mbig-obj" in r.get("flags", []):
            lines += ["Compile all GCC LTO inputs with `-Wa,-mbig-obj`, including generated sources."]
        for key, value in r["installed"].items():
            lines.append(f"- {key}: {value}")
        if "flags" in r:
            lines += ["", " ".join(f"\x60{flag}\x60" for flag in r["flags"])]
        if r.get("verification", {}).get("gcc_comdat_workaround"):
            lines += ["", "The GCC smoke link used `-Wl,--allow-multiple-definition` for the COMDAT workaround."]
    lines += ["", "### Toolchain downloads"]
    for name, spec in tools.items():
        lines.append(f"- [{name} {spec['version']}]({spec['url']})")
    Path("notes.md").write_text("\n".join(lines))
    if package == "skiasharp" and "-" not in plan["version"]:
        Path("stable-skia").touch()
    save("verified.json", plan)


def publish():
    plan = json.loads(Path("verified.json").read_text())
    base = f"{plan['package']}/v{plan['version']}"
    releases = json.loads(capture("gh", "api", "--paginate", "--slurp",
                                  "repos/{owner}/{repo}/releases?per_page=100"))
    existing = {r["tag_name"]: r for page in releases for r in page}
    tag = base
    if plan["package"] == "qt":
        revisions = [int(t.split("-r")[-1]) for t in existing if re.fullmatch(re.escape(base) + r"-r\d+", t)]
        tag += f"-r{max(revisions, default=0) + 1}"
    if tag in existing and not existing[tag]["draft"]:
        raise ValueError(f"Already released: {tag}")
    if tag not in existing:
        run("gh", "release", "create", tag, "--draft", "--target", plan["commit"],
            "--title", tag, "--notes-file", "notes.md", *(["--prerelease"] if "-" in plan["version"] else []))
    elif existing[tag]["target_commitish"] != plan["commit"]:
        raise ValueError("Conflicting draft")
    run("gh", "release", "upload", tag, *sorted(OUT.iterdir()), "--clobber")
    run("gh", "release", "edit", tag, "--draft=false", "--notes-file", "notes.md")


if __name__ == "__main__":
    {"prepare": prepare, "publish": publish}[sys.argv[1]]()
