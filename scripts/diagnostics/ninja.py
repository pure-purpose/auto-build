"""Ninja v5+ times are milliseconds relative to a single invocation."""
from collections import Counter, defaultdict
from pathlib import Path


def analyze(lines):
    tasks = {}
    for line in lines:
        fields = line.rstrip().split("\t")
        if len(fields) < 5 or not all(n.isdecimal() for n in fields[:2]):
            continue
        start, end = map(int, fields[:2])
        if end < start:
            continue
        # One edge can emit multiple output records. Keep its first output.
        tasks.setdefault((start, end, fields[4]), fields[3].replace("\\", "/"))
    events = Counter()
    groups = defaultdict(Counter)
    modules = defaultdict(Counter)
    slow = []
    for (start, end, _), output in tasks.items():
        events[start] += 1
        events[end] -= 1
        path = Path(output)
        kind = {".obj": "compile", ".o": "compile", ".a": "archive", ".lib": "archive",
                ".exe": "link", ".dll": "link", ".pch": "pch", ".gch": "pch"}.get(path.suffix.lower(), "other")
        if "cmake_pch" in path.name:
            kind = "pch"
        module = output.partition("CMakeFiles/")[2].partition(".dir/")[0] or output.partition("/")[0]
        ms = end - start
        groups[kind].update(count=1, ms=ms)
        modules[module].update(count=1, ms=ms)
        if kind == "pch":
            modules[module]["pch_ms"] += ms
        slow.append(dict(output=output, kind=kind, ms=ms))
    active = last = 0
    concurrency = Counter()
    for at, change in sorted(events.items()):
        concurrency[active] += at - last
        active += change
        last = at
    slow.sort(key=lambda row: -row["ms"])
    return dict(tasks=len(tasks), wall_ms=last, groups=groups, modules=modules,
                average_parallelism=round(sum(r["ms"] for r in slow) / max(last, 1), 2),
                concurrency_ms=concurrency, low_parallel_pct=round(100 * (concurrency[0] + concurrency[1]) / max(last, 1), 2),
                slowest=slow[:30], slowest_compiles=[r for r in slow if r["kind"] == "compile"][:30],
                slowest_pch=[r for r in slow if r["kind"] == "pch"][:20])


def inspect(build, offset=0):
    log = build / ".ninja_log"
    if not log.exists():
        return {}
    with log.open("rb") as f:
        if 0 < offset < log.stat().st_size:
            f.seek(offset)
        return analyze(line.decode("utf8", errors="replace") for line in f)
