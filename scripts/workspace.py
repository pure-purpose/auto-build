"""Allocate a short, fresh Windows workspace before toolchain installation."""
import os
import shutil
import tempfile
from pathlib import Path

from common import ROOT


def allocate():
    drives = {Path("C:/"), Path(ROOT.anchor), Path(Path(os.environ["RUNNER_TEMP"]).anchor)}
    free = {drive: shutil.disk_usage(drive).free for drive in drives}
    for drive, size in free.items():
        print(f"{drive} has {size/2**30:.1f} GiB free")
    work = Path(tempfile.mkdtemp(prefix="ab", dir=max(free, key=free.get)))
    temp = work / "tmp"
    temp.mkdir()
    with open(os.environ["GITHUB_ENV"], "a", encoding="utf-8") as f:
        print("AB_ROOT=" + work.as_posix(), file=f)
        print("AB_DIST=" + (work / "dist").as_posix(), file=f)
        print(f"TEMP={temp}", file=f)
        print(f"TMP={temp}", file=f)


if __name__ == "__main__":
    allocate()
