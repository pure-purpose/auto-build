"""CLI shared by package actions, failed jobs and the matrix summary."""
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from common import ROOT, capture, save
from diagnostics import OUT, mark, record, ninja, artifacts
from diagnostics.report import aggregate, finish, read


def finalize(plan, status):
    mark("end")
    (OUT / "stop").touch()
    for _ in range(20):
        if (OUT / "stopped").exists():
            break
        time.sleep(.5)
    if (OUT / "monitor-error.txt").exists():
        print("::warning::Resource sampling failed, see monitor-error.txt")
    work = Path(os.getenv("AB_ROOT", ROOT))
    if plan["package"] == "qt":
        offset = read(OUT / "ninja-stats.json").get("retry_offset", 0)
        record("ninja-stats", "consumer", ninja.inspect(work / "app", offset))
        build = work / "b"
    else:
        build = ROOT / "out/windows/x64"
    if build.is_dir():
        record("ninja-stats", "build", ninja.inspect(build))
        record("artifact-sizes", "build", artifacts.inventory(build))
    dist = Path(os.getenv("AB_DIST", ROOT / "dist"))
    if dist.is_dir():
        files = [p for p in dist.iterdir() if p.suffix != ".json"]
        record("artifact-sizes", "archive", dict(bytes=sum(p.stat().st_size for p in files), parts=len(files)))
    for cmd in (["cmake", "--version"], ["ninja", "--version"], ["7z", "i"]):
        if shutil.which(cmd[0]):
            try:
                record("settings", cmd[0], capture(*cmd).splitlines()[0])
            except (OSError, subprocess.CalledProcessError, IndexError) as exc:
                print(f"::warning::Version probe failed: {exc}")
    summary = finish(OUT, plan, os.environ["TARGET"], status)
    if status == "success" and dist.is_dir():
        save(dist / "summary.json", summary)


if __name__ == "__main__":
    action = sys.argv[1]
    if action == "finish":
        finalize(read(Path("plan.json")), sys.argv[2])
    elif action == "matrix":
        plan = read(Path("plan.json"))
        reports = {}
        for path in Path("incoming").glob("diagnostics-*/summary.json"):
            item = read(path)
            if item["run"] == plan["run"]:
                reports[item["target"]] = item
        aggregate(plan, reports, Path("build-report"))
    else:
        mark(action)
