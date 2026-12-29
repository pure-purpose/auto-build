"""Consume the archived MSVC /GL SDK without access to its original PCH files."""
import json
import os
import re
from pathlib import Path

from build import preset_env, verify_consumer
from common import run, save, sha
from qt_host import restore


def check_sdk(folder, plan, installed):
    info = json.loads((folder / "msvc.json").read_bytes())
    if info["target"] != "msvc" or any(info[k] != plan[k] for k in plan.keys() - {"tools"}):
        raise ValueError("MSVC SDK does not match the build plan")
    if info["installed"] != installed["info"] or info["tools"] != installed["tools"]:
        raise ValueError(f"MSVC toolchain mismatch: {info['installed']} vs {installed['info']}")
    for name, digest in info["assets"].items():
        if not re.fullmatch(r"[\w.+-]+\.7z(?:\.\d+)?", name) or sha(folder / name) != digest:
            raise ValueError(f"Invalid MSVC archive: {name}")
    archive, = [folder / name for name in info["assets"] if name.endswith((".7z", ".7z.001"))]
    return archive, info["host"]


if __name__ == "__main__":
    work = Path(os.environ["AB_ROOT"])
    plan = json.loads(Path("plan.json").read_bytes())
    installed = json.loads(Path("installed.json").read_bytes())
    archive, host = check_sdk(work / "incoming", plan, installed)
    if restore(work, plan) != host:
        raise ValueError("Host tools differ from build runner")
    run("7z", "x", archive, f"-o{work / 'verify'}")
    result = verify_consumer(work, plan, "msvc", preset_env(work, plan, "msvc"), False)
    save("msvc-relink.json", dict(run=plan["run"], installed=installed["info"], verification=result))
