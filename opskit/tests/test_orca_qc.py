import json
import os
import shutil
import tempfile
import unittest

from _util import FIXTURES, run_tool, tree_snapshot, write_json, load_json, read_bytes

import orca_qc


def fx(name):
    return os.path.join(FIXTURES, name)


class OrcaQcBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="opskit_qc_")
        self.spec = write_json(os.path.join(self.tmp, "spec.json"), {
            "spec_id": "TEST-SPEC", "source_ref": "synthetic test spec",
            "imag_threshold_cm1": 10, "temperature_tol_K": 0.01, "soft_negative_policy": "warn",
        })

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def qc(self, log, *extra, spec=None):
        out = os.path.join(self.tmp, "qc.json")
        if os.path.exists(out):
            os.remove(out)
        rc, so, se = run_tool("orca_qc.py", "--log", fx(log), "--spec", spec or self.spec,
                              "--out", out, *extra)
        rep = load_json(out) if os.path.exists(out) else None
        return rc, rep, se

    @staticmethod
    def chk(rep, name):
        return [c for c in rep["checks"] if c["name"] == name][0]


class TestConvergence(OrcaQcBase):
    def test_converged_then_lowercase_not_converged_two_blocks(self):
        rc, rep, _ = self.qc("opt_flip_two_blocks.log")
        opt = rep["observations"]["optimization"]
        self.assertFalse(opt["converged"])
        self.assertEqual(opt["n_blocks"], 2)
        self.assertEqual(opt["last_block_cycles"], 3)
        self.assertEqual(rep["observations"]["n_segments"], 1)
        self.assertEqual(self.chk(rep, "optimization_converged")["status"], "fail")
        self.assertEqual(rep["verdict"], "fail")
        self.assertEqual(rc, 1)

    def test_converged_then_not_converged_same_block(self):
        rc, rep, _ = self.qc("opt_flip_same_block.log")
        self.assertFalse(rep["observations"]["optimization"]["converged"])
        self.assertEqual(rep["observations"]["optimization"]["n_blocks"], 1)
        self.assertEqual(rc, 1)

    def test_scants_like_is_converged(self):
        rc, rep, _ = self.qc("scants_like.log", "--expect-imag", "1", "--expect-T", "298.15")
        opt = rep["observations"]["optimization"]
        self.assertTrue(opt["converged"])
        self.assertEqual(opt["n_blocks"], 4)       # 3 scan steps + TS optimization
        self.assertEqual(opt["last_block_cycles"], 4)
        self.assertEqual(opt["n_not_converged_events"], 1)  # a scan step, earlier block
        self.assertEqual(rep["observations"]["frequency_classes"]["n_hard_imaginary"], 1)
        self.assertEqual(rep["verdict"], "pass")
        self.assertEqual(rc, 0)

    def test_truncated_log_fails(self):
        rc, rep, _ = self.qc("truncated.log")
        self.assertEqual(self.chk(rep, "normal_termination")["status"], "fail")
        self.assertEqual(self.chk(rep, "optimization_converged")["status"], "fail")
        self.assertEqual(rc, 1)


class TestFrequencies(OrcaQcBase):
    def test_soft_negative_listed_not_hard(self):
        rc, rep, _ = self.qc("soft_negative.log", "--expect-imag", "0")
        fc = rep["observations"]["frequency_classes"]
        self.assertEqual(fc["n_hard_imaginary"], 0)
        self.assertEqual(fc["n_soft_negative"], 1)
        self.assertEqual(fc["soft_negative"], [-5.2])
        self.assertEqual(fc["n_zero"], 6)
        self.assertEqual(self.chk(rep, "soft_negative")["status"], "warn")
        self.assertEqual(self.chk(rep, "imaginary_modes")["status"], "pass")
        self.assertEqual(rep["verdict"], "pass")
        self.assertEqual(rc, 0)

    def test_hard_imaginary(self):
        rc, rep, _ = self.qc("hard_imag.log", "--expect-imag", "0")
        fc = rep["observations"]["frequency_classes"]
        self.assertEqual(fc["n_hard_imaginary"], 1)
        self.assertEqual(fc["hard_imaginary"], [-250.0])
        self.assertEqual(fc["n_soft_negative"], 0)
        self.assertEqual(rc, 1)
        rc, rep, _ = self.qc("hard_imag.log", "--expect-imag", "1")
        self.assertEqual(rc, 0)

    def test_threshold_comes_from_spec(self):
        spec = write_json(os.path.join(self.tmp, "spec_big.json"), {
            "spec_id": "T2", "source_ref": "x", "imag_threshold_cm1": 300, "temperature_tol_K": 0.01,
            "soft_negative_policy": "warn"})
        rc, rep, _ = self.qc("hard_imag.log", spec=spec)
        fc = rep["observations"]["frequency_classes"]
        self.assertEqual((fc["n_hard_imaginary"], fc["n_soft_negative"]), (0, 1))

    def test_classify_boundary(self):
        c = orca_qc.classify_frequencies([-10.0, -9.99, 0.0, 5.0], 10)
        self.assertEqual(c["hard_imaginary"], [-10.0])
        self.assertEqual(c["soft_negative"], [-9.99])


class TestThermo(OrcaQcBase):
    def test_temperature_mismatch_fails(self):
        rc, rep, _ = self.qc("soft_negative.log", "--expect-T", "323.15")
        self.assertEqual(rep["observations"]["thermochemistry"]["temperature_K"], 298.15)
        self.assertEqual(self.chk(rep, "temperature")["status"], "fail")
        self.assertEqual(rc, 1)

    def test_temperature_match_passes(self):
        rc, rep, _ = self.qc("hard_imag.log", "--expect-T", "323.15", "--expect-imag", "1")
        self.assertEqual(self.chk(rep, "temperature")["status"], "pass")
        th = rep["observations"]["thermochemistry"]
        self.assertAlmostEqual(th["G_minus_Eel_Eh"], 0.01234567)
        self.assertAlmostEqual(th["final_gibbs_Eh"], -100.00765433)
        self.assertEqual(th["pressure_atm"], 1.0)
        self.assertEqual(rc, 0)

    def test_spec_temperature_and_pressure(self):
        spec = write_json(os.path.join(self.tmp, "spec_tp.json"), {
            "spec_id": "T3", "source_ref": "x", "imag_threshold_cm1": 10, "temperature_tol_K": 0.01,
            "temperature_K": 323.15, "pressure_atm": 1.0, "soft_negative_policy": "warn"})
        rc, rep, _ = self.qc("soft_negative.log", spec=spec)
        self.assertEqual(self.chk(rep, "temperature")["status"], "fail")
        self.assertEqual(self.chk(rep, "pressure")["status"], "pass")
        self.assertEqual(rep["expectations"]["expect_T_source"], "spec")

    def test_cli_T_conflicting_with_spec_is_input_error(self):
        spec = write_json(os.path.join(self.tmp, "spec_t.json"), {
            "spec_id": "T4", "source_ref": "x", "imag_threshold_cm1": 10, "temperature_tol_K": 0.01,
            "temperature_K": 323.15, "soft_negative_policy": "warn"})
        rc, rep, se = self.qc("soft_negative.log", "--expect-T", "298.15", spec=spec)
        self.assertEqual(rc, 2)

    def test_missing_thermo_with_explicit_T_is_indeterminate(self):
        rc, rep, _ = self.qc("dlpno_sp.log", "--expect-T", "298.15")
        self.assertEqual(self.chk(rep, "temperature")["status"], "n/a")
        self.assertEqual(rep["verdict"], "indeterminate")
        self.assertEqual(rc, 3)


class TestSpec(OrcaQcBase):
    def test_missing_required_field_exit_2(self):
        for drop in ("spec_id", "source_ref", "imag_threshold_cm1", "temperature_tol_K",
                     "soft_negative_policy"):
            spec = {"spec_id": "S", "source_ref": "x", "imag_threshold_cm1": 10, "temperature_tol_K": 0.01,
                    "soft_negative_policy": "warn"}
            del spec[drop]
            p = write_json(os.path.join(self.tmp, "bad_%s.json" % drop), spec)
            rc, rep, se = self.qc("soft_negative.log", spec=p)
            self.assertEqual(rc, 2, drop)
            self.assertIn(drop, se)
            self.assertIsNone(rep)

    def test_wrong_type_exit_2(self):
        p = write_json(os.path.join(self.tmp, "bad_type.json"), {
            "spec_id": "S", "source_ref": "x", "imag_threshold_cm1": "10", "temperature_tol_K": 0.01,
            "soft_negative_policy": "warn"})
        rc, _, _ = self.qc("soft_negative.log", spec=p)
        self.assertEqual(rc, 2)

    def test_t1_and_version_from_spec(self):
        spec = write_json(os.path.join(self.tmp, "spec_t1.json"), {
            "spec_id": "S", "source_ref": "x", "imag_threshold_cm1": 10, "temperature_tol_K": 0.01,
            "t1_max": 0.01, "expected_engine_version": "6.1", "soft_negative_policy": "warn"})
        rc, rep, _ = self.qc("dlpno_sp.log", spec=spec)
        self.assertEqual(self.chk(rep, "t1_diagnostic")["status"], "fail")   # 0.0123 > 0.01
        self.assertEqual(self.chk(rep, "engine_version")["status"], "pass")  # 6.1.0 vs 6.1
        self.assertEqual(rc, 1)
        rc, rep, _ = self.qc("irc_like.log", spec=spec)                       # 6.0.1
        self.assertEqual(self.chk(rep, "engine_version")["status"], "fail")


class TestParse(OrcaQcBase):
    def test_dlpno_s2_stability(self):
        rc, rep, _ = self.qc("dlpno_sp.log")
        o = rep["observations"]
        self.assertEqual(o["engine_version"], "6.1.0")
        self.assertEqual(o["dlpno"], {"E0": -100.123456789, "E_corr_corrected": -0.4002,
                                      "triples_correction": -0.015, "E_CCSD_T": -100.538656789})
        self.assertAlmostEqual(o["t1_diagnostic"], 0.012345678)
        self.assertAlmostEqual(o["s2"], 0.754321)
        self.assertEqual(o["multiplicity"], 2)
        self.assertAlmostEqual(o["s2_ideal_from_log_multiplicity"], 0.75)
        self.assertEqual(o["stability"]["conclusion"], "stable")
        self.assertAlmostEqual(o["final_single_point_energy_Eh"], -100.538656789)
        self.assertFalse(o["irc_path_summary"])
        self.assertEqual(rep["verdict"], "pass")
        self.assertEqual(rc, 0)

    def test_irc_and_provenance(self):
        rc, rep, _ = self.qc("irc_like.log")
        self.assertTrue(rep["observations"]["irc_path_summary"])
        self.assertEqual(rep["tool_sha256"], orca_qc.sha256_file(orca_qc.__file__))
        self.assertEqual(rep["spec_sha256"], orca_qc.sha256_file(self.spec))
        self.assertEqual(rep["log_sha256"], orca_qc.sha256_file(fx("irc_like.log")))
        self.assertEqual(rep["spec_id"], "TEST-SPEC")


class TestJobdirReadOnly(OrcaQcBase):
    def make_job(self, *names):
        job = os.path.join(self.tmp, "job")
        os.makedirs(job, exist_ok=True)
        for n in names:
            shutil.copy(fx("soft_negative.log"), os.path.join(job, n))
        return job

    def test_jobdir_mode_does_not_write(self):
        job = self.make_job("calc.out")
        before = tree_snapshot(job)
        rc, so, se = run_tool("orca_qc.py", job, "--spec", self.spec, "--expect-imag", "0")
        self.assertEqual(rc, 0, se)
        self.assertEqual(json.loads(so)["verdict"], "pass")
        self.assertEqual(tree_snapshot(job), before)

    def test_out_inside_jobdir_refused(self):
        job = self.make_job("calc.out")
        before = tree_snapshot(job)
        rc, so, se = run_tool("orca_qc.py", job, "--spec", self.spec, "--out", os.path.join(job, "qc.json"))
        self.assertEqual(rc, 2)
        self.assertEqual(tree_snapshot(job), before)

    def test_ambiguous_jobdir_exit_2(self):
        job = self.make_job("a.out", "b.out")
        rc, so, se = run_tool("orca_qc.py", job, "--spec", self.spec)
        self.assertEqual(rc, 2)
        self.assertIn("ambiguous", se)


class TestPolicies(OrcaQcBase):
    def spec_with(self, name, **kw):
        base = {"spec_id": "P", "source_ref": "x", "imag_threshold_cm1": 10,
                "temperature_tol_K": 0.01, "soft_negative_policy": "warn"}
        base.update(kw)
        return write_json(os.path.join(self.tmp, name + ".json"), base)

    def test_soft_negative_policy(self):
        for pol, verdict, rc_exp in (("warn", "pass", 0), ("indeterminate", "indeterminate", 3),
                                     ("fail", "fail", 1)):
            rc, rep, _ = self.qc("soft_negative.log", "--expect-imag", "0",
                                 spec=self.spec_with("sn_" + pol, soft_negative_policy=pol))
            self.assertEqual(rep["verdict"], verdict, pol)
            self.assertEqual(rc, rc_exp, pol)
            self.assertEqual(rep["observations"]["frequency_classes"]["n_soft_negative"], 1)
        # no soft negative -> policy irrelevant
        rc, rep, _ = self.qc("hard_imag.log", "--expect-imag", "1",
                             spec=self.spec_with("sn_x", soft_negative_policy="fail"))
        self.assertEqual(rc, 0)

    def test_soft_negative_policy_invalid_value(self):
        rc, rep, se = self.qc("soft_negative.log", spec=self.spec_with("bad", soft_negative_policy="ignore"))
        self.assertEqual(rc, 2)
        self.assertIn("soft_negative_policy", se)

    def test_hard_imag_without_expectation_is_indeterminate(self):
        rc, rep, _ = self.qc("hard_imag.log")
        self.assertEqual(self.chk(rep, "imaginary_modes")["status"], "indeterminate")
        self.assertEqual(rep["verdict"], "indeterminate")
        self.assertEqual(rc, 3)

    def test_no_hard_imag_without_expectation_is_na(self):
        spec = self.spec_with("noexp")
        rc, rep, _ = self.qc("scants_like.log", spec=spec)        # has a hard mode
        self.assertEqual(rc, 3)
        rc, rep, _ = self.qc("dlpno_sp.log", spec=spec)           # no freq at all
        self.assertEqual(rc, 0)
        rc, rep, _ = self.qc("soft_negative.log", spec=spec)      # freq, no hard mode
        c = self.chk(rep, "imaginary_modes")
        self.assertEqual(c["status"], "n/a")
        self.assertIn("no expected count declared", c["detail"])
        self.assertEqual(rc, 0)

    def test_expected_imag_count_from_spec(self):
        spec = self.spec_with("exp1", expected_imag_count=1)
        rc, rep, _ = self.qc("hard_imag.log", spec=spec)
        self.assertEqual(rc, 0)
        self.assertEqual(rep["expectations"]["expect_imag_source"], "spec")
        rc, rep, _ = self.qc("soft_negative.log", spec=spec)
        self.assertEqual(rc, 1)
        rc, rep, se = self.qc("hard_imag.log", "--expect-imag", "0", spec=spec)
        self.assertEqual(rc, 2)                                    # CLI conflicts with spec

    def test_unstable_wavefunction_policy(self):
        rc, rep, _ = self.qc("unstable_scf.log")                   # default: indeterminate
        self.assertEqual(rep["observations"]["stability"]["conclusion"], "unstable")
        self.assertEqual(self.chk(rep, "stability")["status"], "indeterminate")
        self.assertEqual(rc, 3)
        rc, rep, _ = self.qc("unstable_scf.log", spec=self.spec_with("uw", unstable_wavefunction_policy="warn"))
        self.assertEqual(rc, 0)
        rc, rep, _ = self.qc("unstable_scf.log", spec=self.spec_with("uf", unstable_wavefunction_policy="fail"))
        self.assertEqual(rc, 1)

    def test_not_stable_wording_is_unstable(self):
        rc, rep, _ = self.qc("not_stable_wording.log")
        self.assertEqual(rep["observations"]["stability"]["conclusion"], "unstable")
        self.assertEqual(rc, 3)

    def test_s2_and_multiplicity(self):
        rc, rep, _ = self.qc("dlpno_sp.log", spec=self.spec_with("s2ok", s2_max_deviation=0.01))
        self.assertEqual(self.chk(rep, "s2")["status"], "pass")
        self.assertAlmostEqual(rep["observations"]["s2_deviation"], 0.004321, places=6)
        self.assertEqual(rc, 0)
        rc, rep, _ = self.qc("dlpno_sp.log", spec=self.spec_with("s2bad", s2_max_deviation=0.001))
        self.assertEqual(self.chk(rep, "s2")["status"], "fail")
        self.assertEqual(rc, 1)
        rc, rep, _ = self.qc("dlpno_sp.log", spec=self.spec_with("mult", multiplicity=1))
        self.assertEqual(self.chk(rep, "multiplicity")["status"], "fail")
        self.assertEqual(rc, 1)
        rc, rep, _ = self.qc("dlpno_sp.log")                       # nothing declared: report only
        self.assertEqual(self.chk(rep, "s2")["status"], "n/a")
        self.assertEqual(rc, 0)


class TestSegments(OrcaQcBase):
    def test_two_jobs_values_from_last_segment_only(self):
        spec = write_json(os.path.join(self.tmp, "t1.json"), {
            "spec_id": "S", "source_ref": "x", "imag_threshold_cm1": 10, "temperature_tol_K": 0.01,
            "soft_negative_policy": "warn", "t1_max": 0.02})
        rc, rep, _ = self.qc("two_jobs_job_number.log", spec=spec)
        o = rep["observations"]
        self.assertEqual(o["n_segments"], 2)
        self.assertEqual(o["evaluated_segment"], 2)
        self.assertEqual(o["input_new_job_echo_count"], 1)
        self.assertEqual(o["dlpno"]["E0"], -200.1)
        self.assertIsNone(o["dlpno"]["triples_correction"])     # job 1's (T) must not leak
        self.assertIsNone(o["dlpno"]["E_CCSD_T"])
        self.assertIsNone(o["t1_diagnostic"])                   # job 1's T1 must not leak
        self.assertIsNone(o["frequencies"])
        self.assertAlmostEqual(o["final_single_point_energy_Eh"], -200.9)
        self.assertEqual(self.chk(rep, "multi_segment")["status"], "warn")
        self.assertEqual(self.chk(rep, "t1_diagnostic")["status"], "n/a")
        self.assertEqual(rep["verdict"], "indeterminate")        # T1 required for a CC segment
        self.assertEqual(rc, 3)

    def test_segment_option_and_echo_skipped(self):
        rc, rep, _ = self.qc("two_jobs_job_number.log", "--segment", "1", "--expect-imag", "0")
        o = rep["observations"]
        self.assertEqual(o["evaluated_segment"], 1)
        self.assertTrue(o["optimization"]["converged"])          # echo comment ignored
        self.assertEqual(o["dlpno"]["triples_correction"], -0.015)
        self.assertEqual(rc, 0)
        rc, rep, se = self.qc("two_jobs_job_number.log", "--segment", "3")
        self.assertEqual(rc, 2)

    def test_error_in_appended_run_fails(self):
        rc, rep, _ = self.qc("normal_then_appended_error.log")
        o = rep["observations"]
        self.assertEqual(o["n_segments"], 2)
        self.assertEqual(o["file_termination"]["segments_with_errors"], [2])
        self.assertEqual(self.chk(rep, "normal_termination")["status"], "fail")
        self.assertEqual(rc, 1)

    def test_declared_jobs_without_markers_indeterminate(self):
        rc, rep, _ = self.qc("two_jobs_no_marker.log")
        self.assertEqual(self.chk(rep, "segmentation")["status"], "indeterminate")
        self.assertEqual(rc, 3)

    def test_irc_nonconvergence_not_counted_as_opt(self):
        rc, rep, _ = self.qc("ts_irc_notconv.log", "--expect-imag", "1")
        self.assertTrue(rep["observations"]["optimization"]["converged"])
        self.assertEqual(self.chk(rep, "irc_converged")["status"], "warn")
        self.assertTrue(rep["observations"]["irc_path_summary"])
        self.assertEqual(rc, 0)


class TestRound2(OrcaQcBase):
    def test_earlier_segment_unconverged_fails(self):
        rc, rep, _ = self.qc("job1_unconv_job2_sp.log")
        self.assertEqual(rep["observations"]["evaluated_segment"], 2)
        self.assertEqual(self.chk(rep, "other_segments_optimization")["status"], "fail")
        self.assertIn("[1]", self.chk(rep, "other_segments_optimization")["detail"])
        self.assertEqual(rep["verdict"], "fail")
        self.assertEqual(rc, 1)

    def test_earlier_segment_hard_imag_indeterminate(self):
        rc, rep, _ = self.qc("job1_hardimag_job2_sp.log")
        self.assertEqual(self.chk(rep, "other_segments_imaginary")["status"], "warn")
        self.assertIn("segment 1: 1", self.chk(rep, "other_segments_imaginary")["detail"])
        self.assertEqual(self.chk(rep, "other_segments_imaginary_verdict")["status"], "indeterminate")
        self.assertEqual(rc, 3)

    def test_explicit_segment_lists_other_problems_as_warn(self):
        rc, rep, _ = self.qc("job1_unconv_job2_sp.log", "--segment", "2")
        c = self.chk(rep, "other_segments")
        self.assertEqual(c["status"], "warn")
        self.assertIn("optimization not converged in segment(s) [1]", c["detail"])
        self.assertIn("hard imaginary mode(s) in segment(s) [1]", c["detail"])
        self.assertEqual(rc, 0)
        rc, rep, _ = self.qc("job1_unconv_job2_sp.log", "--segment", "1", "--expect-imag", "0")
        self.assertEqual(self.chk(rep, "optimization_converged")["status"], "fail")
        self.assertEqual(rc, 1)

    def test_unstable_then_stable_not_masked(self):
        rc, rep, _ = self.qc("stab_restart_unstable_then_stable.log")
        o = rep["observations"]
        self.assertTrue(o["stability_any_unstable"])
        self.assertEqual([e["conclusion"] for e in o["stability_events"]], ["unstable", "stable"])
        self.assertEqual(o["stability"]["last_conclusion"], "stable")
        c = self.chk(rep, "stability")
        self.assertEqual(c["status"], "indeterminate")
        self.assertIn("does not hide it", c["detail"])
        self.assertEqual(rc, 3)
        spec = write_json(os.path.join(self.tmp, "uw.json"), {
            "spec_id": "S", "source_ref": "x", "imag_threshold_cm1": 10, "temperature_tol_K": 0.01,
            "soft_negative_policy": "warn", "unstable_wavefunction_policy": "fail"})
        rc, rep, _ = self.qc("stab_restart_unstable_then_stable.log", spec=spec)
        self.assertEqual(rc, 1)

    def test_stable_only_events(self):
        rc, rep, _ = self.qc("dlpno_sp.log")
        o = rep["observations"]
        self.assertFalse(o["stability_any_unstable"])
        self.assertEqual(len(o["stability_events"]), 1)
        self.assertEqual(self.chk(rep, "stability")["status"], "pass")

    def test_synthetic_marker_ignored_and_flagged(self):
        with open(fx("soft_negative.log")) as fh:
            self.assertTrue(fh.readline().startswith("# SYNTHETIC-ORCA-FIXTURE"))
        rc, rep, _ = self.qc("soft_negative.log", "--expect-imag", "0")
        self.assertTrue(rep["observations"]["synthetic_fixture"])
        self.assertEqual(self.chk(rep, "synthetic_fixture")["status"], "warn")
        self.assertEqual(rep["observations"]["n_segments"], 1)
        self.assertEqual(rc, 0)
        # without the marker the parse is identical apart from the flag
        os.makedirs(os.path.join(self.tmp, "plainjob"))
        plain = os.path.join(self.tmp, "plainjob", "plain.log")
        with open(fx("soft_negative.log")) as src, open(plain, "w") as dst:
            dst.writelines(src.readlines()[1:])
        out = os.path.join(self.tmp, "plain.json")
        rc2, _, _ = run_tool("orca_qc.py", "--log", plain, "--spec", self.spec, "--expect-imag", "0",
                             "--out", out)
        o2 = load_json(out)["observations"]
        self.assertFalse(o2["synthetic_fixture"])
        self.assertEqual(o2["frequency_classes"], rep["observations"]["frequency_classes"])
        self.assertEqual(rc2, 0)

    def test_all_fixtures_carry_marker(self):
        import glob
        for f in glob.glob(os.path.join(FIXTURES, "*.log")):
            with open(f) as fh:
                self.assertEqual(fh.readline(), "# SYNTHETIC-ORCA-FIXTURE (not real ORCA output)\n", f)


if __name__ == "__main__":
    unittest.main()
