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
  * No scientific threshold has a default. Every threshold comes from the
    spec file given with --spec; a missing required field is exit code 2.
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
SCHEMA = "orca-qc/1"

REQUIRED_SPEC_FIELDS = {
    "spec_id": str,
    "source_ref": str,
    "imag_threshold_cm1": (int, float),
    "temperature_tol_K": (int, float),
}
OPTIONAL_SPEC_FIELDS = {
    "t1_max": (int, float),
    "expected_engine_version": str,
    "temperature_K": (int, float),
    "pressure_atm": (int, float),
}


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
    if spec.get("t1_max") is not None and spec["t1_max"] <= 0:
        raise InputError("spec t1_max must be > 0")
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
    if len(cands) == 1:
        return cands[0]
    orca = [c for c in cands if looks_like_orca(c)]
    if len(orca) == 1:
        return orca[0]
    raise InputError("ambiguous: %d candidate ORCA logs in %s (%s); choose one with --log"
                     % (len(orca) or len(cands), jobdir,
                        ", ".join(os.path.basename(c) for c in (orca or cands))))


# --------------------------------------------------------------------------
# parser

FLOAT = r"[-+]?\d+(?:\.\d*)?(?:[eE][-+]?\d+)?"

RE_VERSION = re.compile(r"Program Version\s+(\d+(?:\.\d+)*)")
RE_NORMAL = re.compile(r"ORCA TERMINATED NORMALLY")
RE_OPT_CYCLE = re.compile(r"GEOMETRY OPTIMIZATION CYCLE\s+(\d+)", re.I)
RE_OPT_CONV = re.compile(r"THE OPTIMIZATION HAS CONVERGED", re.I)
RE_OPT_NOTCONV = re.compile(r"did not converge|has not converged", re.I)
RE_FSPE = re.compile(r"FINAL SINGLE POINT ENERGY\s+(" + FLOAT + ")")
RE_VIB_HDR = re.compile(r"^\s*VIBRATIONAL FREQUENCIES\s*$")
RE_VIB_LINE = re.compile(r"^\s*(\d+):\s+(" + FLOAT + r")\s+cm\*\*-1(.*)$")
RE_THERMO_HDR = re.compile(r"THERMOCHEMISTRY AT\s+(" + FLOAT + r")\s*K", re.I)
RE_TEMP = re.compile(r"^\s*Temperature\s+\.\.\.\s+(" + FLOAT + r")\s*K")
RE_PRES = re.compile(r"^\s*Pressure\s+\.\.\.\s+(" + FLOAT + r")\s*atm")
RE_GMINUSE = re.compile(r"^\s*G-E\(el\)\s+\.\.\.\s+(" + FLOAT + r")\s*Eh")
RE_FINAL_G = re.compile(r"^\s*Final Gibbs free energy\s+\.\.\.\s+(" + FLOAT + r")\s*Eh")
RE_T1 = re.compile(r"T1 diagnostic\s+\.\.\.\s+(" + FLOAT + ")", re.I)
RE_S2 = re.compile(r"Expectation value of <S\*\*2>\s*:\s*(" + FLOAT + ")")
RE_MULT = re.compile(r"^\s*Multiplicity\s+Mult\s+\.+\s+(\d+)")
RE_STAB = re.compile(r"stability analysis", re.I)
RE_IRC = re.compile(r"IRC PATH SUMMARY")
DLPNO_KEYS = [
    ("E0", re.compile(r"^\s*E\(0\)\s+\.\.\.\s+(" + FLOAT + ")")),
    ("E_corr_corrected", re.compile(r"^\s*E\(CORR\)\(corrected\)\s+\.\.\.\s+(" + FLOAT + ")")),
    ("triples_correction", re.compile(r"^\s*Triples Correction \(T\)\s+\.\.\.\s+(" + FLOAT + ")")),
    ("E_CCSD_T", re.compile(r"^\s*E\(CCSD\(T\)\)\s+\.\.\.\s+(" + FLOAT + ")")),
]


def parse_log(path):
    obs = {
        "engine_version": None,
        "normal_termination": False,
        "optimization": {"n_blocks": 0, "last_block_cycles": None, "converged": None,
                         "n_converged_events": 0, "n_not_converged_events": 0,
                         "last_event_line": None},
        "final_single_point_energy_Eh": None,
        "n_final_single_point_energies": 0,
        "frequencies": None,
        "thermochemistry": None,
        "t1_diagnostic": None,
        "s2": None,
        "multiplicity": None,
        "stability": None,
        "irc_path_summary": False,
        "dlpno": None,
        "n_lines": 0,
    }
    opt = obs["optimization"]
    seen_cycle = False
    vib_blocks = []
    in_vib = False
    vib_cur = None
    thermo = None
    dlpno = {}
    stab_lines = []

    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        for lineno, line in enumerate(fh, 1):
            obs["n_lines"] = lineno
            if obs["engine_version"] is None:
                m = RE_VERSION.search(line)
                if m:
                    obs["engine_version"] = m.group(1)
            if RE_NORMAL.search(line):
                obs["normal_termination"] = True

            # --- optimization blocks: reset at cycle 1, last event wins
            m = RE_OPT_CYCLE.search(line)
            if m:
                n = int(m.group(1))
                if n == 1 or not seen_cycle:
                    opt["n_blocks"] += 1
                    opt["converged"] = None  # new block: state reset
                seen_cycle = True
                opt["last_block_cycles"] = n
            if RE_OPT_CONV.search(line):
                opt["converged"] = True
                opt["n_converged_events"] += 1
                opt["last_event_line"] = lineno
            elif RE_OPT_NOTCONV.search(line):
                opt["converged"] = False
                opt["n_not_converged_events"] += 1
                opt["last_event_line"] = lineno

            m = RE_FSPE.search(line)
            if m:
                obs["final_single_point_energy_Eh"] = float(m.group(1))
                obs["n_final_single_point_energies"] += 1

            # --- vibrational frequencies (keep every block, use the last)
            if RE_VIB_HDR.match(line):
                in_vib = True
                vib_cur = []
                vib_blocks.append(vib_cur)
                continue
            if in_vib:
                m = RE_VIB_LINE.match(line)
                if m:
                    vib_cur.append(float(m.group(2)))
                    continue
                stripped = line.strip()
                if vib_cur and stripped and not stripped.startswith("-"):
                    # first non-matching, non-blank line after the table ends it
                    in_vib = False
                elif stripped.upper().startswith(("NORMAL MODES", "IR SPECTRUM")):
                    in_vib = False

            # --- thermochemistry (last block wins)
            m = RE_THERMO_HDR.search(line)
            if m:
                thermo = {"header_T_K": float(m.group(1)), "temperature_K": None,
                          "temperature_decimals": None, "pressure_atm": None,
                          "pressure_decimals": None, "G_minus_Eel_Eh": None,
                          "final_gibbs_Eh": None, "start_line": lineno}
                continue
            if thermo is not None:
                m = RE_TEMP.match(line)
                if m:
                    thermo["temperature_K"] = float(m.group(1))
                    thermo["temperature_decimals"] = decimals_of(m.group(1))
                m = RE_PRES.match(line)
                if m:
                    thermo["pressure_atm"] = float(m.group(1))
                    thermo["pressure_decimals"] = decimals_of(m.group(1))
                m = RE_GMINUSE.match(line)
                if m:
                    thermo["G_minus_Eel_Eh"] = float(m.group(1))
                m = RE_FINAL_G.match(line)
                if m:
                    thermo["final_gibbs_Eh"] = float(m.group(1))

            m = RE_T1.search(line)
            if m:
                obs["t1_diagnostic"] = float(m.group(1))
            m = RE_S2.search(line)
            if m:
                obs["s2"] = float(m.group(1))
            m = RE_MULT.match(line)
            if m:
                obs["multiplicity"] = int(m.group(1))
            if RE_STAB.search(line):
                stab_lines.append(line.strip())
            if RE_IRC.search(line):
                obs["irc_path_summary"] = True
            for key, rx in DLPNO_KEYS:
                m = rx.match(line)
                if m:
                    dlpno[key] = float(m.group(1))

    if vib_blocks and vib_blocks[-1]:
        obs["frequencies"] = {"n_blocks": len(vib_blocks), "values_cm1": vib_blocks[-1]}
    if thermo is not None:
        obs["thermochemistry"] = thermo
    if dlpno:
        for key, _ in DLPNO_KEYS:
            dlpno.setdefault(key, None)
        obs["dlpno"] = dlpno
    if obs["s2"] is not None and obs["multiplicity"] is not None:
        s = (obs["multiplicity"] - 1) / 2.0
        obs["s2_ideal"] = s * (s + 1)
        obs["s2_deviation"] = round(obs["s2"] - obs["s2_ideal"], 6)
    obs["stability"] = classify_stability(stab_lines)
    return obs


def classify_stability(lines):
    """Conclusion of the last stability-analysis statement, if any."""
    verdict = None
    for line in lines:
        low = line.lower()
        if "unstable" in low or "instabilit" in low:
            verdict = "unstable"
        elif "stable" in low:
            verdict = "stable"
    if not lines:
        return None
    return {"conclusion": verdict, "last_line": lines[-1][:200]}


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

def check(name, status, detail, required=False):
    return {"name": name, "status": status, "detail": detail, "required": required}


def run_checks(obs, spec, expect_imag, expect_T, expect_T_from_cli=False):
    checks = []
    has_freq_or_thermo = bool(obs["frequencies"]) or obs["thermochemistry"] is not None
    thr = spec["imag_threshold_cm1"]

    checks.append(check("normal_termination",
                        "pass" if obs["normal_termination"] else "fail",
                        "ORCA TERMINATED NORMALLY %s" % ("found" if obs["normal_termination"] else "not found"),
                        required=True))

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
            checks.append(check("optimization_converged", "n/a", "no geometry optimization in log"))
    elif opt["converged"] is None:
        checks.append(check("optimization_converged", "fail",
                            "last optimization block (%d cycles) has no convergence statement"
                            % (opt["last_block_cycles"] or 0), True))
    else:
        checks.append(check("optimization_converged", "pass" if opt["converged"] else "fail",
                            "last event (line %s) %s; %d block(s), last block %s cycle(s)"
                            % (opt["last_event_line"], "converged" if opt["converged"] else "NOT converged",
                               opt["n_blocks"], opt["last_block_cycles"]), True))

    checks.append(check("final_single_point_energy",
                        "pass" if obs["final_single_point_energy_Eh"] is not None else "warn",
                        "last FINAL SINGLE POINT ENERGY = %s" % obs["final_single_point_energy_Eh"]))

    freq = obs.get("frequency_classes")
    if freq is None:
        checks.append(check("imaginary_modes", "n/a",
                            "no VIBRATIONAL FREQUENCIES block"
                            + ("; --expect-imag %d given" % expect_imag if expect_imag is not None else ""),
                            required=expect_imag is not None))
    else:
        detail = "hard=%d (nu <= -%g), soft_negative=%d %s; threshold from spec %s" % (
            freq["n_hard_imaginary"], thr, freq["n_soft_negative"], freq["soft_negative"],
            spec["spec_id"])
        if expect_imag is None:
            checks.append(check("imaginary_modes", "n/a", detail + "; no --expect-imag given"))
        else:
            ok = freq["n_hard_imaginary"] == expect_imag
            checks.append(check("imaginary_modes", "pass" if ok else "fail",
                                detail + "; expected hard=%d" % expect_imag, True))
        checks.append(check("soft_negative_listed",
                            "warn" if freq["n_soft_negative"] else "pass",
                            ("%d soft negative mode(s) %s listed separately (-%g < nu < 0)"
                             % (freq["n_soft_negative"], freq["soft_negative"], thr))
                            if freq["n_soft_negative"] else "none"))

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

    t1max = spec.get("t1_max")
    if t1max is not None:
        if obs["t1_diagnostic"] is None:
            status = "n/a"
            checks.append(check("t1_diagnostic", status, "t1_max %g in spec but no T1 in log" % t1max,
                                required=obs["dlpno"] is not None))
        else:
            checks.append(check("t1_diagnostic", "pass" if obs["t1_diagnostic"] <= t1max else "fail",
                                "T1 %g, max %g" % (obs["t1_diagnostic"], t1max), True))
    elif obs["t1_diagnostic"] is not None:
        checks.append(check("t1_diagnostic", "n/a", "T1 %g reported; no t1_max in spec" % obs["t1_diagnostic"]))

    st = obs["stability"]
    if st is not None:
        concl = st["conclusion"]
        checks.append(check("stability", "warn" if concl != "stable" else "pass",
                            "conclusion=%s (%s)" % (concl, st["last_line"])))

    if obs["s2"] is not None:
        checks.append(check("s2", "n/a", "<S**2> = %g (ideal %s); reported only, no threshold in spec"
                            % (obs["s2"], obs.get("s2_ideal"))))
    return checks


def verdict_of(checks):
    if any(c["status"] == "fail" for c in checks):
        return "fail"
    if any(c["status"] == "n/a" and c["required"] for c in checks):
        return "indeterminate"
    return "pass"


EXIT_FOR = {"pass": 0, "fail": 1, "indeterminate": 3}


# --------------------------------------------------------------------------
# main

def build_report(log_path, spec_path, expect_imag, expect_T_cli):
    spec = load_spec(spec_path)
    spec_T = spec.get("temperature_K")
    expect_T = expect_T_cli if expect_T_cli is not None else spec_T
    if expect_T_cli is not None and spec_T is not None and \
            abs(expect_T_cli - spec_T) > spec["temperature_tol_K"]:
        raise InputError("--expect-T %g conflicts with spec temperature_K %g" % (expect_T_cli, spec_T))
    if not os.path.isfile(log_path):
        raise InputError("log not found: %s" % log_path)

    obs = parse_log(log_path)
    if obs["frequencies"]:
        obs["frequency_classes"] = classify_frequencies(obs["frequencies"]["values_cm1"],
                                                        spec["imag_threshold_cm1"])
    else:
        obs["frequency_classes"] = None
    checks = run_checks(obs, spec, expect_imag, expect_T, expect_T_cli is not None)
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
        "log_sha256": sha256_file(log_path),
        "expectations": {"expect_imag": expect_imag, "expect_T_K": expect_T,
                         "expect_T_source": "cli" if expect_T_cli is not None else
                         ("spec" if spec_T is not None else None)},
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
    ap.add_argument("--spec", required=True, help="QC spec JSON (thresholds; no defaults)")
    ap.add_argument("--out", help="write qc.json here (default: stdout); never inside JOBDIR")
    ap.add_argument("--expect-imag", type=int, choices=(0, 1), help="expected number of hard imaginary modes")
    ap.add_argument("--expect-T", type=float, help="expected thermochemistry temperature in K")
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
        report = build_report(log_path, args.spec, args.expect_imag, args.expect_T)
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
