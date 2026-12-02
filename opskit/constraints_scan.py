#!/usr/bin/env python3
"""constraints_scan.py -- prompt header + compliance scan for external-agent output.

Lessons addressed (MASTER_lessons): H-03 (hard project constraints were never
passed to external agents; one rewrote a computational project into a lab
programme), and the M1 deliverable of R4 (inject a versioned constraints file
into every agent prompt; grep returned artefacts for forbidden terms).

  header CONSTRAINTS.md
      prints one line to put at the top of every agent prompt:
      CONSTRAINTS sha256=<sha of the file bytes> version=<version: field>
      (exit 2 if the file has no `version:` line in its first 30 lines)

  scan --constraints CONSTRAINTS.md PATH [PATH ...]
      reads forbidden regexes from the fenced block  ```forbidden ... ```
      (one per line, lines starting with # are comments, matching is
      case-insensitive unless the pattern says otherwise, e.g. (?-i:IAM)),
      scans text files under PATH line by line and prints
      path:line:pattern<TAB>excerpt for each hit. The constraints file itself
      is skipped. Exit 1 if anything matched, 0 if clean, 2 on input error.

Read only. Python 3.9+ standard library only.
"""

import argparse
import fnmatch
import hashlib
import json
import os
import re
import sys

RE_VERSION = re.compile(r"^\s*(?:[-*>#]\s*)*\**version\**\s*:\s*\**\s*(\S+?)\**\s*$", re.I)
RE_FENCE_OPEN = re.compile(r"^\s*(`{3,}|~{3,})\s*forbidden\s*$")
SKIP_DIRS = {".git", ".hg", ".svn", "__pycache__", "node_modules", ".venv", "venv"}


class InputError(Exception):
    pass


def file_sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def read_text(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return fh.read()
    except (OSError, UnicodeDecodeError) as exc:
        raise InputError("cannot read %s: %s" % (path, exc))


def find_version(text):
    for line in text.splitlines()[:30]:
        m = RE_VERSION.match(line)
        if m:
            return m.group(1)
    return None


def forbidden_patterns(text):
    lines = text.splitlines()
    pats, inside, fence, found = [], False, None, False
    for i, line in enumerate(lines, 1):
        if not inside:
            m = RE_FENCE_OPEN.match(line)
            if m:
                inside, fence, found = True, m.group(1), True
            continue
        if line.strip().startswith(fence[0] * 3) and line.strip().strip(fence[0]) == "":
            inside = False
            continue
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        try:
            rx = re.compile(s, re.I)
        except re.error as exc:
            raise InputError("bad regex on line %d of constraints file: %r (%s)" % (i, s, exc))
        pats.append((s, rx))
    if not found:
        raise InputError("no ```forbidden fenced block in constraints file")
    if inside:
        raise InputError("```forbidden block is not closed")
    if not pats:
        raise InputError("```forbidden block contains no patterns")
    return pats


def is_text(path, probe=8192):
    try:
        with open(path, "rb") as fh:
            chunk = fh.read(probe)
    except OSError:
        return False
    return b"\x00" not in chunk


def iter_files(paths):
    for p in paths:
        if os.path.isfile(p):
            yield p
            continue
        if not os.path.isdir(p):
            raise InputError("path not found: %s" % p)
        for dirpath, dirnames, filenames in os.walk(p):
            dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
            for name in sorted(filenames):
                yield os.path.join(dirpath, name)


def cmd_header(args):
    text = read_text(args.constraints)
    ver = find_version(text)
    line = "CONSTRAINTS sha256=%s version=%s" % (file_sha(args.constraints), ver or "MISSING")
    sys.stdout.write(line + "\n")
    if ver is None:
        sys.stderr.write("constraints_scan: no `version:` field in the first 30 lines\n")
        return 2
    return 0


def cmd_scan(args):
    pats = forbidden_patterns(read_text(args.constraints))
    skip_real = os.path.realpath(args.constraints)
    hits, scanned, skipped = [], 0, 0
    for path in iter_files(args.paths):
        if os.path.realpath(path) == skip_real:
            continue
        if any(fnmatch.fnmatch(path, g) or fnmatch.fnmatch(os.path.basename(path), g)
               for g in (args.exclude or [])):
            continue
        if args.max_bytes and os.path.getsize(path) > args.max_bytes:
            skipped += 1
            continue
        if not is_text(path):
            skipped += 1
            continue
        scanned += 1
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            for lineno, line in enumerate(fh, 1):
                for src, rx in pats:
                    if rx.search(line):
                        hits.append({"file": path, "line": lineno, "pattern": src,
                                     "text": line.strip()[:200]})
    if args.json:
        sys.stdout.write(json.dumps({"constraints": os.path.abspath(args.constraints),
                                     "constraints_sha256": file_sha(args.constraints),
                                     "files_scanned": scanned, "files_skipped": skipped,
                                     "hits": hits}, ensure_ascii=False, indent=2) + "\n")
    else:
        for h in hits:
            sys.stdout.write("%s:%d:%s\t%s\n" % (h["file"], h["line"], h["pattern"], h["text"]))
        sys.stderr.write("constraints_scan: %d hit(s) in %d text file(s) scanned (%d skipped)\n"
                         % (len(hits), scanned, skipped))
    return 1 if hits else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Constraints prompt header and compliance scan.")
    sub = ap.add_subparsers(dest="cmd")
    h = sub.add_parser("header", help="print the one-line prompt header")
    h.add_argument("constraints")
    s = sub.add_parser("scan", help="scan files for forbidden patterns")
    s.add_argument("--constraints", required=True)
    s.add_argument("--exclude", action="append", help="glob to skip (repeatable)")
    s.add_argument("--max-bytes", type=int, default=0, help="skip files larger than this (0 = no limit)")
    s.add_argument("--json", action="store_true")
    s.add_argument("paths", nargs="+")
    try:
        args = ap.parse_args(argv)
    except SystemExit as exc:
        return 2 if exc.code else 0
    if not args.cmd:
        ap.print_help(sys.stderr)
        return 2
    try:
        return cmd_header(args) if args.cmd == "header" else cmd_scan(args)
    except InputError as exc:
        sys.stderr.write("constraints_scan: error: %s\n" % exc)
        return 2


if __name__ == "__main__":
    sys.exit(main())
