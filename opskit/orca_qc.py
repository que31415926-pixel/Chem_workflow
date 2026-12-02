#!/usr/bin/env python3
"""orca_qc.py -- read-only, per-job QC of an ORCA 6.x output file.

Lessons addressed (MASTER_lessons): A-06 (thermochemistry T/P never checked),
A-07 (every checker had its own imaginary-frequency threshold), A-08
(convergence decided line by line, case-sensitively), A-10 (DLPNO components
and T1 not parsed), K-01 (thresholds must come from a frozen spec; missing ->
error / indeterminate, never a built-in default).

Design rules
  * Read only. The job directory and the log are never written; --out inside
    the job directory is refused.
  * No scientific threshold or scientific handling rule has a default. Every
    threshold and the soft-negative policy come from the spec file (--spec);
    a missing required field is exit code 2.
  * Multi-job outputs ($new_job, appended re-runs) are split into segments;
    by default only the last segment is evaluated and every value comes from
    that one segment.
  * The verdict is a report. It does not advance or block any pipeline.
  * Python 3.9+ standard library only.

Exit codes: 0 pass, 1 fail, 2 input/spec error, 3 indeterminate.
"""

import argparse
import datetime
import glob
import hashlib
import json
import os
import re
import sys

TOOL_NAME = "opskit/orca_qc.py"
SCHEMA = "orca-qc/2"

POLICIES = ("warn", "indeterminate", "fail")
REQUIRED_SPEC_FIELDS = {
    "spec_id": str,
    "source_ref": str,
    "imag_threshold_cm1": (int, float),
    "temperature_tol_K": (int, float),
    "soft_negative_policy": str,
}
OPTIONAL_SPEC_FIELDS = {
    "t1_max": (int, float),
    "expected_engine_version": str,
    "temperature_K": (int, float),
    "pressure_atm": (int, float),
    "expected_imag_count": int,
    "unstable_wavefunction_policy": str,
    "s2_max_deviation": (int, float),
    "multiplicity": int,
}
# Not a scientific threshold: the conservative reading of an unstable /
# unrecognised stability result when the spec does not say otherwise.
DEFAULT_UNSTABLE_POLICY = "indeterminate"


class InputError(Exception):
    """Bad command line, missing file or invalid spec (exit code 2)."""


# --------------------------------------------------------------------------
# helpers

def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def utc_now_iso():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def is_within(path, directory):
    path = os.path.realpath(path)
    directory = os.path.realpath(directory)
    return path == directory or path.startswith(directory.rstrip(os.sep) + os.sep)


def decimals_of(token):
    """Number of decimals printed in a numeric token ("1.00" -> 2)."""
    m = re.match(r"[-+]?\d*\.(\d*)", token)
    return len(m.group(1)) if m else 0


# --------------------------------------------------------------------------
# spec

def load_spec(path):
    if not os.path.isfile(path):
        raise InputError("spec file not found: %s" % path)
    try:
        with open(path, "r", encoding="utf-8") as fh:
            spec = json.load(fh)
    except ValueError as exc:
        raise InputError("spec is not valid JSON: %s (%s)" % (path, exc))
    if not isinstance(spec, dict):
        raise InputError("spec must be a JSON object")
    missing = [k for k in REQUIRED_SPEC_FIELDS if k not in spec or spec[k] is None]
    if missing:
        raise InputError("spec %s is missing required field(s): %s" % (path, ", ".join(missing)))
    for fields in (REQUIRED_SPEC_FIELDS, OPTIONAL_SPEC_FIELDS):
        for key, typ in fields.items():
            if key in spec and spec[key] is not None:
                val = spec[key]
                if isinstance(val, bool) or not isinstance(val, typ):
                    raise InputError("spec field %s has wrong type: %r" % (key, val))
    for key in ("spec_id", "source_ref"):
        if not spec[key].strip():
            raise InputError("spec field %s must not be empty" % key)
    if spec["imag_threshold_cm1"] <= 0:
        raise InputError("spec imag_threshold_cm1 must be > 0 (magnitude in cm-1)")
    if spec["temperature_tol_K"] < 0:
        raise InputError("spec temperature_tol_K must be >= 0")
    for key in ("soft_negative_policy", "unstable_wavefunction_policy"):
        if spec.get(key) is not None and spec[key] not in POLICIES:
            raise InputError("spec %s must be one of %s, got %r" % (key, "|".join(POLICIES), spec[key]))
    if spec.get("t1_max") is not None and spec["t1_max"] <= 0:
        raise InputError("spec t1_max must be > 0")
    if spec.get("s2_max_deviation") is not None and spec["s2_max_deviation"] < 0:
        raise InputError("spec s2_max_deviation must be >= 0")
    if spec.get("expected_imag_count") is not None and spec["expected_imag_count"] < 0:
        raise InputError("spec expected_imag_count must be >= 0")
    if spec.get("multiplicity") is not None and spec["multiplicity"] < 1:
        raise InputError("spec multiplicity must be >= 1")
    return spec


# --------------------------------------------------------------------------
# log discovery

ORCA_BANNER = re.compile(r"\*\s*O\s+R\s+C\s+A\s*\*")


def looks_like_orca(path):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            head = fh.read(20000)
    except OSError:
        return False
    return bool(ORCA_BANNER.search(head)) or "Program Version" in head


def find_log(jobdir):
    if not os.path.isdir(jobdir):
        raise InputError("job directory not found: %s" % jobdir)
    cands = sorted(set(glob.glob(os.path.join(jobdir, "*.out")) + glob.glob(os.path.join(jobdir, "*.log"))))
    cands = [c for c in cands if os.path.isfile(c)]
    if not cands:
        raise InputError("no *.out / *.log file in %s; use --log" % jobdir)
    orca = [c for c in cands if looks_like_orca(c)]
    if len(orca) == 1:
        return orca[0]
    if not orca:
        raise InputError("no ORCA output (no ORCA banner) among %s in %s; use --log"
                         % (", ".join(os.path.basename(c) for c in cands), jobdir))
    raise InputError("ambiguous: %d candidate ORCA logs in %s (%s); choose one with --log"
                     % (len(orca), jobdir, ", ".join(os.path.basename(c) for c in orca)))


# --------------------------------------------------------------------------
# parser

FLOAT = r"[-+]?\d+(?:\.\d*)?(?:[eE][-+]?\d+)?"

# first line of the repository's synthetic test fixtures; never part of real output
SYNTHETIC_MARKER = "# SYNTHETIC-ORCA-FIXTURE"
RE_ECHO = re.compile(r"^\s*\|\s*\d+>")                 # input echo "|  12> ..."
RE_NEWJOB = re.compile(r"\$new_job\b", re.I)
RE_JOBNUM = re.compile(r"\${3,}\s*JOB\s+NUMBER\s+(\d+)", re.I)
RE_VERSION = re.compile(r"Program Version\s+(\d+(?:\.\d+)*)")
RE_NORMAL = re.compile(r"ORCA TERMINATED NORMALLY")
RE_ERROR = re.compile(r"error termination|\baborting\b", re.I)
RE_OPT_CYCLE = re.compile(r"GEOMETRY OPTIMIZATION CYCLE\s+(\d+)(?!\d)", re.I)
RE_OPT_CONV = re.compile(r"THE OPTIMIZATION HAS CONVERGED", re.I)
RE_OPT_NOTCONV = re.compile(r"optimization\s+(?:did\s+not\s+converge|has\s+not\s+converged)", re.I)
RE_IRC_WORD = re.compile(r"\bIRC\b")
RE_IRC_NOTCONV = re.compile(r"\bIRC\b.*(?:did\s+not\s+converge|not\s+converged)", re.I)
RE_FSPE = re.compile(r"FINAL SINGLE POINT ENERGY\s+(" + FLOAT + ")")
RE_VIB_HDR = re.compile(r"^\s*VIBRATIONAL FREQUENCIES\s*$")
RE_VIB_LINE = re.compile(r"^\s*(\d+):\s+(" + FLOAT + r")\s+cm\*\*-1(.*)$")
RE_SCALE = re.compile(r"Scaling factor for frequencies\s*=\s*(" + FLOAT + ")")
RE_THERMO_HDR = re.compile(r"THERMOCHEMISTRY AT\s+(" + FLOAT + r")\s*K", re.I)
RE_TEMP = re.compile(r"^\s*Temperature\s+\.\.\.\s+(" + FLOAT + r")\s*K")
RE_PRES = re.compile(r"^\s*Pressure\s+\.\.\.\s+(" + FLOAT + r")\s*atm")
RE_GMINUSE = re.compile(r"^\s*G-E\(el\)\s+\.\.\.\s+(" + FLOAT + r")\s*Eh")
RE_FINAL_G = re.compile(r"^\s*Final Gibbs free energy\s+\.\.\.\s+(" + FLOAT + r")\s*Eh")
RE_T1 = re.compile(r"T1 diagnostic\s+\.\.\.\s+(" + FLOAT + ")", re.I)
RE_S2 = re.compile(r"Expectation value of <S\*\*2>\s*:\s*(" + FLOAT + ")")
RE_MULT = re.compile(r"^\s*Multiplicity\s+Mult\s+\.+\s+(\d+)")
RE_STAB = re.compile(r"stability analysis", re.I)
RE_STAB_EXACT = re.compile(r"Stability Analysis indicates an?\s+(UNSTABLE|STABLE)\b", re.I)
RE_IRC = re.compile(r"IRC PATH SUMMARY")
DLPNO_KEYS = [
    ("E0", re.compile(r"^\s*E\(0\)\s+\.\.\.\s+(" + FLOAT + ")")),
    ("E_corr_corrected", re.compile(r"^\s*E\(CORR\)\(corrected\)\s+\.\.\.\s+(" + FLOAT + ")")),
    ("triples_correction", re.compile(r"^\s*Triples Correction \(T\)\s+\.\.\.\s+(" + FLOAT + ")")),
    ("E_CCSD_T", re.compile(r"^\s*E\(CCSD\(T\)\)\s+\.\.\.\s+(" + FLOAT + ")")),
]


def new_segment(index, start_line, boundary):
    return {
        "index": index, "start_line": start_line, "boundary": boundary, "has_content": False,
        "normal_termination": False, "normal_line": None, "error_lines": [],
        "optimization": {"n_blocks": 0, "last_block_cycles": None, "converged": None,
                         "n_converged_events": 0, "n_not_converged_events": 0,
                         "last_event_line": None, "_seen_cycle": False},
        "irc_not_converged_lines": [],
        "final_single_point_energy_Eh": None, "n_final_single_point_energies": 0,
        "vib_blocks": [], "freq_scaling_factor": None,
        "thermochemistry": None, "t1_diagnostic": None, "s2": None, "multiplicity": None,
        "stab_lines": [], "irc_path_summary": False, "dlpno": None,
    }


def parse_segments(path):
    """Split the output into job segments and parse each one."""
    segs = [new_segment(1, 1, "start")]
    meta = {"engine_version": None, "n_lines": 0, "input_new_job_echo_count": 0,
            "n_banners": 0, "multiplicity_last_seen": None, "synthetic_fixture": False}
    in_vib = False
    vib_cur = None

    def boundary(lineno, kind):
        cur = segs[-1]
        if not cur["has_content"]:
            cur["boundary"] = cur["boundary"] + "+" + kind if cur["boundary"] != "start" else kind
            return cur
        seg = new_segment(len(segs) + 1, lineno, kind)
        segs.append(seg)
        return seg

    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        for lineno, line in enumerate(fh, 1):
            meta["n_lines"] = lineno
            if line.startswith(SYNTHETIC_MARKER):
                meta["synthetic_fixture"] = True
                continue
            if RE_ECHO.match(line):
                # count $new_job only in the first segment's echo, in case the
                # input is echoed again at the start of later jobs
                if RE_NEWJOB.search(line) and len(segs) == 1:
                    meta["input_new_job_echo_count"] += 1
                continue
            # ---- segment boundaries
            if ORCA_BANNER.search(line):
                meta["n_banners"] += 1
                if meta["n_banners"] > 1:
                    boundary(lineno, "orca_banner")
                    in_vib = False
                continue
            if RE_JOBNUM.search(line):
                boundary(lineno, "job_number")
                in_vib = False
                continue
            if re.match(r"^\s*\$new_job\b", line, re.I):
                boundary(lineno, "new_job")
                in_vib = False
                continue
            seg = segs[-1]
            opt = seg["optimization"]

            if meta["engine_version"] is None:
                m = RE_VERSION.search(line)
                if m:
                    meta["engine_version"] = m.group(1)
            if RE_NORMAL.search(line):
                seg["normal_termination"] = True
                seg["normal_line"] = lineno
                seg["has_content"] = True
            elif RE_ERROR.search(line):
                seg["error_lines"].append(lineno)
                seg["has_content"] = True

            m = RE_MULT.match(line)
            if m:
                seg["multiplicity"] = int(m.group(1))
                meta["multiplicity_last_seen"] = seg["multiplicity"]

            # --- optimization blocks: reset at cycle 1, last event wins
            m = RE_OPT_CYCLE.search(line)
            if m:
                n = int(m.group(1))
                if n == 1 or not opt["_seen_cycle"]:
                    opt["n_blocks"] += 1
                    opt["converged"] = None  # new block: state reset
                opt["_seen_cycle"] = True
                opt["last_block_cycles"] = n
                seg["has_content"] = True
            if RE_OPT_CONV.search(line):
                opt["converged"] = True
                opt["n_converged_events"] += 1
                opt["last_event_line"] = lineno
                seg["has_content"] = True
            elif RE_IRC_NOTCONV.search(line):   # IRC non-convergence is not an optimization event
                seg["irc_not_converged_lines"].append(lineno)
                seg["has_content"] = True
            elif RE_OPT_NOTCONV.search(line):
                if RE_IRC_WORD.search(line):
                    seg["irc_not_converged_lines"].append(lineno)
                else:
                    opt["converged"] = False
                    opt["n_not_converged_events"] += 1
                    opt["last_event_line"] = lineno
                seg["has_content"] = True

            m = RE_FSPE.search(line)
            if m:
                seg["final_single_point_energy_Eh"] = float(m.group(1))
                seg["n_final_single_point_energies"] += 1
                seg["has_content"] = True

            # --- vibrational frequencies (keep every block, use the last)
            if RE_VIB_HDR.match(line):
                in_vib = True
                vib_cur = []
                seg["vib_blocks"].append(vib_cur)
                seg["has_content"] = True
                continue
            if in_vib:
                m = RE_VIB_LINE.match(line)
                if m:
                    vib_cur.append(float(m.group(2)))
                    continue
                m = RE_SCALE.search(line)
                if m:
                    seg["freq_scaling_factor"] = float(m.group(1))
                    continue
                stripped = line.strip()
                if vib_cur and stripped and not stripped.startswith("-"):
                    in_vib = False

            # --- thermochemistry (last block of the segment wins)
            m = RE_THERMO_HDR.search(line)
            if m:
                seg["thermochemistry"] = {
                    "header_T_K": float(m.group(1)), "temperature_K": None,
                    "temperature_decimals": None, "pressure_atm": None,
                    "pressure_decimals": None, "G_minus_Eel_Eh": None,
                    "final_gibbs_Eh": None, "start_line": lineno}
                seg["has_content"] = True
                continue
            th = seg["thermochemistry"]
            if th is not None:
                m = RE_TEMP.match(line)
                if m:
                    th["temperature_K"] = float(m.group(1))
                    th["temperature_decimals"] = decimals_of(m.group(1))
                m = RE_PRES.match(line)
                if m:
                    th["pressure_atm"] = float(m.group(1))
                    th["pressure_decimals"] = decimals_of(m.group(1))
                m = RE_GMINUSE.match(line)
                if m:
                    th["G_minus_Eel_Eh"] = float(m.group(1))
                m = RE_FINAL_G.match(line)
                if m:
                    th["final_gibbs_Eh"] = float(m.group(1))

            m = RE_T1.search(line)
            if m:
                seg["t1_diagnostic"] = float(m.group(1))
                seg["has_content"] = True
            m = RE_S2.search(line)
            if m:
                seg["s2"] = float(m.group(1))
                seg["has_content"] = True
            if RE_STAB.search(line):
                seg["stab_lines"].append((lineno, line.strip()))
                seg["has_content"] = True
            if RE_IRC.search(line):
                seg["irc_path_summary"] = True
                seg["has_content"] = True
            for key, rx in DLPNO_KEYS:
                m = rx.match(line)
                if m:
                    if key == "E0":          # a new coupled-cluster block: drop old components
                        seg["dlpno"] = {}
                        seg["t1_diagnostic"] = None
                    if seg["dlpno"] is None:
                        seg["dlpno"] = {}
                    seg["dlpno"][key] = float(m.group(1))
                    seg["has_content"] = True
    return segs, meta


def finish_segment(seg, meta):
    """Turn one raw segment into the observation dict used by the checks."""
    opt = dict(seg["optimization"])
    opt.pop("_seen_cycle", None)
    obs = {
        "normal_termination": seg["normal_termination"],
        "error_termination_lines": list(seg["error_lines"]),
        "optimization": opt,
        "irc_not_converged_lines": seg["irc_not_converged_lines"],
        "final_single_point_energy_Eh": seg["final_single_point_energy_Eh"],
        "n_final_single_point_energies": seg["n_final_single_point_energies"],
        "frequencies": None,
        "thermochemistry": seg["thermochemistry"],
        "t1_diagnostic": seg["t1_diagnostic"],
        "s2": seg["s2"],
        "multiplicity": seg["multiplicity"],
        "multiplicity_source": "segment" if seg["multiplicity"] is not None else None,
        "stability": classify_stability(seg["stab_lines"]),
        "stability_any_unstable": None,
        "stability_events": [],
        "irc_path_summary": seg["irc_path_summary"],
        "dlpno": None,
    }
    if obs["stability"] is not None:
        obs["stability_any_unstable"] = obs["stability"]["any_unstable"]
        obs["stability_events"] = obs["stability"]["events"]
    if obs["multiplicity"] is None and meta["multiplicity_last_seen"] is not None:
        obs["multiplicity"] = meta["multiplicity_last_seen"]
        obs["multiplicity_source"] = "earlier segment"
    if seg["vib_blocks"] and seg["vib_blocks"][-1]:
        obs["frequencies"] = {"n_blocks": len(seg["vib_blocks"]),
                              "scaling_factor": seg["freq_scaling_factor"],
                              "values_cm1": seg["vib_blocks"][-1]}
    if seg["dlpno"]:
        d = dict(seg["dlpno"])
        for key, _ in DLPNO_KEYS:
            d.setdefault(key, None)
        obs["dlpno"] = d
    return obs


def parse_log(path, segment=None):
    segs, meta = parse_segments(path)
    n = len(segs)
    if segment is None or segment == -1:
        idx = n
    else:
        if segment < 1 or segment > n:
            raise InputError("--segment %d out of range (log has %d segment(s))" % (segment, n))
        idx = segment
    obs = finish_segment(segs[idx - 1], meta)
    obs["engine_version"] = meta["engine_version"]
    obs["n_lines"] = meta["n_lines"]
    obs["n_segments"] = n
    obs["evaluated_segment"] = idx
    obs["input_new_job_echo_count"] = meta["input_new_job_echo_count"]
    obs["segments"] = [{
        "index": s["index"], "start_line": s["start_line"], "boundary": s["boundary"],
        "normal_termination": s["normal_termination"], "error_termination_lines": s["error_lines"],
        "n_opt_blocks": s["optimization"]["n_blocks"], "opt_converged": s["optimization"]["converged"],
        "has_frequencies": bool(s["vib_blocks"]), "has_thermochemistry": s["thermochemistry"] is not None,
        "has_dlpno": bool(s["dlpno"]), "final_single_point_energy_Eh": s["final_single_point_energy_Eh"],
        "negative_freqs_cm1": [v for v in s["vib_blocks"][-1] if v < 0] if s["vib_blocks"] else [],
    } for s in segs]
    obs["segment_explicit"] = not (segment is None or segment == -1)
    obs["synthetic_fixture"] = meta["synthetic_fixture"]
    last = segs[-1]
    obs["file_termination"] = {
        "last_segment_normal": last["normal_termination"],
        "error_after_normal_in_last_segment": bool(
            last["normal_line"] and any(l > last["normal_line"] for l in last["error_lines"])),
        "segments_with_errors": [s["index"] for s in segs if s["error_lines"]],
    }
    if obs["s2"] is not None and obs["multiplicity"] is not None:
        s = (obs["multiplicity"] - 1) / 2.0
        obs["s2_ideal_from_log_multiplicity"] = s * (s + 1)
    return obs


def classify_stability(lines):
    """All stability-analysis conclusions of a segment.

    `lines` is a list of (lineno, text). Returns None when no stability
    analysis was printed. Otherwise: events (every recognised conclusion, in
    order), first/last conclusion, any_unstable, and `conclusion`, which is
    "unstable" if ANY event was unstable (with StabRestartUHFifUnstable a
    later "stable" follows the restart and must not hide it), else "stable",
    else "unrecognized".
    """
    if not lines:
        return None
    events = []
    for lineno, line in lines:
        verdict = None
        m = RE_STAB_EXACT.search(line)
        if m:
            verdict = m.group(1).lower()
        else:
            low = line.lower()
            if re.search(r"\bnot\s+stable\b|\bunstable\b|instabilit", low):
                verdict = "unstable"
            elif re.search(r"\bstable\b", low):
                verdict = "stable"
        if verdict:
            events.append({"line": lineno, "conclusion": verdict, "text": line[:200]})
    any_unstable = any(e["conclusion"] == "unstable" for e in events)
    if any_unstable:
        concl = "unstable"
    elif events:
        concl = "stable"
    else:
        concl = "unrecognized"
    return {"conclusion": concl, "any_unstable": any_unstable, "events": events,
            "first_conclusion": events[0]["conclusion"] if events else None,
            "last_conclusion": events[-1]["conclusion"] if events else None,
            "last_line": lines[-1][1][:200]}


def classify_frequencies(values, threshold):
    hard, soft, zero, normal = [], [], [], []
    for v in values:
        if v <= -threshold:
            hard.append(v)
        elif v < 0:
            soft.append(v)
        elif v == 0:
            zero.append(v)
        else:
            normal.append(v)
    return {"n_total": len(values), "hard_imaginary": hard, "soft_negative": soft,
            "n_hard_imaginary": len(hard), "n_soft_negative": len(soft),
            "n_zero": len(zero), "n_positive": len(normal),
            "lowest_cm1": min(values) if values else None}


def version_matches(observed, expected):
    if observed is None:
        return None
    return observed == expected or observed.startswith(expected + ".")


# --------------------------------------------------------------------------
# checks

STATUSES = ("pass", "fail", "warn", "indeterminate", "n/a")
POLICY_STATUS = {"warn": "warn", "indeterminate": "indeterminate", "fail": "fail"}


def check(name, status, detail, required=False):
    assert status in STATUSES
    return {"name": name, "status": status, "detail": detail, "required": required}


def run_checks(obs, spec, expect_imag, expect_imag_from_cli, expect_T, expect_T_from_cli=False):
    checks = []
    thr = spec["imag_threshold_cm1"]
    has_freq_or_thermo = bool(obs["frequencies"]) or obs["thermochemistry"] is not None

    # ---- termination (file level: any segment's error, or last segment not normal -> fail)
    ft = obs["file_termination"]
    problems = []
    if not ft["last_segment_normal"]:
        problems.append("last segment has no ORCA TERMINATED NORMALLY")
    if ft["segments_with_errors"]:
        problems.append("error termination / aborting in segment(s) %s" % ft["segments_with_errors"])
    checks.append(check("normal_termination", "fail" if problems else "pass",
                        "; ".join(problems) if problems else
                        "ORCA TERMINATED NORMALLY in last segment, no error termination", required=True))

    if obs["n_segments"] > 1:
        checks.append(check("multi_segment", "warn",
                            "%d job segments detected (boundaries: %s); evaluated segment %d only"
                            % (obs["n_segments"], ", ".join(s["boundary"] for s in obs["segments"]),
                               obs["evaluated_segment"])))
    # ---- other segments: problems there must not disappear behind the evaluated one
    others = [sg for sg in obs["segments"] if sg["index"] != obs["evaluated_segment"]]
    unconv = [sg["index"] for sg in others
              if sg["opt_converged"] is False or (sg["n_opt_blocks"] and sg["opt_converged"] is None)]
    hard = [(sg["index"], sg["n_hard_imaginary"]) for sg in others if sg.get("n_hard_imaginary")]
    if obs["segment_explicit"]:
        bits = []
        if unconv:
            bits.append("optimization not converged in segment(s) %s" % unconv)
        if hard:
            bits.append("hard imaginary mode(s) in segment(s) %s" % [i for i, _ in hard])
        if bits:
            checks.append(check("other_segments", "warn",
                                "--segment %d evaluated only; other segments: %s"
                                % (obs["evaluated_segment"], "; ".join(bits))))
    else:
        if unconv:
            checks.append(check("other_segments_optimization", "fail",
                                "optimization not converged in earlier segment(s) %s" % unconv, True))
        if hard:
            desc = ", ".join("segment %d: %d" % h for h in hard)
            checks.append(check("other_segments_imaginary", "warn",
                                "hard imaginary mode(s) in earlier segment(s): %s" % desc))
            checks.append(check("other_segments_imaginary_verdict", "indeterminate",
                                "earlier segment(s) %s have hard imaginary modes and no expectation applies "
                                "to them; evaluate them with --segment N --expect-imag K"
                                % [i for i, _ in hard], True))

    if obs.get("synthetic_fixture"):
        checks.append(check("synthetic_fixture", "warn",
                            "log starts with the SYNTHETIC-ORCA-FIXTURE marker: test data, not real output"))

    declared = obs["input_new_job_echo_count"] + 1 if obs["input_new_job_echo_count"] else None
    if declared and obs["n_segments"] < declared:
        checks.append(check("segmentation", "indeterminate",
                            "input echo declares %d jobs ($new_job) but only %d segment(s) were "
                            "recognised; cannot tell which values belong to the last job"
                            % (declared, obs["n_segments"]), required=True))

    exp_ver = spec.get("expected_engine_version")
    if exp_ver:
        ok = version_matches(obs["engine_version"], exp_ver)
        if ok is None:
            checks.append(check("engine_version", "n/a", "version line not found; expected %s" % exp_ver, True))
        else:
            checks.append(check("engine_version", "pass" if ok else "fail",
                                "observed %s, expected %s" % (obs["engine_version"], exp_ver), True))
    else:
        checks.append(check("engine_version", "n/a",
                            "no expected_engine_version in spec; observed %s" % obs["engine_version"]))

    opt = obs["optimization"]
    if opt["n_blocks"] == 0:
        if opt["converged"] is False:
            checks.append(check("optimization_converged", "warn",
                                "no optimization block, but non-convergence text at line %s"
                                % opt["last_event_line"]))
        else:
            checks.append(check("optimization_converged", "n/a", "no geometry optimization in segment"))
    elif opt["converged"] is None:
        checks.append(check("optimization_converged", "fail",
                            "last optimization block (%d cycles) has no convergence statement"
                            % (opt["last_block_cycles"] or 0), True))
    else:
        checks.append(check("optimization_converged", "pass" if opt["converged"] else "fail",
                            "last event (line %s) %s; %d block(s), last block %s cycle(s)"
                            % (opt["last_event_line"], "converged" if opt["converged"] else "NOT converged",
                               opt["n_blocks"], opt["last_block_cycles"]), True))
        if opt["converged"] and opt["n_not_converged_events"]:
            checks.append(check("earlier_non_convergence", "warn",
                                "%d earlier optimization block(s) did not converge (e.g. scan steps)"
                                % opt["n_not_converged_events"]))
    if obs["irc_not_converged_lines"]:
        checks.append(check("irc_converged", "warn", "IRC non-convergence text at line(s) %s"
                            % obs["irc_not_converged_lines"][:5]))

    checks.append(check("final_single_point_energy",
                        "pass" if obs["final_single_point_energy_Eh"] is not None else "warn",
                        "last FINAL SINGLE POINT ENERGY in segment = %s" % obs["final_single_point_energy_Eh"]))

    # ---- imaginary modes
    freq = obs.get("frequency_classes")
    src = "--expect-imag" if expect_imag_from_cli else "spec expected_imag_count"
    if freq is None:
        if expect_imag is not None:
            checks.append(check("imaginary_modes", "n/a",
                                "no VIBRATIONAL FREQUENCIES block; %s = %d" % (src, expect_imag),
                                required=expect_imag_from_cli))
    else:
        detail = "hard=%d (nu <= -%g), soft_negative=%d %s; threshold from spec %s" % (
            freq["n_hard_imaginary"], thr, freq["n_soft_negative"], freq["soft_negative"],
            spec["spec_id"])
        if expect_imag is not None:
            ok = freq["n_hard_imaginary"] == expect_imag
            checks.append(check("imaginary_modes", "pass" if ok else "fail",
                                detail + "; expected hard=%d (%s)" % (expect_imag, src), True))
        elif freq["n_hard_imaginary"]:
            checks.append(check("imaginary_modes", "indeterminate",
                                detail + "; hard imaginary mode(s) present but no expected count "
                                "declared (--expect-imag / spec expected_imag_count)", True))
        else:
            checks.append(check("imaginary_modes", "n/a",
                                detail + "; no expected count declared (--expect-imag / spec "
                                "expected_imag_count); no hard imaginary mode"))
        pol = spec["soft_negative_policy"]
        if freq["n_soft_negative"]:
            checks.append(check("soft_negative", POLICY_STATUS[pol],
                                "%d soft negative mode(s) %s (-%g < nu < 0), listed separately; "
                                "soft_negative_policy=%s" % (freq["n_soft_negative"], freq["soft_negative"],
                                                             thr, pol), required=pol != "warn"))
        else:
            checks.append(check("soft_negative", "pass", "none (soft_negative_policy=%s)" % pol))

    # ---- thermochemistry
    th = obs["thermochemistry"]
    if expect_T is not None:
        tol = spec["temperature_tol_K"]
        if th is None or th.get("temperature_K") is None:
            # required when the caller asked explicitly, or when a frequency /
            # thermochemistry block exists (a pure single point has no T)
            checks.append(check("temperature", "n/a",
                                "expected %g K but no thermochemistry Temperature line" % expect_T,
                                required=expect_T_from_cli or has_freq_or_thermo))
        else:
            diff = abs(th["temperature_K"] - expect_T)
            checks.append(check("temperature", "pass" if diff <= tol else "fail",
                                "observed %g K, expected %g K, tol %g K" % (th["temperature_K"], expect_T, tol),
                                True))
    else:
        checks.append(check("temperature", "n/a", "no expected temperature (spec temperature_K / --expect-T)"))

    exp_p = spec.get("pressure_atm")
    if exp_p is not None:
        if th is None or th.get("pressure_atm") is None:
            checks.append(check("pressure", "n/a", "expected %g atm but no Pressure line" % exp_p,
                                required=has_freq_or_thermo))
        else:
            # tolerance = half a unit of the last printed digit (format, not science)
            half_ulp = 0.5 * 10 ** (-(th.get("pressure_decimals") or 0))
            ok = abs(th["pressure_atm"] - exp_p) <= half_ulp + 1e-12
            checks.append(check("pressure", "pass" if ok else "fail",
                                "observed %g atm, expected %g atm (print resolution +/- %g)"
                                % (th["pressure_atm"], exp_p, half_ulp), True))

    # ---- correlated wavefunction diagnostics
    t1max = spec.get("t1_max")
    if t1max is not None:
        if obs["t1_diagnostic"] is None:
            checks.append(check("t1_diagnostic", "n/a", "t1_max %g in spec but no T1 in segment" % t1max,
                                required=obs["dlpno"] is not None))
        else:
            checks.append(check("t1_diagnostic", "pass" if obs["t1_diagnostic"] <= t1max else "fail",
                                "T1 %g, max %g" % (obs["t1_diagnostic"], t1max), True))
    elif obs["t1_diagnostic"] is not None:
        checks.append(check("t1_diagnostic", "n/a", "T1 %g reported; no t1_max in spec" % obs["t1_diagnostic"]))

    # ---- SCF stability
    st = obs["stability"]
    if st is not None:
        concl = st["conclusion"]
        if concl == "stable":
            checks.append(check("stability", "pass", "%d stability conclusion(s), all stable" % len(st["events"])))
        else:
            pol = spec.get("unstable_wavefunction_policy") or DEFAULT_UNSTABLE_POLICY
            if st["any_unstable"]:
                where = ", ".join("line %d" % e["line"] for e in st["events"] if e["conclusion"] == "unstable")
                desc = "UNSTABLE at %s; last conclusion %s" % (where, st["last_conclusion"])
                if st["last_conclusion"] == "stable":
                    desc += " (a later 'stable', e.g. after StabRestartUHFifUnstable, does not hide it)"
            else:
                desc = "stability analysis printed but no conclusion recognised (%s)" % st["last_line"]
            checks.append(check("stability", POLICY_STATUS[pol],
                                "%s; unstable_wavefunction_policy=%s%s"
                                % (desc, pol,
                                   "" if spec.get("unstable_wavefunction_policy") else " (conservative default)"),
                                required=pol != "warn"))

    # ---- multiplicity and <S**2>
    spec_mult = spec.get("multiplicity")
    if spec_mult is not None:
        if obs["multiplicity"] is None:
            checks.append(check("multiplicity", "n/a", "spec multiplicity %d but none in log" % spec_mult, True))
        else:
            checks.append(check("multiplicity", "pass" if obs["multiplicity"] == spec_mult else "fail",
                                "observed %d (%s), spec %d" % (obs["multiplicity"], obs["multiplicity_source"],
                                                              spec_mult), True))
    s2max = spec.get("s2_max_deviation")
    mult = spec_mult if spec_mult is not None else obs["multiplicity"]
    if s2max is not None:
        if obs["s2"] is None:
            checks.append(check("s2", "n/a", "s2_max_deviation %g in spec but no <S**2> in segment" % s2max,
                                required=bool(mult and mult > 1)))
        elif mult is None:
            checks.append(check("s2", "n/a", "<S**2> = %g but multiplicity unknown" % obs["s2"], True))
        else:
            s = (mult - 1) / 2.0
            ideal = s * (s + 1)
            dev = obs["s2"] - ideal
            obs["s2_deviation"] = round(dev, 6)
            checks.append(check("s2", "pass" if abs(dev) <= s2max else "fail",
                                "<S**2> = %g, ideal %g (mult %d), |dev| %.6f, max %g"
                                % (obs["s2"], ideal, mult, abs(dev), s2max), True))
    elif obs["s2"] is not None:
        checks.append(check("s2", "n/a", "<S**2> = %g; reported only, no s2_max_deviation in spec" % obs["s2"]))
    return checks


def verdict_of(checks):
    if any(c["status"] == "fail" for c in checks):
        return "fail"
    if any(c["status"] == "indeterminate" for c in checks):
        return "indeterminate"
    if any(c["status"] == "n/a" and c["required"] for c in checks):
        return "indeterminate"
    return "pass"


EXIT_FOR = {"pass": 0, "fail": 1, "indeterminate": 3}


# --------------------------------------------------------------------------
# main

def build_report(log_path, spec_path, expect_imag_cli, expect_T_cli, segment=None):
    spec = load_spec(spec_path)
    spec_T = spec.get("temperature_K")
    expect_T = expect_T_cli if expect_T_cli is not None else spec_T
    if expect_T_cli is not None and spec_T is not None and \
            abs(expect_T_cli - spec_T) > spec["temperature_tol_K"]:
        raise InputError("--expect-T %g conflicts with spec temperature_K %g" % (expect_T_cli, spec_T))
    spec_imag = spec.get("expected_imag_count")
    if expect_imag_cli is not None and spec_imag is not None and expect_imag_cli != spec_imag:
        raise InputError("--expect-imag %d conflicts with spec expected_imag_count %d"
                         % (expect_imag_cli, spec_imag))
    expect_imag = expect_imag_cli if expect_imag_cli is not None else spec_imag
    if not os.path.isfile(log_path):
        raise InputError("log not found: %s" % log_path)

    st0 = os.stat(log_path)
    log_sha = sha256_file(log_path)
    obs = parse_log(log_path, segment)
    st1 = os.stat(log_path)
    for sg in obs["segments"]:
        sg["n_hard_imaginary"] = sum(1 for v in sg["negative_freqs_cm1"] if v <= -spec["imag_threshold_cm1"])
    if obs["frequencies"]:
        obs["frequency_classes"] = classify_frequencies(obs["frequencies"]["values_cm1"],
                                                        spec["imag_threshold_cm1"])
    else:
        obs["frequency_classes"] = None
    checks = run_checks(obs, spec, expect_imag, expect_imag_cli is not None,
                        expect_T, expect_T_cli is not None)
    if (st0.st_size, st0.st_mtime_ns) != (st1.st_size, st1.st_mtime_ns):
        checks.append(check("log_stable_during_read", "indeterminate",
                            "log changed while being read (job still writing?)", True))
    verdict = verdict_of(checks)
    report = {
        "schema": SCHEMA,
        "tool": TOOL_NAME,
        "tool_sha256": sha256_file(os.path.abspath(__file__)),
        "ts_utc": utc_now_iso(),
        "spec_path": os.path.abspath(spec_path),
        "spec_sha256": sha256_file(spec_path),
        "spec_id": spec["spec_id"],
        "spec_source_ref": spec["source_ref"],
        "log_path": os.path.abspath(log_path),
        "log_sha256": log_sha,
        "expectations": {"expect_imag": expect_imag,
                         "expect_imag_source": "cli" if expect_imag_cli is not None else
                         ("spec" if spec_imag is not None else None),
                         "expect_T_K": expect_T,
                         "expect_T_source": "cli" if expect_T_cli is not None else
                         ("spec" if spec_T is not None else None),
                         "soft_negative_policy": spec["soft_negative_policy"],
                         "unstable_wavefunction_policy": spec.get("unstable_wavefunction_policy")
                         or DEFAULT_UNSTABLE_POLICY + " (default)"},
        "observations": obs,
        "checks": checks,
        "verdict": verdict,
        "note": "verdict is a report only; it does not advance or block any pipeline",
    }
    return report


def main(argv=None):
    ap = argparse.ArgumentParser(description="Read-only per-job QC of an ORCA 6.x output.")
    ap.add_argument("jobdir", nargs="?", help="job directory containing exactly one ORCA log")
    ap.add_argument("--log", help="explicit ORCA output file (instead of JOBDIR)")
    ap.add_argument("--spec", required=True, help="QC spec JSON (thresholds and policies; no defaults)")
    ap.add_argument("--out", help="write qc.json here (default: stdout); never inside JOBDIR")
    ap.add_argument("--expect-imag", type=int, choices=(0, 1), help="expected number of hard imaginary modes")
    ap.add_argument("--expect-T", type=float, help="expected thermochemistry temperature in K")
    ap.add_argument("--segment", type=int, help="job segment to evaluate (1-based; default: last)")
    try:
        args = ap.parse_args(argv)
    except SystemExit as exc:
        return 2 if exc.code else 0

    try:
        if bool(args.jobdir) == bool(args.log):
            raise InputError("give exactly one of JOBDIR or --log")
        log_path = args.log if args.log else find_log(args.jobdir)
        guard_dir = args.jobdir if args.jobdir else os.path.dirname(os.path.abspath(log_path))
        if args.out and is_within(args.out, guard_dir):
            raise InputError("--out %s is inside the job directory %s; refusing to write there"
                             % (args.out, guard_dir))
        report = build_report(log_path, args.spec, args.expect_imag, args.expect_T, args.segment)
    except InputError as exc:
        sys.stderr.write("orca_qc: error: %s\n" % exc)
        return 2

    text = json.dumps(report, indent=2, ensure_ascii=False) + "\n"
    if args.out:
        tmp = args.out + ".tmp.%d" % os.getpid()
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                fh.write(text)
            os.replace(tmp, args.out)
        except OSError as exc:
            sys.stderr.write("orca_qc: error: cannot write %s: %s\n" % (args.out, exc))
            return 2
        sys.stderr.write("orca_qc: verdict=%s -> %s\n" % (report["verdict"], args.out))
    else:
        sys.stdout.write(text)
    return EXIT_FOR[report["verdict"]]


if __name__ == "__main__":
    sys.exit(main())
