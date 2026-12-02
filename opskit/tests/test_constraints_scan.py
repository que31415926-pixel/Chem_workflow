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
        self.assertEqual(d["skipped"][0]["file"], os.path.join(self.art, "sub", "blob.bin"))
        self.assertIn("binary", d["skipped"][0]["reason"])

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


    def test_skipped_files_make_scan_incomplete(self):
        self.write("report.docx", b"PK\x03\x04\x00\x00wet lab glove box\x00", mode="wb")
        self.write("latin1.txt", "caf\xe9 wet lab\n".encode("latin-1"), mode="wb")
        self.write("clean.md", "nothing here\n")
        rc, so, se = run_tool("constraints_scan.py", "scan", "--constraints", EXAMPLE, self.art)
        self.assertEqual(rc, 4, se)
        self.assertIn("SKIPPED %s" % os.path.join(self.art, "report.docx"), se)
        self.assertIn("SKIPPED %s" % os.path.join(self.art, "latin1.txt"), se)
        self.assertIn("not UTF-8", se)
        rc, so, se = run_tool("constraints_scan.py", "scan", "--allow-skip", "--constraints", EXAMPLE, self.art)
        self.assertEqual(rc, 0, se)
        self.assertIn("SKIPPED", se)       # still listed

    def test_utf16_with_bom_is_scanned(self):
        self.write("u16.txt", "line one\nplan: use a wet lab\n".encode("utf-16"), mode="wb")
        rc, so, se = run_tool("constraints_scan.py", "scan", "--constraints", EXAMPLE, self.art)
        self.assertEqual(rc, 1, se)
        self.assertIn("u16.txt:2:wet[ -]?lab", so)

    def test_special_files_skipped_without_hanging(self):
        os.symlink(os.path.join(self.tmp, "missing-target"), os.path.join(self.art, "broken"))
        fifo = os.path.join(self.art, "pipe")
        if hasattr(os, "mkfifo"):
            os.mkfifo(fifo)
        rc, so, se = run_tool("constraints_scan.py", "scan", "--max-bytes", "1000",
                              "--constraints", EXAMPLE, self.art)
        self.assertEqual(rc, 4, se)
        self.assertIn("symlink", se)
        if hasattr(os, "mkfifo"):
            self.assertIn("not a regular file", se)


if __name__ == "__main__":
    unittest.main()
