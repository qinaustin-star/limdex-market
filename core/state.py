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
    """Import only into a fresh dist installation, never over an existing profile."""
    from pathlib import Path
    import shutil
    import tempfile

    dst = Path(root_dir()) / "data"
    if os.path.lexists(dst):
        return
    source = source_data_dir()
    if not source:
        return
    src = Path(source)
    if src.is_symlink() or src.is_junction():
        raise OSError("Cannot import a linked data folder.")
    # A locked file must leave both the source and the next launch recoverable.
    # A sibling stage keeps the final rename on the same Windows volume.
    with tempfile.TemporaryDirectory(dir=dst.parent, prefix=".limdex-import-") as temp:
        staged = Path(temp) / "data"
        staged.mkdir()

        def copy_folder(folder, target):
            # iterdir propagates permission failures instead of skipping files.
            for item in folder.iterdir():
                if item.is_symlink() or item.is_junction():
                    raise OSError("Cannot import linked profile files.")
                if item == src / ".migrated-from-source-2":
                    continue
                child = target / item.name
                if item.is_dir():
                    child.mkdir()
                    copy_folder(item, child)
                elif item.is_file():
                    shutil.copy2(item, child)
                else:
                    raise OSError("Cannot import an unsupported profile file.")

        copy_folder(src, staged)
        (staged / ".migrated-from-source-2").write_text("source data imported\n", encoding="utf-8")
        staged.rename(dst)
