#!/usr/bin/env python3
"""deviations.py -- append-only deviation register (DR) and "effective rules" view.

Lessons addressed (MASTER_lessons): B-04 (after a freeze, changes piled up as
appendices / revisions / supplements that nobody could track), B-05
(deviations hung for days because every one waited for the PI; no tiers).

Register format: JSON Lines, one deviation per line, fields in this order:
  id, ts_utc, stage, tier (A|B|C), rule_ref, change, quantified_impact,
  science_changed (bool), decided_by (auto|claude|user),
  status (proposed|active|superseded|rejected), supersedes ([ids])

Tamper evidence: a sidecar ".<stem>.chain" next to the register (for
deviations.jsonl: .deviations.chain) holds one cumulative sha256 per line:
  h_0 = "0"*64 ;  h_i = sha256(h_{i-1} + "\\n" + line_i)
`validate` recomputes the chain; an edited, deleted or hand-appended line is
reported. `add` refuses to append to a register that does not validate.

How decisions are recorded without editing history (append-only):
  * approve a proposal  -> add an `active` entry with supersedes=[proposal id];
    the proposal and whatever the proposal itself superseded become superseded.
  * replace an active deviation -> add an `active` entry superseding it.
  * reject a proposal   -> add a `rejected` entry with supersedes=[proposal id].
    (A `rejected` entry may only target proposals; to revoke an active
    deviation add an `active` entry that supersedes it.)
  * an entry superseding a tier-C entry must be decided_by=user.

Subcommands: add, validate, effective, pending.  Python 3.9+ stdlib only.
Exit codes: 0 ok, 1 rule violation / tamper detected / append refused,
2 input error.
"""

import argparse
import datetime
import hashlib
import json
import os
import re
import sys

try:
    import fcntl  # POSIX (Linux, macOS)
except ImportError:  # pragma: no cover
    fcntl = None

FIELDS = ["id", "ts_utc", "stage", "tier", "rule_ref", "change", "quantified_impact",
          "science_changed", "decided_by", "status", "supersedes"]
# optional fields, stored after the required ones when present
OPTIONAL_FIELDS = ["direction", "first_result_seen_at", "legacy_id", "source_ref"]
TIERS = ("A", "B", "C")
TIER_RANK = {"A": 0, "B": 1, "C": 2}
DECIDERS = ("auto", "claude", "user")
STATUSES = ("proposed", "active", "superseded", "rejected")
RE_ID = re.compile(r"^DR-([A-Za-z0-9]+)-(\d{4,})$")
RE_STAGE = re.compile(r"^[A-Za-z0-9]+$")
RE_TS = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
GENESIS = "0" * 64


class InputError(Exception):
    pass


# --------------------------------------------------------------------------
# io

def chain_path(register):
    d, base = os.path.split(os.path.abspath(register))
    stem = base.rsplit(".", 1)[0] if "." in base else base
    return os.path.join(d, ".%s.chain" % stem)


def utc_now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_ts(text):
    return datetime.datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(
        tzinfo=datetime.timezone.utc).timestamp()


def now_ts(override):
    if override:
        if not RE_TS.match(override):
            raise InputError("--now must look like 2026-01-31T12:00:00Z")
        return parse_ts(override)
    return datetime.datetime.now(datetime.timezone.utc).timestamp()


def next_hash(prev, line):
    return hashlib.sha256((prev + "\n" + line).encode("utf-8")).hexdigest()


def read_raw(register):
    """Return (lines without newline, ends_with_newline)."""
    if not os.path.exists(register):
        return [], True
    with open(register, "rb") as fh:
        data = fh.read()
    text = data.decode("utf-8")
    ends_nl = text.endswith("\n") or text == ""
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return lines, ends_nl


def read_chain(register):
    cp = chain_path(register)
    if not os.path.exists(cp):
        return None
    out = []
    with open(cp, "r", encoding="utf-8") as fh:
        for raw in fh:
            raw = raw.strip()
            if raw:
                parts = raw.split()
                out.append(parts[-1])
    return out


def serialize(entry):
    out = {k: entry[k] for k in FIELDS}
    for k in OPTIONAL_FIELDS:
        if entry.get(k) is not None:
            out[k] = entry[k]
    return json.dumps(out, ensure_ascii=False)


# --------------------------------------------------------------------------
# validation

def check_entry_fields(e, where):
    errs, warns = [], []
    if not isinstance(e, dict):
        return ["%s: not a JSON object" % where], warns
    missing = [k for k in FIELDS if k not in e]
    if missing:
        errs.append("%s: missing field(s) %s" % (where, ", ".join(missing)))
        return errs, warns
    extra = [k for k in e if k not in FIELDS and k not in OPTIONAL_FIELDS]
    if extra:
        warns.append("%s: unknown field(s) %s" % (where, ", ".join(extra)))
    for k in OPTIONAL_FIELDS:
        if e.get(k) is not None and (not isinstance(e[k], str) or not e[k].strip()):
            errs.append("%s: optional field %s must be a non-empty string when present" % (where, k))
    if isinstance(e.get("first_result_seen_at"), str) and not RE_TS.match(e["first_result_seen_at"]):
        errs.append("%s: first_result_seen_at must be YYYY-MM-DDTHH:MM:SSZ" % where)
    for k in ("id", "ts_utc", "stage", "rule_ref", "change", "quantified_impact"):
        if not isinstance(e[k], str) or not e[k].strip():
            errs.append("%s: %s must be a non-empty string" % (where, k))
    if e["tier"] not in TIERS:
        errs.append("%s: tier must be one of %s" % (where, "|".join(TIERS)))
    if e["decided_by"] not in DECIDERS:
        errs.append("%s: decided_by must be one of %s" % (where, "|".join(DECIDERS)))
    if e["status"] not in STATUSES:
        errs.append("%s: status must be one of %s" % (where, "|".join(STATUSES)))
    if not isinstance(e["science_changed"], bool):
        errs.append("%s: science_changed must be true/false" % where)
    if not isinstance(e["supersedes"], list) or not all(isinstance(x, str) for x in e["supersedes"]):
        errs.append("%s: supersedes must be a list of ids" % where)
    if isinstance(e["ts_utc"], str) and not RE_TS.match(e["ts_utc"]):
        errs.append("%s: ts_utc must be YYYY-MM-DDTHH:MM:SSZ" % where)
    if isinstance(e["id"], str):
        m = RE_ID.match(e["id"])
        if not m:
            errs.append("%s: id %r must look like DR-<STAGE>-0001" % (where, e["id"]))
        elif isinstance(e["stage"], str) and m.group(1) != e["stage"]:
            errs.append("%s: id %s does not match stage %s" % (where, e["id"], e["stage"]))
    return errs, warns


def check_rules(e, by_id, where):
    """Tier / cross-reference rules for one entry given the earlier entries."""
    errs, warns = [], []
    if e["science_changed"] is True and e["tier"] != "C":
        errs.append("%s: science_changed=true must be tier C (got tier %s)" % (where, e["tier"]))
    if e["tier"] == "C" and e["status"] != "proposed" and e["decided_by"] != "user":
        errs.append("%s: tier C (status %s) must be decided_by=user" % (where, e["status"]))
    # every entry reachable through supersedes (cascade: proposal -> its targets -> ...)
    tier_c_reached = [x["id"] for x in supersede_closure(e, by_id) if x["tier"] == "C"]
    if tier_c_reached:
        if e["status"] == "active" and e["decided_by"] != "user":
            errs.append("%s: supersedes (directly or by cascade) tier-C entr%s %s, must be decided_by=user"
                        % (where, "y" if len(tier_c_reached) == 1 else "ies", ", ".join(tier_c_reached)))
        if e["status"] == "proposed" and e["tier"] != "C":
            errs.append("%s: a proposal that would supersede tier-C entr%s %s must itself be tier C"
                        % (where, "y" if len(tier_c_reached) == 1 else "ies", ", ".join(tier_c_reached)))
    seen = set()
    for ref in e["supersedes"]:
        if ref == e["id"]:
            errs.append("%s: supersedes itself" % where)
            continue
        if ref in seen:
            warns.append("%s: duplicate supersedes ref %s" % (where, ref))
        seen.add(ref)
        target = by_id.get(ref)
        if target is None:
            errs.append("%s: supersedes unknown or later id %s" % (where, ref))
            continue
        if target["tier"] == "C" and e["status"] == "rejected" and e["decided_by"] != "user":
            errs.append("%s: decides on tier-C entry %s, must be decided_by=user" % (where, ref))
        if e["status"] == "active" and target["status"] == "proposed":
            # an approval may not downgrade what it approves
            if TIER_RANK[e["tier"]] < TIER_RANK[target["tier"]]:
                errs.append("%s: approves %s (tier %s) with lower tier %s"
                            % (where, ref, target["tier"], e["tier"]))
            if target["science_changed"] and not e["science_changed"]:
                errs.append("%s: approves %s (science_changed=true) with science_changed=false"
                            % (where, ref))
        if e["status"] == "rejected" and target["status"] != "proposed":
            errs.append("%s: a rejected entry may only target proposals (%s is %s)"
                        % (where, ref, target["status"]))
    if e["status"] == "superseded":
        warns.append("%s: recorded with status=superseded; normally superseding is derived" % where)
    return errs, warns


def supersede_closure(e, by_id):
    """Entries reachable from e through supersedes, transitively (earlier entries only)."""
    out, seen, stack = [], set(), list(e.get("supersedes") or [])
    while stack:
        ref = stack.pop()
        if ref in seen or ref == e.get("id"):
            continue
        seen.add(ref)
        t = by_id.get(ref)
        if t is None:
            continue
        out.append(t)
        stack.extend(t.get("supersedes") or [])
    return out


def load_and_validate(register, verify_chain=True):
    """Return (entries, errors, warnings, chain_hashes)."""
    errs, warns = [], []
    lines, ends_nl = read_raw(register)
    entries, by_id = [], {}
    if lines and not ends_nl:
        errs.append("register does not end with a newline (edited by hand?)")
    last_ts = None
    hashes = []
    h = GENESIS
    for i, line in enumerate(lines, 1):
        h = next_hash(h, line)
        hashes.append(h)
        where = "line %d" % i
        try:
            e = json.loads(line)
        except ValueError as exc:
            errs.append("%s: invalid JSON (%s)" % (where, exc))
            continue
        fe, fw = check_entry_fields(e, where)
        errs += fe
        warns += fw
        if fe:
            continue
        where = "line %d (%s)" % (i, e["id"])
        if e["id"] in by_id:
            errs.append("%s: duplicate id" % where)
        if e.get("legacy_id") and any(x.get("legacy_id") == e["legacy_id"] for x in entries):
            errs.append("%s: duplicate legacy_id %s" % (where, e["legacy_id"]))
        ts = parse_ts(e["ts_utc"])
        if last_ts is not None and ts < last_ts:
            errs.append("%s: ts_utc %s earlier than previous line" % (where, e["ts_utc"]))
        last_ts = ts
        re_, rw = check_rules(e, by_id, where)
        errs += re_
        warns += rw
        by_id.setdefault(e["id"], e)
        entries.append(e)

    if verify_chain:
        chain = read_chain(register)
        if chain is None:
            if lines:
                errs.append("chain file %s missing" % chain_path(register))
        else:
            for i in range(min(len(chain), len(hashes))):
                if chain[i] != hashes[i]:
                    errs.append("chain mismatch at line %d: history was modified (line %d or earlier)"
                                % (i + 1, i + 1))
                    break
            if len(chain) > len(hashes):
                errs.append("register has %d line(s) but chain has %d: line(s) deleted or truncated"
                            % (len(hashes), len(chain)))
            elif len(chain) < len(hashes):
                errs.append("line(s) %d..%d not in chain: appended without deviations.py"
                            % (len(chain) + 1, len(hashes)))
    return entries, errs, warns, hashes


# --------------------------------------------------------------------------
# effective status

def effective_status(entries):
    """id -> {"status": ..., "by": id or None}"""
    by_id = {e["id"]: e for e in entries}
    eff = {e["id"]: {"status": e["status"], "by": None} for e in entries}

    def supersede(target, by, depth=0):
        if target not in eff or depth > 50:
            return
        if eff[target]["status"] in ("superseded", "rejected") and eff[target]["by"]:
            return
        was_proposal = by_id[target]["status"] == "proposed"
        eff[target] = {"status": "superseded", "by": by}
        if was_proposal:  # approving a proposal carries out what it proposed
            for t in by_id[target]["supersedes"]:
                if eff.get(t, {}).get("status") in ("active", "proposed"):
                    supersede(t, by, depth + 1)

    for e in entries:
        if e["status"] == "active":
            for ref in e["supersedes"]:
                supersede(ref, e["id"])
        elif e["status"] == "rejected":
            for ref in e["supersedes"]:
                if eff.get(ref, {}).get("status") == "proposed":
                    eff[ref] = {"status": "rejected", "by": e["id"]}
    return eff


# --------------------------------------------------------------------------
# subcommands

def lock(register):
    cp = chain_path(register)
    fh = open(cp, "a+")
    if fcntl is not None:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
    return fh


def parse_bool(text):
    t = str(text).strip().lower()
    if t in ("true", "yes", "1"):
        return True
    if t in ("false", "no", "0"):
        return False
    raise InputError("expected true/false, got %r" % text)


def build_new_entry(args):
    if args.json:
        raw = args.json
        if raw.startswith("@"):
            with open(raw[1:], "r", encoding="utf-8") as fh:
                raw = fh.read()
        try:
            data = json.loads(raw)
        except ValueError as exc:
            raise InputError("--json is not valid JSON: %s" % exc)
        if not isinstance(data, dict):
            raise InputError("--json must be an object")
        for k in ("id", "ts_utc"):
            if k in data:
                raise InputError("%s is assigned automatically; remove it from --json" % k)
        supported = [k for k in FIELDS if k not in ("id", "ts_utc")] + OPTIONAL_FIELDS
        unknown = sorted(k for k in data if k not in supported)
        if unknown:
            # never drop data silently: the register is append-only
            raise InputError("unknown field(s) in --json: %s; supported fields: %s"
                             % (", ".join(unknown), ", ".join(supported)))
        data.setdefault("status", "proposed")
        data.setdefault("supersedes", [])
        if isinstance(data.get("supersedes"), str):
            data["supersedes"] = [x.strip() for x in data["supersedes"].split(",") if x.strip()]
    else:
        need = {"stage": args.stage, "tier": args.tier, "rule_ref": args.rule_ref,
                "change": args.change, "quantified_impact": args.impact,
                "science_changed": args.science_changed, "decided_by": args.decided_by}
        missing = ["--" + k.replace("_", "-") for k, v in need.items() if v is None]
        if missing:
            raise InputError("add needs %s (or --json)" % ", ".join(missing))
        data = dict(need)
        data["quantified_impact"] = args.impact
        data["science_changed"] = parse_bool(args.science_changed)
        data["status"] = args.status or "proposed"
        data["supersedes"] = [x.strip() for x in (args.supersedes or "").split(",") if x.strip()]
        for k in OPTIONAL_FIELDS:
            v = getattr(args, k, None)
            if v is not None:
                data[k] = v
    stage = data.get("stage")
    if not isinstance(stage, str) or not RE_STAGE.match(stage):
        raise InputError("stage must be alphanumeric (e.g. S2)")
    return data


def cmd_add(args):
    register = args.file
    data = build_new_entry(args)
    d = os.path.dirname(os.path.abspath(register))
    if not os.path.isdir(d):
        raise InputError("directory does not exist: %s" % d)
    if read_raw(register)[0] and not os.path.exists(chain_path(register)):
        sys.stderr.write("deviations: chain file %s missing for a non-empty register; refusing\n"
                         % chain_path(register))
        return 1
    lk = lock(register)
    try:
        entries, errs, warns, hashes = load_and_validate(register)
        if errs:
            for e in errs:
                sys.stderr.write("deviations: invalid register: %s\n" % e)
            sys.stderr.write("deviations: refusing to append to a register that does not validate\n")
            return 1
        ts = utc_now()
        if entries and parse_ts(ts) < parse_ts(entries[-1]["ts_utc"]):
            sys.stderr.write("deviations: clock %s is earlier than last entry %s; refusing\n"
                             % (ts, entries[-1]["ts_utc"]))
            return 1
        nums = [int(RE_ID.match(e["id"]).group(2)) for e in entries if e["stage"] == data["stage"]]
        data["id"] = "DR-%s-%04d" % (data["stage"], (max(nums) + 1) if nums else 1)
        data["ts_utc"] = ts
        fe, _ = check_entry_fields(data, "new entry")
        if fe:
            for e in fe:
                sys.stderr.write("deviations: %s\n" % e)
            return 2
        by_id = {e["id"]: e for e in entries}
        re_, rw = check_rules(data, by_id, "new entry %s" % data["id"])
        if data.get("legacy_id") and any(e.get("legacy_id") == data["legacy_id"] for e in entries):
            re_.append("legacy_id %s already used" % data["legacy_id"])
        for w in rw:
            sys.stderr.write("deviations: warning: %s\n" % w)
        if re_:
            for e in re_:
                sys.stderr.write("deviations: rule violation: %s\n" % e)
            return 1
        line = serialize(data)
        prev = hashes[-1] if hashes else GENESIS
        h = next_hash(prev, line)
        with open(register, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        with open(chain_path(register), "a", encoding="utf-8") as fh:
            fh.write("%d %s\n" % (len(hashes) + 1, h))
            fh.flush()
            os.fsync(fh.fileno())
        # read back
        lines, _ = read_raw(register)
        chain = read_chain(register) or []
        if not lines or lines[-1] != line or not chain or chain[-1] != h:
            sys.stderr.write("deviations: READ-BACK MISMATCH after append; inspect %s\n" % register)
            return 1
    finally:
        lk.close()
    sys.stdout.write(data["id"] + "\n")
    sys.stderr.write("deviations: appended %s; chain head %s (%d entries).\n"
                     "deviations: commit and push %s and %s to the git remote now -- the hash chain only\n"
                     "            detects accidental edits/truncation; the remote history is the anchor.\n"
                     % (data["id"], h, len(hashes) + 1, register, chain_path(register)))
    return 0


def cmd_validate(args):
    entries, errs, warns, hashes = load_and_validate(args.file)
    if args.min_entries is not None and len(entries) < args.min_entries:
        errs.append("register has %d entries, fewer than --min-entries %d (truncated?)"
                    % (len(entries), args.min_entries))
    if args.expect_head:
        exp = args.expect_head.strip().lower()
        if len(exp) < 12:
            raise InputError("--expect-head needs at least 12 hex characters")
        # the anchored head must appear somewhere in the chain (later appends are fine)
        if not any(h.startswith(exp) for h in hashes):
            errs.append("anchored chain head %s not found in the recomputed chain: history differs "
                        "from the anchored state (edited, recomputed or truncated)" % exp)
    for w in warns:
        sys.stdout.write("WARN  %s\n" % w)
    for e in errs:
        sys.stdout.write("ERROR %s\n" % e)
    sys.stdout.write("%s: %d entr%s, %d error(s), %d warning(s), chain head %s\n"
                     % ("OK" if not errs else "INVALID", len(entries),
                        "y" if len(entries) == 1 else "ies", len(errs), len(warns),
                        hashes[-1][:16] if hashes else "-"))
    return 1 if errs else 0


def _file_sha(path):
    if not os.path.exists(path):
        return None
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def cmd_effective(args):
    entries, errs, warns, hashes = load_and_validate(args.file)
    eff = effective_status(entries)
    sel = [e for e in entries if args.stage is None or e["stage"] == args.stage]
    out = []
    out.append("# 当前有效偏差视图%s" % (" -- stage %s" % args.stage if args.stage else ""))
    out.append("")
    out.append("- 生成时间：%s" % utc_now())
    out.append("- 登记文件：`%s`  sha256=`%s`" % (args.file, _file_sha(args.file)))
    out.append("- 条目数：%d（本视图 %d）；链头 `%s`" % (len(entries), len(sel), hashes[-1] if hashes else "-"))
    if errs:
        out.append("- **登记文件校验失败（%d 项），本视图不可作为依据**：" % len(errs))
        for e in errs:
            out.append("  - %s" % e)
    out.append("- 说明：原规则以 rule_ref 指向的原文为准；本视图只列仍有效的偏差。")
    out.append("")
    active = [e for e in sel if eff[e["id"]]["status"] == "active"]
    groups = {}
    for e in active:
        groups.setdefault(e["rule_ref"], []).append(e)
    out.append("## 仍有效的偏差（按 rule_ref 分组）")
    out.append("")
    if not active:
        out.append("（无）")
        out.append("")
    replaced_by = {}
    for e in entries:
        if eff[e["id"]]["status"] == "superseded":
            replaced_by.setdefault(eff[e["id"]]["by"], []).append(e["id"])
    for ref in sorted(groups):
        out.append("### %s" % ref)
        out.append("")
        for e in groups[ref]:
            extra = ""
            if replaced_by.get(e["id"]):
                extra = "；取代 %s" % ", ".join(replaced_by[e["id"]])
            out.append("- **%s** [tier %s, %s, decided_by=%s, science_changed=%s] %s"
                       % (e["id"], e["tier"], e["ts_utc"], e["decided_by"],
                          "yes" if e["science_changed"] else "no", e["change"]))
            out.append("  - 影响量化：%s%s" % (e["quantified_impact"], extra))
            opt_bits = []
            for k, label in (("legacy_id", "历史编号"), ("direction", "方向"),
                             ("first_result_seen_at", "首次看到结果"), ("source_ref", "出处")):
                if e.get(k):
                    opt_bits.append("%s：%s" % (label, e[k]))
            if opt_bits:
                out.append("  - " + "；".join(opt_bits))
        out.append("")
    closed = [e for e in sel if eff[e["id"]]["status"] in ("superseded", "rejected")]
    out.append("## 已被取代 / 已拒绝")
    out.append("")
    if not closed:
        out.append("（无）")
    for e in closed:
        st = eff[e["id"]]
        how = "被 %s 取代" % st["by"] if st["status"] == "superseded" else \
            ("被 %s 拒绝" % st["by"] if st["by"] else "登记即为 rejected")
        if st["status"] == "superseded" and not st["by"]:
            how = "登记即为 superseded"
        legacy = "（历史编号 %s）" % e["legacy_id"] if e.get("legacy_id") else ""
        out.append("- %s%s（%s）：%s -- %s" % (e["id"], legacy, e["rule_ref"], e["change"], how))
    out.append("")
    pend = [e for e in sel if eff[e["id"]]["status"] == "proposed"]
    out.append("## 待定（proposed）：%d 条，详见 `deviations.py pending`" % len(pend))
    out.append("")
    text = "\n".join(out)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(text)
    else:
        sys.stdout.write(text)
    return 1 if errs else 0


def cmd_pending(args):
    if args.soft_timeout_h is not None and args.soft_timeout_h <= 0:
        raise InputError("--soft-timeout-h must be > 0")
    entries, errs, warns, hashes = load_and_validate(args.file)
    now = now_ts(args.now)
    eff = effective_status(entries)
    order = {"C": 0, "B": 1, "A": 2}
    pend = [e for e in entries if eff[e["id"]]["status"] == "proposed"
            and (args.stage is None or e["stage"] == args.stage)]
    pend.sort(key=lambda e: (order[e["tier"]], e["ts_utc"]))
    rows = []
    for e in pend:
        row = {"id": e["id"], "tier": e["tier"], "ts_utc": e["ts_utc"], "rule_ref": e["rule_ref"],
               "change": e["change"], "science_changed": e["science_changed"]}
        if e["science_changed"]:
            row["note"] = "科学改动：须用户决定（不适用默认处理）"
        elif e["tier"] == "B":
            if args.soft_timeout_h is None:
                row["remaining_h"] = None
                row["note"] = "未提供 --soft-timeout-h，无法计算默认处理时限"
            else:
                rem = (parse_ts(e["ts_utc"]) + args.soft_timeout_h * 3600.0 - now) / 3600.0
                row["remaining_h"] = round(rem, 2)
                row["note"] = ("距默认处理还剩 %.1f h" % rem) if rem > 0 else \
                    ("已超过时限 %.1f h：可按默认处理（本工具不执行任何处理）" % -rem)
        elif e["tier"] == "C":
            row["note"] = "须用户决定"
        else:
            row["note"] = "A 档：资源/执行类，应先写 DR 后执行"
        rows.append(row)
    if args.json:
        sys.stdout.write(json.dumps({"pending": rows, "register_errors": errs}, ensure_ascii=False, indent=2) + "\n")
    else:
        if errs:
            sys.stdout.write("**登记文件校验失败（%d 项），先运行 validate**\n\n" % len(errs))
        sys.stdout.write("| id | tier | ts_utc | rule_ref | change | 说明 |\n|---|---|---|---|---|---|\n")
        for r in rows:
            sys.stdout.write("| %s | %s | %s | %s | %s | %s |\n" % (
                r["id"], r["tier"], r["ts_utc"], r["rule_ref"],
                r["change"].replace("|", "/"), r["note"]))
        if not rows:
            sys.stdout.write("| （无待定条目） | | | | | |\n")
    return 1 if errs else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Append-only deviation register.")
    sub = ap.add_subparsers(dest="cmd")

    a = sub.add_parser("add", help="append one deviation (id and ts_utc assigned automatically)")
    a.add_argument("--file", required=True)
    a.add_argument("--json", help="entry as JSON (or @file) instead of the options below")
    a.add_argument("--stage")
    a.add_argument("--tier", choices=TIERS)
    a.add_argument("--rule-ref")
    a.add_argument("--change")
    a.add_argument("--impact", help="quantified impact")
    a.add_argument("--science-changed", help="true|false")
    a.add_argument("--decided-by", choices=DECIDERS)
    a.add_argument("--status", choices=STATUSES, help="default proposed")
    a.add_argument("--supersedes", help="comma-separated ids")
    a.add_argument("--direction", help="optional: direction of the effect (free text)")
    a.add_argument("--first-result-seen-at", dest="first_result_seen_at",
                   help="optional: UTC time the first affected result was seen (YYYY-MM-DDTHH:MM:SSZ)")
    a.add_argument("--legacy-id", dest="legacy_id", help="optional: historical number, e.g. DR-S2-01")
    a.add_argument("--source-ref", dest="source_ref", help="optional: where the decision is documented")

    v = sub.add_parser("validate", help="check fields, tier rules, references and the hash chain")
    v.add_argument("--file", required=True)
    v.add_argument("--expect-head", help="chain head recorded externally (e.g. in a git commit message); "
                                        "must still be part of the chain")
    v.add_argument("--min-entries", type=int, help="fail if the register has fewer entries")

    e = sub.add_parser("effective", help="Markdown view of deviations still in force")
    e.add_argument("--file", required=True)
    e.add_argument("--stage")
    e.add_argument("--out")

    p = sub.add_parser("pending", help="list proposed deviations, tier C first")
    p.add_argument("--file", required=True)
    p.add_argument("--stage")
    p.add_argument("--soft-timeout-h", type=float, help="tier-B default-handling window in hours (no built-in default)")
    p.add_argument("--json", action="store_true")
    p.add_argument("--now", help=argparse.SUPPRESS)

    try:
        args = ap.parse_args(argv)
    except SystemExit as exc:
        return 2 if exc.code else 0
    if not args.cmd:
        ap.print_help(sys.stderr)
        return 2
    try:
        if args.cmd != "add" and not os.path.exists(args.file):
            raise InputError("register not found: %s" % args.file)
        return {"add": cmd_add, "validate": cmd_validate, "effective": cmd_effective,
                "pending": cmd_pending}[args.cmd](args)
    except (InputError, OSError, UnicodeDecodeError) as exc:
        sys.stderr.write("deviations: error: %s\n" % exc)
        return 2


if __name__ == "__main__":
    sys.exit(main())
