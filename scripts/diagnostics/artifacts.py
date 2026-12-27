import ctypes
import os
from collections import Counter, defaultdict
from pathlib import Path


def allocated(path, stat):
    if os.name != "nt":
        return getattr(stat, "st_blocks", 0) * 512
    high = ctypes.c_uint32()
    ctypes.windll.kernel32.SetLastError(0)
    size = ctypes.windll.kernel32.GetCompressedFileSizeW(str(path), ctypes.byref(high))
    if size == -1 and ctypes.windll.kernel32.GetLastError():
        return None
    return (high.value << 32) + (size & 0xffffffff)


def inventory(root):
    extensions, directories, modules = (defaultdict(Counter) for _ in range(3))
    largest = defaultdict(list)
    totals = Counter()
    for folder, _, files in os.walk(root):
        for name in files:
            path = Path(folder) / name
            try:
                stat = path.stat()
            except OSError:
                totals["unreadable"] += 1
                continue
            rel = path.relative_to(root)
            ext = path.suffix.lower()
            actual = allocated(path, stat)
            sizes = dict(count=1, bytes=stat.st_size, allocated_bytes=actual or 0, unknown=int(actual is None))
            totals.update(sizes)
            extensions[ext].update(sizes)
            directories[rel.parts[0] if len(rel.parts) > 1 else "."].update(sizes)
            if ext in (".obj", ".o", ".pch", ".gch", ".a", ".lib"):
                key = rel.as_posix()
                module = key.partition("CMakeFiles/")[2].partition(".dir/")[0] or rel.parts[0]
                modules[module][ext] += stat.st_size
                group = "libraries" if ext in (".lib", ".a") else "pch" if ext in (".pch", ".gch") else "objects"
                largest[group].append((stat.st_size, key))
    return dict(total=totals, extensions=extensions, directories=directories, modules=modules,
                largest={k: sorted(v, reverse=True)[:30] for k, v in largest.items()})
