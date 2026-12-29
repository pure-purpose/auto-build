import csv
import json
import math
import os
import statistics
from datetime import datetime, timezone
from pathlib import Path

from common import save


def read(path):
    return json.loads(path.read_bytes()) if path.is_file() else {}


def samples(path):
    if not path.exists():
        return []
    with path.open(encoding="utf-8-sig", newline="") as f:
        return [{k: float(v) for k, v in row.items() if v} for row in csv.DictReader(f) if row.get("time")]


def stats(rows):
    result = {}
    for k in set().union(*(r.keys() for r in rows)) - {"time"}:
        values = sorted(r[k] for r in rows if k in r)
        if k.endswith("_counter") or ("." in k and not values[-1]):
            continue
        result[k] = dict(min=values[0], mean=round(statistics.mean(values), 2),
                         p95=values[math.ceil(len(values)*.95)-1], max=values[-1])
    for op in ("read", "write"):
        key = op + "_bytes_s"
        counter = [r[op + "_counter"] for r in rows if op + "_counter" in r]
        if key in result and len(counter) >= 2:
            result[key]["total_bytes"] = int(counter[-1] - counter[0])
    return result


def phases(events, rows, status):
    result = []
    for a, b in zip(events, events[1:]):
        subset = [r for r in rows if a["time"] <= r["time"] < b["time"]]
        result.append(dict(name=a["name"], start=datetime.fromtimestamp(a["time"], timezone.utc).isoformat(),
                           end=datetime.fromtimestamp(b["time"], timezone.utc).isoformat(),
                           seconds=round(b["time"]-a["time"], 3),
                           disk_delta_bytes=a["free_bytes"]-b["free_bytes"],
                           status=status if b["name"] == "end" else
                           "retry" if b["name"] == "consumer.retry" else "success",
                           resources=stats(subset)))
    return result


def table(items):
    lines = ["| Target | Status | Total s | Build s | Pack s | Smoke link s | SDK MiB | Archive MiB | EXE MiB | Stripped MiB | JSON ms | Scale ms | Peak RAM MiB |",
             "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for item in items:
        keys = ("target", "status", "seconds", "build_s", "pack_s", "link_s", "sdk_mib", "archive_mib",
                "exe_mib", "stripped_mib", "json_ms", "scale_ms", "peak_ram_mib")
        lines.append("| " + " | ".join(str(item[k]) if item.get(k) is not None else "—" for k in keys) + " |")
    return "\n".join(lines)


def render(plan, items):
    header = f"## {plan['package']} {plan['version']} · run {plan['run']}"
    if "lto" in plan:
        header += f" · {plan['profile']} · LTO {plan['lto']} · {plan['runtime']} CRT"
        if plan["lto"] and any(item.get("llvm_lto") for item in items):
            header += f" · LLVM {plan.get('llvm_lto', 'thin')}"
    return header + "\n\n" + table(items) + "\n"


def publish_summary(path, markdown):
    path.write_text(markdown, encoding="utf8")
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf8") as f:
            print(markdown, file=f)


def aggregate(plan, summaries, dest):
    items = [summaries.get(t, dict(target=t, status="missing")) for t in plan["targets"]]
    dest.mkdir(exist_ok=True)
    save(dest / "build-report.json", items)
    publish_summary(dest / "build-report.md", render(plan, items))


def finish(out, plan, target, status):
    rows = samples(out / "resources.csv")
    events = [json.loads(s) for s in (out / "events.jsonl").read_text().splitlines()]
    timings = phases(events, rows, status)
    save(out / "timings.json", timings)
    usage = stats(rows)
    save(out / "resources.json", usage)
    ninja = read(out / "ninja-stats.json")
    sizes = read(out / "artifact-sizes.json")
    verify = read(out / "verification.json")
    options = read(out / "settings.json")
    installed = read(Path("installed.json")).get("info", {})
    env = read(out / "environment.json")
    env.update(toolchain=installed)
    save(out / "environment.json", env)
    times = {p["name"]: p["seconds"] for p in timings}

    def mib(n):
        return round(n / 2**20, 2) if n is not None else None

    link = ninja.get("consumer", {}).get("groups", {}).get("link", {}).get("ms")
    build = ninja.get("build", {})
    if build:
        options["pch_tasks"] = build["groups"].get("pch", {}).get("count", 0)
    compile_ms = sum(ninja.get(key, {}).get("groups", {}).get("compile", {}).get("ms", 0)
                     for key in ("first_attempt", "consumer"))
    benchmark = verify.get("benchmark", {})
    summary = dict(target=target, run=plan["run"], status=status, seconds=round(sum(p["seconds"] for p in timings), 2),
                   package=plan["package"], version=plan["version"], profile=plan.get("profile"),
                   lto=plan.get("lto"), runtime=plan.get("runtime"), cpu=env.get("cpu"), ram_mib=env.get("ram_mib"),
                   archives=read(out / "archive-benchmark.json"),
                   consumer_compile_task_s=compile_ms/1000, consumer_retry_s=times.get("consumer.retry"),
                   build_s=times.get("compile"), pack_s=times.get("compress"), link_s=link/1000 if link else None,
                   sdk_mib=mib(sizes.get("sdk", {}).get("total", {}).get("bytes")),
                   archive_mib=mib(sizes.get("archive", {}).get("bytes")), exe_mib=mib(verify.get("exe_bytes")),
                   llvm_lto=plan.get("llvm_lto") if plan.get("lto") and target in ("clang-cl", "llvm-mingw") else None,
                   json_ms=benchmark.get("json", {}).get("median_ms"),
                   scale_ms=benchmark.get("scale", {}).get("median_ms"),
                   stripped_mib=mib(verify.get("stripped_bytes")),
                   peak_ram_mib=usage.get("used_mib", {}).get("max"), settings=options, toolchain=installed,
                   retry_count=int("consumer.retry" in times), gcc_comdat_workaround=verify.get("gcc_comdat_workaround"))
    save(out / "summary.json", summary)
    lines = [render(plan, [summary]), "### Configuration", "", json.dumps(options, ensure_ascii=False),
             "", json.dumps(installed, ensure_ascii=False), "",
             f"Consumer compile task sum {compile_ms/1000} s · Retries {summary['retry_count']} · "
             f"COMDAT workaround {summary['gcc_comdat_workaround']}", "", "### Phases", "",
             "| Phase | Status | Seconds | Disk change MiB |", "|---|---|---:|---:|"]
    for p in timings:
        lines.append(f"| {p['name']} | {p['status']} | {p['seconds']} | {mib(p['disk_delta_bytes'])} |")
    lines += ["", "### Resources", "", "| Metric | Min | Mean | P95 | Max |", "|---|---:|---:|---:|---:|"]
    for key, values in sorted(usage.items()):
        lines.append(f"| {key} | {values['min']} | {values['mean']} | {values['p95']} | {values['max']} |")
    if not rows:
        lines.append("\nNo resource samples available.")
    if summary["archives"]:
        lines += ["", "### Archive comparison", "", "| Level | MiB | Parts | Compress s | Extract s |",
                  "|---|---:|---:|---:|---:|"]
        for level, entry in sorted(summary["archives"].items()):
            lines.append(f"| {level} | {mib(entry['bytes'])} | {entry['parts']} | {entry['compress_s']} | {entry['extract_s']} |")
    if sizes.get("build"):
        lines += ["", "### Build files", ""]
        for ext, entry in sorted(sizes["build"]["extensions"].items(), key=lambda x: -x[1]["bytes"])[:12]:
            lines.append(f"- {ext} · {entry['count']} files · {mib(entry['bytes'])} MiB")
    lines += ["", "### Slowest Ninja tasks", ""]
    for task in ninja.get("build", {}).get("slowest", [])[:10]:
        lines.append(f"- {task['ms']} ms · " + task["output"][:180])
    publish_summary(out / "report.md", "\n".join(lines) + "\n")
    return summary
