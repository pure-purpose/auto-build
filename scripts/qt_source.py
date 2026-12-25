"""Apply reviewed patches to a clean Qt source tree."""
import os
from pathlib import Path

from common import ROOT, run, sha

PATCHES = ROOT / "packages/qt/patches"


def select(plan, target):
    folder = PATCHES / plan["version"]
    if not folder.is_dir():
        # Try the known patch set, but never silently ignore incompatible hunks.
        folder = PATCHES / "6.12.1"
    ids = ["0005", "0007"]
    if plan["lto"]:
        if target == "msvc" and "qtshadertools" in plan["modules"]:
            ids.append("0002")
        if target == "mingw-gcc":
            ids.append("0003")
    return [next(folder.glob(number + "-*.patch")) for number in sorted(ids)]


def prepare_sources(src, plan, target):
    patches = select(plan, target)
    # Keep git apply independent of the surrounding checkout when testing locally.
    env = dict(os.environ, GIT_CEILING_DIRECTORIES=str(Path(src).resolve().parent))
    for options in (["--check"], []):
        run("git", "apply", "--verbose", "--whitespace=nowarn", *options, *patches, cwd=src, env=env)
    return {p.relative_to(PATCHES).as_posix(): sha(p) for p in patches}
