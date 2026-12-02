"""Shared helpers for opskit tests (stdlib only)."""

import json
import os
import subprocess
import sys

TESTS = os.path.dirname(os.path.abspath(__file__))
OPSKIT = os.path.dirname(TESTS)
FIXTURES = os.path.join(TESTS, "fixtures")

if OPSKIT not in sys.path:
    sys.path.insert(0, OPSKIT)


def run_tool(tool, *args, cwd=None):
    """Run an opskit tool in an isolated interpreter; return (rc, stdout, stderr)."""
    cmd = [sys.executable, "-I", os.path.join(OPSKIT, tool)] + [str(a) for a in args]
    p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       universal_newlines=True, cwd=cwd)
    return p.returncode, p.stdout, p.stderr


def load_json(path):
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def read_bytes(path):
    with open(path, "rb") as fh:
        return fh.read()


def write_json(path, obj):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(obj, fh)
    return path


def tree_snapshot(root):
    """{relpath: (size, mtime_ns)} for every file and dir under root."""
    snap = {}
    for dirpath, dirnames, filenames in os.walk(root):
        for name in dirnames + filenames:
            p = os.path.join(dirpath, name)
            st = os.stat(p)
            snap[os.path.relpath(p, root)] = (st.st_size if name in filenames else None, st.st_mtime_ns)
    return snap
