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
      is skipped. Files that cannot be scanned (binary, not UTF-8 / no BOM,
      symlinks, special files, over --max-bytes, unreadable) are listed.
      Exit 1 if anything matched; else 4 if any file was skipped (unless
      --allow-skip); else 0. Exit 2 on input error.

Read only. Python 3.9+ standard library only.
"""

import argparse
import fnmatch
import hashlib
import json
import os
import re
import stat as _stat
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


BOMS = ((b"\xef\xbb\xbf", "utf-8-sig"), (b"\xff\xfe\x00\x00", "utf-32"), (b"\x00\x00\xfe\xff", "utf-32"),
        (b"\xff\xfe", "utf-16"), (b"\xfe\xff", "utf-16"))


def load_text(path, max_bytes):
    """Return (text, None) or (None, reason why the file was not scanned)."""
    try:
        st = os.lstat(path)
    except OSError as exc:
        return None, "unreadable: %s" % exc
    if _stat.S_ISLNK(st.st_mode):
        return None, "symlink (not followed)"
    if not _stat.S_ISREG(st.st_mode):
        return None, "not a regular file"
    if max_bytes and st.st_size > max_bytes:
        return None, "larger than --max-bytes (%d bytes)" % st.st_size
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError as exc:
        return None, "unreadable: %s" % exc
    for bom, enc in BOMS:
        if data.startswith(bom):
            try:
                return data.decode(enc), None
            except UnicodeDecodeError:
                return None, "undecodable (%s BOM but invalid data)" % enc
    if b"\x00" in data:
        return None, "binary (NUL bytes; e.g. .docx/.pdf or UTF-16 without BOM)"
    try:
        return data.decode("utf-8"), None
    except UnicodeDecodeError:
        return None, "undecodable (not UTF-8)"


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
    hits, scanned, skipped = [], 0, []
    for path in iter_files(args.paths):
        if os.path.realpath(path) == skip_real:
            continue
        if any(fnmatch.fnmatch(path, g) or fnmatch.fnmatch(os.path.basename(path), g)
               for g in (args.exclude or [])):
            continue
        text, reason = load_text(path, args.max_bytes)
        if text is None:
            skipped.append({"file": path, "reason": reason})
            continue
        scanned += 1
        for lineno, line in enumerate(text.splitlines(), 1):
            for src, rx in pats:
                if rx.search(line):
                    hits.append({"file": path, "line": lineno, "pattern": src,
                                 "text": line.strip()[:200]})
    if args.json:
        sys.stdout.write(json.dumps({"constraints": os.path.abspath(args.constraints),
                                     "constraints_sha256": file_sha(args.constraints),
                                     "files_scanned": scanned, "files_skipped": len(skipped),
                                     "skipped": skipped, "hits": hits}, ensure_ascii=False, indent=2) + "\n")
    else:
        for h in hits:
            sys.stdout.write("%s:%d:%s\t%s\n" % (h["file"], h["line"], h["pattern"], h["text"]))
        for sk in skipped:
            sys.stderr.write("constraints_scan: SKIPPED %s -- %s\n" % (sk["file"], sk["reason"]))
        sys.stderr.write("constraints_scan: %d hit(s) in %d text file(s) scanned (%d skipped)\n"
                         % (len(hits), scanned, len(skipped)))
    if hits:
        return 1
    if skipped and not args.allow_skip:
        sys.stderr.write("constraints_scan: %d file(s) NOT scanned -> exit 4 (incomplete); "
                         "convert them to text or pass --allow-skip\n" % len(skipped))
        return 4
    return 0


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
    s.add_argument("--allow-skip", action="store_true",
                   help="exit 0 even if some files could not be scanned (they are still listed)")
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
