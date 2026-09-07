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
