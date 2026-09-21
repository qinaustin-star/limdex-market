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
    marker = os.path.join(dst, ".migrated-from-source-2")
    if os.path.exists(marker):
        return
    for root, _dirs, files in os.walk(src):
        rel = os.path.relpath(root, src)
        target = dst if rel == "." else os.path.join(dst, rel)
        os.makedirs(target, exist_ok=True)
        for fn in files:
            if fn == ".migrated-from-source-2":
                continue
            s = os.path.join(root, fn)
            d = os.path.join(target, fn)
            try:
                if os.path.exists(d) and os.path.getmtime(d) >= os.path.getmtime(s):
                    continue
                shutil.copy2(s, d)
            except OSError:
                pass
    _merge_config(src, dst)
    try:
        with open(marker, "w", encoding="utf-8") as f:
            f.write("source data merged\n")
    except OSError:
        pass


def _is_blank(v):
    return v is None or v == "" or v == []


def _fill_blank(dst, src):
    """Recursively fill blank parts of dst from src (non-blank values win)."""
    if isinstance(dst, dict):
        out = dict(dst)
        if isinstance(src, dict):
            for k, v in src.items():
                out[k] = _fill_blank(out.get(k), v)
        return out
    if _is_blank(dst):
        return src
    return dst


def _merge_config(src, dst):
    """One-time: fill blank config values from the source config."""
    import json
    s_path = os.path.join(src, "config.json")
    d_path = os.path.join(dst, "config.json")
    if not (os.path.isfile(s_path) and os.path.isfile(d_path)):
        return
    try:
        with open(s_path, encoding="utf-8") as f:
            s_cfg = json.load(f)
        with open(d_path, encoding="utf-8") as f:
            d_cfg = json.load(f)
        merged = _fill_blank(d_cfg, s_cfg)
        if merged != d_cfg:
            tmp = d_path + ".merge.tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(merged, f, indent=2)
            os.replace(tmp, d_path)
    except (OSError, ValueError):
        pass
