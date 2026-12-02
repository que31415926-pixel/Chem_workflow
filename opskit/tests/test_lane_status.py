import json
import os
import shutil
import tempfile
import time
import unittest

from _util import run_tool, tree_snapshot, write_json, load_json, read_bytes

NORMAL_TAIL = "...\n                             ****ORCA TERMINATED NORMALLY****\nTOTAL RUN TIME: 0 days\n"
ERROR_TAIL = "...\nSCF not converged (synthetic)\nORCA finished by error termination in SCF\naborting the run\n"
RUNNING_TAIL = "...\n   GEOMETRY OPTIMIZATION CYCLE   7\n"


def touch(path, age_h=0.0, text=""):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        fh.write(text)
    t = time.time() - age_h * 3600.0
    os.utime(path, (t, t))


class TestLaneStatus(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="opskit_lane_")
        self.root = os.path.join(self.tmp, "jobs")
        self.outdir = os.path.join(self.tmp, "status")
        os.makedirs(self.root)
        os.makedirs(self.outdir)
        r = self.root
        # jobA: done step + failed (flag) step
        touch(os.path.join(r, "jobA/01_opt/START"), 10)
        touch(os.path.join(r, "jobA/01_opt/opt.out"), 8, NORMAL_TAIL)
        touch(os.path.join(r, "jobA/01_opt/END"), 8)
        touch(os.path.join(r, "jobA/01_opt/DONE"), 8)
        touch(os.path.join(r, "jobA/02_freq/START"), 7)
        touch(os.path.join(r, "jobA/02_freq/FAILED"), 6)
        touch(os.path.join(r, "jobA/JOB_DONE"), 6)
        # jobB: error termination in log (no flag) + stale running step
        touch(os.path.join(r, "jobB/01_opt/START"), 3)
        touch(os.path.join(r, "jobB/01_opt/opt.out"), 2, ERROR_TAIL)
        touch(os.path.join(r, "jobB/02_sp/START"), 12)
        touch(os.path.join(r, "jobB/02_sp/sp.out"), 10, RUNNING_TAIL)
        # jobC: overdue running, queued, waiting, old WAITING + START
        touch(os.path.join(r, "jobC/01_opt/START"), 5)
        touch(os.path.join(r, "jobC/01_opt/opt.out"), 0.1, RUNNING_TAIL)
        os.makedirs(os.path.join(r, "jobC/02_freq"))
        touch(os.path.join(r, "jobC/03_sp/WAITING"), 1)
        touch(os.path.join(r, "jobC/04_x/WAITING"), 2)
        touch(os.path.join(r, "jobC/04_x/START"), 1)
        touch(os.path.join(r, "jobC/04_x/x.out"), 0.2, RUNNING_TAIL)
        os.makedirs(os.path.join(r, "jobC/notes"))  # not a step dir
        self.expect = write_json(os.path.join(self.tmp, "expected.json"),
                                 {"jobC/01_opt": 2, "*/04_*": 100})
        self.out = os.path.join(self.outdir, "status.json")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_scan(self, *extra):
        rc, so, se = run_tool("lane_status.py", "--root", self.root, "--node", "nodeX",
                              "--state-file", self.out, "--out", self.out,
                              "--expect", self.expect, "--stale-hours", "6", *extra)
        self.assertEqual(rc, 0, se)
        return load_json(self.out)

    def steps(self, st):
        return {"%s/%s" % (s["job"], s["step"]): s for s in st["steps"]}

    def test_states(self):
        st = self.run_scan()
        s = self.steps(st)
        self.assertEqual(st["schema"], "lane-status/1")
        self.assertEqual(st["node"], "nodeX")
        self.assertTrue(st["ts_utc"].endswith("Z"))
        self.assertEqual(s["jobA/01_opt"]["state"], "done")
        self.assertEqual(s["jobA/02_freq"]["state"], "failed")
        self.assertEqual(s["jobB/01_opt"]["state"], "failed")
        self.assertIn("error", s["jobB/01_opt"]["log_tail_hint"])
        self.assertEqual(s["jobB/02_sp"]["state"], "stale")
        self.assertEqual(s["jobC/01_opt"]["state"], "running")
        self.assertEqual(s["jobC/02_freq"]["state"], "queued")
        self.assertEqual(s["jobC/03_sp"]["state"], "waiting")
        self.assertEqual(s["jobC/04_x"]["state"], "running")
        self.assertNotIn("jobC/notes", s)
        self.assertTrue(s["jobA/01_opt"]["started_utc"].endswith("Z"))
        self.assertAlmostEqual(s["jobA/01_opt"]["age_h"], 2.0, places=1)  # START->END
        self.assertEqual(st["counts"]["failed"], 2)
        self.assertEqual(st["counts"]["total"], 8)
        jobs = {j["job"]: j for j in st["jobs"]}
        self.assertTrue(jobs["jobA"]["job_done"])
        self.assertFalse(jobs["jobB"]["job_done"])

    def test_overdue(self):
        s = self.steps(self.run_scan())
        self.assertEqual(s["jobC/01_opt"]["expected_h"], 2.0)
        self.assertTrue(s["jobC/01_opt"]["overdue"])        # 5 h > 1.6 x 2 h
        self.assertEqual(s["jobC/04_x"]["expected_h"], 100.0)  # glob
        self.assertFalse(s["jobC/04_x"]["overdue"])
        self.assertIsNone(s["jobB/02_sp"]["expected_h"])
        self.assertFalse(s["jobB/02_sp"]["overdue"])

    def test_heartbeat_and_changes(self):
        st1 = self.run_scan()
        self.assertEqual(st1["heartbeat_seq"], 1)
        self.assertEqual(len(st1["changes_since_prev"]), 8)   # all new
        touch(os.path.join(self.root, "jobC/02_freq/START"), 0)
        st2 = self.run_scan()
        self.assertEqual(st2["heartbeat_seq"], 2)
        self.assertEqual(st2["changes_since_prev"],
                         [{"job": "jobC", "step": "02_freq", "from": "queued", "to": "running"}])
        st3 = self.run_scan()
        self.assertEqual(st3["heartbeat_seq"], 3)
        self.assertEqual(st3["changes_since_prev"], [])

    def test_read_only(self):
        before = tree_snapshot(self.root)
        self.run_scan()
        self.run_scan()
        self.assertEqual(tree_snapshot(self.root), before)

    def test_out_inside_root_refused(self):
        rc, so, se = run_tool("lane_status.py", "--root", self.root, "--node", "n",
                              "--out", os.path.join(self.root, "status.json"))
        self.assertEqual(rc, 2)
        self.assertFalse(os.path.exists(os.path.join(self.root, "status.json")))

    def test_corrupt_state_file_restarts(self):
        with open(self.out, "w") as fh:
            fh.write("{not json")
        st = self.run_scan()
        self.assertEqual(st["heartbeat_seq"], 1)
        self.assertTrue(st["warnings"])

    def test_now_override_for_replay(self):
        st = self.run_scan("--now", "2030-01-01T00:00:00Z")
        self.assertEqual(st["ts_utc"], "2030-01-01T00:00:00Z")
        self.assertEqual(self.steps(st)["jobC/01_opt"]["state"], "stale")


    def test_retry_overrides_old_flags(self):
        r = self.root
        touch(os.path.join(r, "jobD/01_opt/FAILED"), 20)
        touch(os.path.join(r, "jobD/01_opt/opt.out"), 20.5, ERROR_TAIL)   # old attempt's log
        touch(os.path.join(r, "jobD/01_opt/START"), 0.5)                  # retry started
        touch(os.path.join(r, "jobD/02_freq/DONE"), 30)
        touch(os.path.join(r, "jobD/02_freq/END"), 30)
        touch(os.path.join(r, "jobD/02_freq/START"), 1)
        touch(os.path.join(r, "jobD/02_freq/freq.out"), 0.2, RUNNING_TAIL)
        touch(os.path.join(r, "jobD/03_sp/START"), 10)                    # retry gone stale
        touch(os.path.join(r, "jobD/03_sp/FAILED"), 12)
        touch(os.path.join(r, "jobD/04_ok/START"), 3)                     # normal (flags newer)
        touch(os.path.join(r, "jobD/04_ok/FAILED"), 2)
        s = self.steps(self.run_scan())
        self.assertEqual(s["jobD/01_opt"]["state"], "running")
        self.assertIn("overridden", s["jobD/01_opt"]["log_tail_hint"])
        self.assertIn("log predates START", s["jobD/01_opt"]["log_tail_hint"])
        self.assertEqual(s["jobD/02_freq"]["state"], "running")
        self.assertIn("DONE", s["jobD/02_freq"]["log_tail_hint"])
        self.assertEqual(s["jobD/03_sp"]["state"], "stale")
        self.assertEqual(s["jobD/04_ok"]["state"], "failed")

    def test_unreadable_dirs_do_not_crash_scan(self):
        import io
        import contextlib
        import lane_status
        bad_job = os.path.join(self.root, "jobB")
        bad_step = os.path.join(self.root, "jobC", "01_opt")
        real_listdir = os.listdir

        def fake_listdir(path):
            if os.path.abspath(path) in (bad_job, bad_step):
                raise PermissionError(13, "Permission denied", path)
            return real_listdir(path)

        lane_status.os.listdir = fake_listdir
        try:
            with contextlib.redirect_stderr(io.StringIO()):
                rc = lane_status.main(["--root", self.root, "--node", "n", "--out", self.out])
        finally:
            lane_status.os.listdir = real_listdir
        self.assertEqual(rc, 0)
        st = load_json(self.out)
        s = {(x["job"], x["step"]): x for x in st["steps"]}
        self.assertEqual(s[("jobB", None)]["state"], "unreadable")
        self.assertIn("Permission denied", s[("jobB", None)]["error"])
        self.assertEqual(s[("jobC", "01_opt")]["state"], "unreadable")
        self.assertEqual(s[("jobA", "01_opt")]["state"], "done")      # rest scanned normally
        self.assertEqual(s[("jobC", "02_freq")]["state"], "queued")
        self.assertEqual(st["counts"]["unreadable"], 2)
        self.assertEqual(len(st["warnings"]), 2)

    def test_state_file_with_garbage_steps(self):
        write_json(self.out, {"schema": "lane-status/1", "heartbeat_seq": 4, "steps": [1, "x", None]})
        st = self.run_scan()
        self.assertEqual(st["heartbeat_seq"], 5)


if __name__ == "__main__":
    unittest.main()
