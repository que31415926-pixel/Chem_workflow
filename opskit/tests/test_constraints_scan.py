import hashlib
import json
import os
import shutil
import tempfile
import unittest

from _util import OPSKIT, run_tool, load_json, read_bytes

EXAMPLE = os.path.join(OPSKIT, "examples", "CONSTRAINTS.example.md")


class TestConstraintsScan(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="opskit_cons_")
        self.art = os.path.join(self.tmp, "artefacts")
        os.makedirs(os.path.join(self.art, "sub"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write(self, rel, text, mode="w"):
        p = os.path.join(self.art, rel)
        with open(p, mode) as fh:
            fh.write(text)
        return p

    def test_header(self):
        rc, so, se = run_tool("constraints_scan.py", "header", EXAMPLE)
        self.assertEqual(rc, 0, se)
        sha = hashlib.sha256(read_bytes(EXAMPLE)).hexdigest()
        self.assertEqual(so.strip(), "CONSTRAINTS sha256=%s version=0.1-example" % sha)

    def test_header_without_version(self):
        p = os.path.join(self.tmp, "C.md")
        with open(p, "w") as fh:
            fh.write("# no version here\n```forbidden\nfoo\n```\n")
        rc, so, se = run_tool("constraints_scan.py", "header", p)
        self.assertEqual(rc, 2)
        self.assertIn("version=MISSING", so)

    def test_scan_hits(self):
        self.write("plan.md", "Step 1: compute.\nStep 2: move the samples into a Glovebox.\n")
        self.write("sub/run.sh", "export DYLD_LIBRARY_PATH=/x\nrm -rf /scratch/old\necho ok\n")
        self.write("sub/clean.txt", "nothing to see\n")
        self.write("sub/blob.bin", b"\x00\x01wet lab\x00", mode="wb")
        rc, so, se = run_tool("constraints_scan.py", "scan", "--constraints", EXAMPLE, self.art)
        self.assertEqual(rc, 1, se)
        lines = so.strip().splitlines()
        self.assertEqual(len(lines), 3)
        self.assertTrue(lines[0].startswith(os.path.join(self.art, "plan.md") + ":2:glove ?box\t"))
        self.assertIn(":1:DYLD_LIBRARY_PATH\t", lines[1])
        self.assertIn("run.sh:2:", lines[2])
        rc, so, se = run_tool("constraints_scan.py", "scan", "--json", "--constraints", EXAMPLE, self.art)
        d = json.loads(so)
        self.assertEqual(len(d["hits"]), 3)
        self.assertEqual(d["files_skipped"], 1)   # binary

    def test_scan_clean(self):
        self.write("plan.md", "All steps are computational.\nUse git push without force flags.\n")
        rc, so, se = run_tool("constraints_scan.py", "scan", "--constraints", EXAMPLE, self.art)
        self.assertEqual(rc, 0, so + se)
        self.assertEqual(so, "")

    def test_constraints_file_itself_skipped(self):
        c = os.path.join(self.art, "CONSTRAINTS.md")
        shutil.copy(EXAMPLE, c)
        rc, so, se = run_tool("constraints_scan.py", "scan", "--constraints", c, self.art)
        self.assertEqual(rc, 0, so)

    def test_bad_constraints(self):
        p = os.path.join(self.tmp, "C.md")
        with open(p, "w") as fh:
            fh.write("version: 1\nno block\n")
        rc, so, se = run_tool("constraints_scan.py", "scan", "--constraints", p, self.art)
        self.assertEqual(rc, 2)
        with open(p, "w") as fh:
            fh.write("version: 1\n```forbidden\n(unclosed\n```\n")
        rc, so, se = run_tool("constraints_scan.py", "scan", "--constraints", p, self.art)
        self.assertEqual(rc, 2)
        self.assertIn("bad regex", se)


if __name__ == "__main__":
    unittest.main()
