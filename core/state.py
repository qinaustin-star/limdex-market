"""Data-store paths for the Rolimons App (Unified App conventions)."""
import os
import sys


def root_dir():
    """App root (exe dir when frozen, source root when running from source)."""
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)  # exe dir, never onefile temp
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def data_dir():
    d = os.path.join(root_dir(), "data")
    os.makedirs(d, exist_ok=True)
    return d


def store_path(*parts):
    """Path under data\\ (creates parent dirs)."""
    path = os.path.join(data_dir(), *parts)
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    return path


def source_data_dir():
    """The source tree's <repo>\\data when this exe lives in <repo>\\dist."""
    if not getattr(sys, "frozen", False):
        return None
    exe_dir = os.path.dirname(sys.executable)
    if os.path.basename(exe_dir).lower() != "dist":
        return None
    cand = os.path.join(os.path.dirname(exe_dir), "data")
    return cand if os.path.isdir(cand) else None


def migrate_from_source():
    """One-time: pull the source tree's data\\ into the exe's data dir.

    Copies only files that are missing or older than the source's, so a file
    the exe already has never gets clobbered. Runs once per data dir (marker).
    """
    src = source_data_dir()
    if not src:
        return
    import shutil
    dst = data_dir()
    marker = os.path.join(dst, ".migrated-from-source")
    if os.path.exists(marker):
        return
    for root, _dirs, files in os.walk(src):
        rel = os.path.relpath(root, src)
        target = dst if rel == "." else os.path.join(dst, rel)
        os.makedirs(target, exist_ok=True)
        for fn in files:
            if fn == ".migrated-from-source":
                continue
            s = os.path.join(root, fn)
            d = os.path.join(target, fn)
            try:
                if os.path.exists(d) and os.path.getmtime(d) >= os.path.getmtime(s):
                    continue
                shutil.copy2(s, d)
            except OSError:
                pass
    try:
        with open(marker, "w", encoding="utf-8") as f:
            f.write("source data merged\n")
    except OSError:
        pass
