"""Record phase boundaries across the separate processes in a build job."""
import json
import os
import shutil
import time
from pathlib import Path

from common import ROOT, save

OUT = ROOT / "out/diagnostics"


def mark(name):
    if not os.getenv("AB_DIAGNOSTICS"):
        return
    try:
        OUT.mkdir(parents=True, exist_ok=True)
        work = Path(os.getenv("AB_ROOT", ROOT))
        event = dict(name=name, time=time.time(), free_bytes=shutil.disk_usage(work).free)
        with (OUT / "events.jsonl").open("a", encoding="utf8") as f:
            print(json.dumps(event), file=f)
        print(f"Phase {name}", flush=True)
    except OSError as exc:
        print(f"::warning::Cannot record phase {name}: {exc}")


def record(file, key, value):
    if os.getenv("AB_DIAGNOSTICS"):
        path = OUT / (file + ".json")
        data = json.loads(path.read_bytes()) if path.exists() else {}
        data[key] = value
        save(path, data)
