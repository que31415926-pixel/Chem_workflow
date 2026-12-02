#!/usr/bin/env python3
"""lane_status.py -- read-only, step-level (task-level) status scan of a job lane.

Lessons addressed (MASTER_lessons): H-10 (monitoring only at job level: a
failed step stayed hidden ~28 h because a sibling step was still running),
H-11 (monitoring that depended on local process tables / UI; the execution
side should write a heartbeat + status.json that reviewers read as evidence).

Design rules
  * Read only: never writes into JOBS_ROOT, never sends signals, never kills,
    never touches flag files. The only file written is --out (atomically),
    which is refused if it lies inside JOBS_ROOT.
  * Meant for cron (every 5 min); no daemon.
  * All times are UTC ISO 8601 with a trailing Z.
  * Python 3.9+ standard library only.

Default layout (matches the existing lane; override with --layout JSON):
  JOBS_ROOT/<job>/<NN_step>/{START,END,DONE,FAILED,WAITING}, *.out
  JOBS_ROOT/<job>/JOB_DONE

Retry semantics: a FAILED / DONE / END flag whose mtime is older than START
belongs to an earlier attempt and is ignored (hint: "old flag(s) overridden");
likewise a log older than START is not judged by its tail.

A job or step directory that cannot be read gets state "unreadable" (with the
error) and the rest of the scan continues.

Step state precedence:
  failed  : FAILED flag, or the newest *.out tail shows an error termination
            ("aborting" / "error termination") without ORCA TERMINATED NORMALLY
  done    : DONE flag, or END flag + ORCA TERMINATED NORMALLY in the tail
  unknown : END flag without DONE/FAILED and without a normal termination
  stale   : START without END and the newest *.out (or START itself if there
            is no log) not modified for more than --stale-hours
  running : START without END otherwise
  waiting : WAITING flag only (WAITING is ignored once START exists)
  queued  : no flag at all

Exit codes: 0 status written, 2 input error.
"""

import argparse
import datetime
import fnmatch
import json
import os
import re
import shutil
import sys

SCHEMA = "lane-status/1"

DEFAULT_LAYOUT = {
    "step_dir_regex": r"^\d{2,}_",
    "flags": {"start": "START", "end": "END", "done": "DONE",
              "failed": "FAILED", "waiting": "WAITING"},
    "job_done": "JOB_DONE",
    "log_glob": "*.out",
    "tail_bytes": 4096,
    "normal_regex": r"ORCA TERMINATED NORMALLY",
    "error_regex": r"aborting|error termination",
}

STATES = ("queued", "running", "done", "failed", "waiting", "stale", "unknown", "unreadable")


class InputError(Exception):
    pass


def iso(ts):
    if ts is None:
        return None
    return datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(text):
    text = text.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.datetime.fromisoformat(text)
    if dt.tzinfo is None:
        raise ValueError("timestamp without time zone: %s" % text)
    return dt.timestamp()


def is_within(path, directory):
    path = os.path.realpath(path)
    directory = os.path.realpath(directory)
    return path == directory or path.startswith(directory.rstrip(os.sep) + os.sep)


def load_layout(path):
    layout = json.loads(json.dumps(DEFAULT_LAYOUT))
    if path:
        try:
            with open(path, "r", encoding="utf-8") as fh:
                user = json.load(fh)
        except (OSError, ValueError) as exc:
            raise InputError("cannot read layout %s: %s" % (path, exc))
        for key, val in user.items():
            if key not in layout:
                raise InputError("unknown layout key: %s" % key)
            if key == "flags":
                layout["flags"].update(val)
            else:
                layout[key] = val
    return layout


def load_expected(path):
    if not path:
        return []
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        raise InputError("cannot read expected-hours file %s: %s" % (path, exc))
    if not isinstance(data, dict):
        raise InputError("expected-hours file must be a JSON object {\"<job>/<step>\": hours}")
    items = []
    for key, val in data.items():
        if isinstance(val, bool) or not isinstance(val, (int, float)) or val <= 0:
            raise InputError("expected hours for %s must be a positive number" % key)
        items.append((key, float(val)))
    return items


def expected_for(items, key):
    for pat, hours in items:          # exact match first
        if pat == key:
            return hours
    for pat, hours in items:          # then globs, in file order
        if fnmatch.fnmatchcase(key, pat):
            return hours
    return None


def mtime(path):
    """mtime, or None if the file does not exist. Other errors (permission) propagate."""
    try:
        return os.stat(path).st_mtime
    except (FileNotFoundError, NotADirectoryError):
        return None


def read_tail(path, nbytes):
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - nbytes))
            return fh.read().decode("utf-8", errors="replace")
    except FileNotFoundError:   # vanished between listing and reading
        return None


def newest_log(step_dir, names, log_glob):
    best, best_m = None, None
    for name in names:
        if not fnmatch.fnmatchcase(name, log_glob):
            continue
        path = os.path.join(step_dir, name)
        if not os.path.isfile(path):
            continue
        m = mtime(path)
        if m is not None and (best_m is None or m > best_m):
            best, best_m = path, m
    return best, best_m


def classify_step(step_dir, layout, now, stale_h):
    names = os.listdir(step_dir)           # raises if the step dir is unreadable
    fl = layout["flags"]
    flag = {k: (mtime(os.path.join(step_dir, name)) if name in names else None)
            for k, name in fl.items()}
    log, log_m = newest_log(step_dir, names, layout["log_glob"])
    started = flag["start"]
    notes = []

    # retry semantics: terminal flags older than START belong to an earlier attempt
    overridden = []
    if started is not None:
        for k in ("failed", "done", "end"):
            if flag[k] is not None and flag[k] < started:
                overridden.append(fl[k])
                flag[k] = None
    if overridden:
        notes.append("START newer than %s: old flag(s) overridden, treated as a new attempt"
                     % "/".join(overridden))
    # a log older than START is from an earlier attempt: do not judge by its tail
    log_current = log is not None and (started is None or log_m >= started)
    tail = read_tail(log, int(layout["tail_bytes"])) if log_current else None
    normal = bool(tail and re.search(layout["normal_regex"], tail))
    err_m = re.search(layout["error_regex"], tail, re.I) if tail else None
    error = bool(err_m) and not normal

    if log is None:
        hint = "no log"
    elif not log_current:
        hint = "log predates START (earlier attempt), tail ignored"
    elif normal:
        hint = "ORCA TERMINATED NORMALLY"
    elif error:
        line = tail[tail.rfind("\n", 0, err_m.start()) + 1:].split("\n", 1)[0].strip()
        hint = "error: " + line[:160]
    else:
        lines = [l.strip() for l in (tail or "").splitlines() if l.strip()]
        hint = "last: " + (lines[-1][:160] if lines else "(empty)")

    ended = flag["end"]
    if flag["failed"] is not None or error:
        state = "failed"
    elif flag["done"] is not None:
        state = "done"
        ended = ended if ended is not None else flag["done"]
    elif ended is not None:
        state = "done" if normal else "unknown"
        if state == "done":
            notes.append("END without DONE flag")
        else:
            notes.append("END without DONE/FAILED and no normal termination")
    elif started is not None:
        ref = log_m if log_current else started
        state = "stale" if (now - ref) / 3600.0 > stale_h else "running"
    elif flag["waiting"] is not None:
        state = "waiting"
    else:
        state = "queued"
    if state == "failed" and ended is None:
        ended = flag["failed"] if flag["failed"] is not None else log_m
    if flag["waiting"] is not None and started is not None:
        notes.append("WAITING flag ignored: START present")
    if notes:
        hint += " (" + "; ".join(notes) + ")"
    return {"state": state, "started": started, "ended": ended,
            "log": log, "log_m": log_m, "hint": hint}


def unreadable_entry(job, step, exc):
    return {"job": job, "step": step, "state": "unreadable",
            "started_utc": None, "ended_utc": None, "last_log_mtime_utc": None,
            "log_file": None, "age_h": None, "expected_h": None, "overdue": False,
            "log_tail_hint": "unreadable: %s" % exc, "error": "%s: %s" % (type(exc).__name__, exc)}


def scan(root, layout, now, stale_h, expected_items, overdue_factor, warnings):
    step_re = re.compile(layout["step_dir_regex"])
    steps, jobs = [], []
    for job in sorted(os.listdir(root)):
        jdir = os.path.join(root, job)
        try:
            if job.startswith(".") or not os.path.isdir(jdir):
                continue
            step_names = sorted(s for s in os.listdir(jdir)
                                if step_re.search(s) and os.path.isdir(os.path.join(jdir, s)))
            job_done = mtime(os.path.join(jdir, layout["job_done"])) is not None
        except OSError as exc:
            warnings.append("job %s unreadable: %s" % (job, exc))
            jobs.append({"job": job, "job_done": None, "n_steps": None, "error": str(exc)})
            steps.append(unreadable_entry(job, None, exc))
            continue
        jobs.append({"job": job, "job_done": job_done, "n_steps": len(step_names)})
        for step in step_names:
            try:
                c = classify_step(os.path.join(jdir, step), layout, now, stale_h)
            except OSError as exc:
                warnings.append("step %s/%s unreadable: %s" % (job, step, exc))
                steps.append(unreadable_entry(job, step, exc))
                continue
            age_h = None
            if c["started"] is not None:
                end = c["ended"] if c["state"] in ("done", "failed", "unknown") and c["ended"] else now
                age_h = round(max(0.0, end - c["started"]) / 3600.0, 3)
            key = "%s/%s" % (job, step)
            exp_h = expected_for(expected_items, key)
            overdue = bool(exp_h is not None and age_h is not None
                           and c["state"] in ("running", "stale")
                           and age_h > overdue_factor * exp_h)
            steps.append({
                "job": job, "step": step, "state": c["state"],
                "started_utc": iso(c["started"]), "ended_utc": iso(c["ended"]),
                "last_log_mtime_utc": iso(c["log_m"]),
                "log_file": os.path.basename(c["log"]) if c["log"] else None,
                "age_h": age_h, "expected_h": exp_h, "overdue": overdue,
                "log_tail_hint": c["hint"],
            })
    return steps, jobs


def free_mem_gb():
    try:
        with open("/proc/meminfo", "r") as fh:
            for line in fh:
                if line.startswith("MemAvailable:"):
                    return round(int(line.split()[1]) / 1024.0 / 1024.0, 2)
    except (OSError, ValueError, IndexError):
        pass
    return None


def load_prev(path, warnings):
    if not path or not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as fh:
            prev = json.load(fh)
        if prev.get("schema") != SCHEMA:
            warnings.append("state-file %s has schema %r, ignored" % (path, prev.get("schema")))
            return None
        return prev
    except (OSError, ValueError, AttributeError) as exc:
        warnings.append("state-file %s unreadable (%s); heartbeat restarts at 1" % (path, exc))
        return None


def diff_states(prev, steps):
    old = {}
    if prev and isinstance(prev.get("steps"), list):
        for s in prev["steps"]:
            if isinstance(s, dict):
                old[(s.get("job"), s.get("step"))] = (s.get("state"), bool(s.get("overdue")))
    new = {(s["job"], s["step"]): (s["state"], s["overdue"]) for s in steps}
    changes = []
    for key in sorted(set(old) | set(new), key=lambda k: (str(k[0]), str(k[1]))):
        o, n = old.get(key), new.get(key)
        if o == n:
            continue
        ch = {"job": key[0], "step": key[1],
              "from": o[0] if o else None, "to": n[0] if n else None}
        if o and n and o[1] != n[1]:
            ch["overdue_from"], ch["overdue_to"] = o[1], n[1]
        changes.append(ch)
    return changes


def main(argv=None):
    ap = argparse.ArgumentParser(description="Read-only step-level status scan of a job lane.")
    ap.add_argument("--root", required=True, help="JOBS_ROOT")
    ap.add_argument("--node", required=True, help="node name written into status.json")
    ap.add_argument("--state-file", help="previous status.json (for heartbeat_seq and changes); may equal --out")
    ap.add_argument("--out", required=True, help="status.json to write (outside JOBS_ROOT)")
    ap.add_argument("--expect", help="expected hours JSON {\"<job>/<step>\" or glob: hours}")
    ap.add_argument("--stale-hours", type=float, default=6.0, help="START without END and no log update for this long -> stale (default 6)")
    ap.add_argument("--overdue-factor", type=float, default=1.6, help="overdue when age_h > factor x expected_h (default 1.6)")
    ap.add_argument("--layout", help="layout JSON overriding the default flag/dir names")
    ap.add_argument("--scratch", help="path for scratch_free_gb (default: --root)")
    ap.add_argument("--now", help=argparse.SUPPRESS)  # ISO time override for replay/tests
    try:
        args = ap.parse_args(argv)
    except SystemExit as exc:
        return 2 if exc.code else 0

    try:
        if not os.path.isdir(args.root):
            raise InputError("JOBS_ROOT not found: %s" % args.root)
        if is_within(args.out, args.root):
            raise InputError("--out %s is inside JOBS_ROOT; refusing to write there" % args.out)
        if args.stale_hours <= 0 or args.overdue_factor <= 0:
            raise InputError("--stale-hours and --overdue-factor must be > 0")
        layout = load_layout(args.layout)
        expected = load_expected(args.expect)
        now = parse_iso(args.now) if args.now else \
            datetime.datetime.now(datetime.timezone.utc).timestamp()
    except (InputError, ValueError) as exc:
        sys.stderr.write("lane_status: error: %s\n" % exc)
        return 2

    warnings = []
    prev = load_prev(args.state_file, warnings)
    try:
        prev_seq = int(prev.get("heartbeat_seq", 0)) if prev else 0
    except (TypeError, ValueError):
        prev_seq = 0
        warnings.append("state-file heartbeat_seq not an integer; restarting at 1")

    try:
        steps, jobs = scan(args.root, layout, now, args.stale_hours, expected, args.overdue_factor, warnings)
    except OSError as exc:   # JOBS_ROOT itself unreadable
        sys.stderr.write("lane_status: error: cannot list JOBS_ROOT %s: %s\n" % (args.root, exc))
        return 2
    counts = {s: 0 for s in STATES}
    for s in steps:
        counts[s["state"]] += 1
    counts["overdue"] = sum(1 for s in steps if s["overdue"])
    counts["total"] = len(steps)
    try:
        scratch_free = round(shutil.disk_usage(args.scratch or args.root).free / 1024.0 ** 3, 2)
    except OSError:
        scratch_free = None

    status = {
        "schema": SCHEMA,
        "node": args.node,
        "ts_utc": iso(now),
        "heartbeat_seq": prev_seq + 1,
        "root": os.path.abspath(args.root),
        "host_free_mem_gb": free_mem_gb(),
        "scratch_free_gb": scratch_free,
        "params": {"stale_hours": args.stale_hours, "overdue_factor": args.overdue_factor,
                   "expected_file": os.path.abspath(args.expect) if args.expect else None},
        "steps": steps,
        "jobs": jobs,
        "counts": counts,
        "changes_since_prev": diff_states(prev, steps),
        "prev_ts_utc": prev.get("ts_utc") if prev else None,
        "warnings": warnings,
    }
    out_dir = os.path.dirname(os.path.abspath(args.out))
    tmp = os.path.join(out_dir, ".%s.tmp.%d" % (os.path.basename(args.out), os.getpid()))
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(status, fh, indent=2, ensure_ascii=False)
        fh.write("\n")
    os.replace(tmp, args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
