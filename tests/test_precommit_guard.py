"""Tests for tools/precommit_guard.sh and tools/install_precommit.sh.

Each test builds a throw-away git repository, installs the hook with the
installer and tries real `git commit`s. Key-like strings are assembled from
pieces so that this file does not trip the guard itself.
"""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
GUARD = REPO / "tools" / "precommit_guard.sh"
INSTALLER = REPO / "tools" / "install_precommit.sh"

DASHES = "-" * 5
PEM_HEADER = DASHES + "BEGIN " + "RSA PRIVATE KEY" + DASHES
JSON_KEY = '{"type": "service_account", "' + "private" + '_key": "abc"}\n'


@unittest.skipUnless(shutil.which("git") and shutil.which("bash"), "git and bash required")
class PrecommitGuardTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "repo"
        home = Path(self._tmp.name) / "home"
        home.mkdir()
        self.env = dict(os.environ)
        self.env.update(
            HOME=str(home),
            GIT_CONFIG_NOSYSTEM="1",
            GIT_CONFIG_GLOBAL=str(home / ".gitconfig"),
            GIT_AUTHOR_NAME="t",
            GIT_AUTHOR_EMAIL="t@example.invalid",
            GIT_COMMITTER_NAME="t",
            GIT_COMMITTER_EMAIL="t@example.invalid",
        )
        self.env.pop("PRECOMMIT_MAX_BYTES", None)
        self.root.mkdir()
        self.git("init", "-q")
        (self.root / "tools").mkdir()
        shutil.copy2(GUARD, self.root / "tools" / "precommit_guard.sh")
        shutil.copy2(INSTALLER, self.root / "tools" / "install_precommit.sh")
        result = self.run_cmd(["bash", "tools/install_precommit.sh"])
        self.assertEqual(result.returncode, 0, result.stderr)
        # the guard itself must be committable (it must not match its own patterns)
        self.git("add", "tools")
        first = self.commit("tooling")
        self.assertEqual(first.returncode, 0, first.stderr)

    def tearDown(self):
        self._tmp.cleanup()

    def run_cmd(self, argv):
        return subprocess.run(argv, cwd=self.root, env=self.env, capture_output=True, text=True)

    def git(self, *args):
        result = self.run_cmd(["git", *args])
        self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def commit(self, message="c"):
        return self.run_cmd(["git", "commit", "-q", "-m", message])

    def stage(self, name, content=None, size=None):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if size is not None:
            with open(path, "wb") as handle:
                handle.truncate(size)
        else:
            path.write_text(content)
        self.git("add", "-f", name)  # -f: test the hook even for ignored names

    def assert_rejected(self, fragment):
        result = self.commit()
        self.assertNotEqual(result.returncode, 0, "commit should have been refused")
        self.assertIn("REJECT", result.stderr)
        self.assertIn(fragment, result.stderr)
        # nothing was committed: the staged file is still pending
        staged = self.git("diff", "--cached", "--name-only").stdout
        self.assertTrue(staged.strip())

    def test_hook_installed(self):
        hook = self.root / ".git" / "hooks" / "pre-commit"
        self.assertTrue(os.access(hook, os.X_OK))
        self.assertIn("precommit_guard.sh", hook.read_text())

    def test_plain_python_passes(self):
        self.stage("pkg/module.py", "def f():\n    return 1\n")
        result = self.commit()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_large_file_rejected(self):
        self.stage("big.bin", size=60 * 1024 * 1024)
        self.assert_rejected("exceeds limit")

    def test_out_file_rejected(self):
        self.stage("x.out", "ORCA output\n")
        self.assert_rejected("x.out")

    def test_gbw_and_tgz_rejected(self):
        self.stage("calc/a.GBW", "binary\n")
        self.stage("bundle.tgz", "tar\n")
        result = self.commit()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("a.GBW", result.stderr)
        self.assertIn("bundle.tgz", result.stderr)

    def test_sensitive_names_rejected(self):
        for name in ("ledger-backup.json", "settlement_run1.json", "my-budget-policy.yaml",
                     "account-proof.pdf", "chemflow-cloud.json"):
            with self.subTest(name=name):
                self.stage(name, "{}\n")
                self.assert_rejected(name)
                self.git("rm", "-q", "--cached", name)

    def test_private_key_header_rejected(self):
        self.stage("notes/key.txt", "hello\n" + PEM_HEADER + "\nMIIE...\n")
        self.assert_rejected("private-key header")

    def test_json_private_key_field_rejected(self):
        self.stage("sa.json", JSON_KEY)
        self.assert_rejected("JSON private-key field")

    def test_allowlist_exempts_content_and_name_checks(self):
        self.stage("docs/secrets.md", "Example header: " + PEM_HEADER + "\n")
        self.assert_rejected("docs/secrets.md")
        (self.root / ".precommit-allowlist").write_text(
            "# documents that discuss the key patterns\n\ndocs/*.md\nfixtures/x.out\n"
        )
        self.git("add", ".precommit-allowlist")
        self.stage("fixtures/x.out", "synthetic ORCA log\n")
        result = self.commit()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_allowlist_does_not_lift_size_limit(self):
        (self.root / ".precommit-allowlist").write_text("big/*\n")
        self.git("add", ".precommit-allowlist")
        self.stage("big/blob.bin", size=60 * 1024 * 1024)
        self.assert_rejected("exceeds limit")

    def test_deleting_a_flagged_file_is_allowed(self):
        self.stage("old.out", "x\n")
        self.assertEqual(self.run_cmd(["git", "commit", "-q", "--no-verify", "-m", "legacy"]).returncode, 0)
        self.git("rm", "-q", "old.out")
        result = self.commit()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_installer_refuses_foreign_hook_without_force(self):
        hook = self.root / ".git" / "hooks" / "pre-commit"
        hook.write_text("#!/bin/sh\necho other\n")
        refused = self.run_cmd(["bash", "tools/install_precommit.sh"])
        self.assertNotEqual(refused.returncode, 0)
        forced = self.run_cmd(["bash", "tools/install_precommit.sh", "--force"])
        self.assertEqual(forced.returncode, 0, forced.stderr)
        self.assertTrue((hook.parent / "pre-commit.bak").exists())
        self.assertIn("precommit_guard.sh", hook.read_text())


class RepositoryIgnoreRulesTest(unittest.TestCase):
    """The public repository ignores result/state files but no tracked file."""

    def setUp(self):
        if not shutil.which("git") or not (REPO / ".git").exists():
            self.skipTest("needs the git checkout")

    def check_ignore(self, paths):
        return subprocess.run(
            ["git", "check-ignore", "--stdin", "--no-index"],
            cwd=REPO, input="\n".join(paths) + "\n", capture_output=True, text=True,
        )

    def test_result_files_are_ignored(self):
        paths = ["values.json", "x.out", "v2/run/chemflow-result.json", "a.tgz", "submission.json",
                 "cloud-k2.json", "ledger.json", "settlement_2026.json", "profile.json",
                 "budget-policy.json", "evidence_k2/receipt.txt", "m.gbw", "m.densities",
                 "m.uco", "m.uno", "m.qro"]
        ignored = set(self.check_ignore(paths).stdout.split())
        self.assertEqual(set(paths) - ignored, set())

    def test_no_tracked_file_is_ignored(self):
        tracked = subprocess.run(["git", "ls-files"], cwd=REPO, capture_output=True, text=True).stdout.split("\n")
        result = self.check_ignore([p for p in tracked if p])
        self.assertEqual(result.stdout.strip(), "", "tracked files hidden by .gitignore")


if __name__ == "__main__":
    unittest.main()
