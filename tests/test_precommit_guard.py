"""Tests for tools/precommit_guard.sh, tools/install_precommit.sh and the
leak-guard workflow.

Each test builds a throw-away git repository, installs the hook with the
installer and tries real `git commit`s (or runs the guard in --range mode).
Key-, token- and ORCA-like strings are assembled from pieces so that this file
does not trip the guard itself.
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
WORKFLOW = REPO / ".github" / "workflows" / "leak-guard.yml"

DASHES = "-" * 5
PEM_HEADER = DASHES + "BEGIN " + "RSA PRIVATE KEY" + DASHES
PGP_HEADER = DASHES + "BEGIN PGP " + "PRIVATE KEY BLOCK" + DASHES
JSON_KEY = '{"type": "service_account", "' + "private" + '_key": "abc"}\n'
GH_TOKEN = "gh" + "p_" + "A1b2C3d4E5" * 3 + "F6g7H8"          # 36 characters after the prefix
GH_PAT = "github" + "_pat_" + "11ABCDEFG0" + "abcdefghij_KLMNOPQRST"
ORCA_BANNER = " " * 33 + "* " + "   ".join("ORCA") + " *\n"   # the program banner
ORCA_END = "                             ****ORCA " + "TERMINATED NORMALLY****\n"
SIXTY_MB = 60 * 1024 * 1024
FIXTURE_MARKER = "SYNTHETIC-ORCA-FIXTURE"
ZERO = "0" * 40


def git_env(home):
    env = dict(os.environ)
    env.update(
        HOME=str(home),
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL=str(home / ".gitconfig"),
        GIT_AUTHOR_NAME="t",
        GIT_AUTHOR_EMAIL="t@example.invalid",
        GIT_COMMITTER_NAME="t",
        GIT_COMMITTER_EMAIL="t@example.invalid",
    )
    env.pop("PRECOMMIT_MAX_BYTES", None)
    return env


@unittest.skipUnless(shutil.which("git") and shutil.which("bash"), "git and bash required")
class PrecommitGuardTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.root = self.tmp / "repo"
        home = self.tmp / "home"
        home.mkdir()
        self.env = git_env(home)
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

    def run_cmd(self, argv, cwd=None):
        return subprocess.run(argv, cwd=cwd or self.root, env=self.env, capture_output=True, text=True)

    def git(self, *args):
        result = self.run_cmd(["git", *args])
        self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def commit(self, message="c", verify=True):
        argv = ["git", "commit", "-q", "-m", message]
        if not verify:
            argv.append("--no-verify")
        return self.run_cmd(argv)

    def guard(self, *args):
        return self.run_cmd(["bash", "tools/precommit_guard.sh", *args])

    def write(self, name, content=None, size=None):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if size is not None:
            with open(path, "wb") as handle:
                handle.truncate(size)
        else:
            path.write_text(content, encoding="utf-8")
        return path

    def stage(self, name, content=None, size=None):
        self.write(name, content, size)
        # -f: test the hook even for ignored names; "--" and a literal pathspec
        # so that names like "a?" or "0:key" are taken as they are
        self.run_cmd(["git", "config", "core.quotepath", "false"])
        result = self.run_cmd(["git", "--literal-pathspecs", "add", "-f", "--", name])
        self.assertEqual(result.returncode, 0, result.stderr)

    def assert_rejected(self, fragment):
        result = self.commit()
        self.assertNotEqual(result.returncode, 0, "commit should have been refused")
        self.assertIn("REJECT", result.stderr)
        self.assertIn(fragment, result.stderr)
        # nothing was committed: the staged file is still pending
        staged = self.git("diff", "--cached", "--name-only").stdout
        self.assertTrue(staged.strip())
        return result

    def assert_accepted(self):
        result = self.commit()
        self.assertEqual(result.returncode, 0, result.stderr)
        return result

    # --- basics ------------------------------------------------------------
    def test_hook_installed(self):
        hook = self.root / ".git" / "hooks" / "pre-commit"
        self.assertTrue(os.access(hook, os.X_OK))
        self.assertIn("precommit_guard.sh", hook.read_text())

    def test_plain_python_passes(self):
        self.stage("pkg/module.py", "def f():\n    return 1\n")
        self.assert_accepted()

    def test_large_file_rejected(self):
        self.stage("big.bin", size=SIXTY_MB)
        self.assert_rejected("exceeds limit")

    def test_out_file_rejected(self):
        self.stage("x.out", "some output\n")
        self.assert_rejected("x.out")

    def test_extensions_are_case_insensitive(self):
        for name in ("calc/a.GBW", "bundle.tgz", "x.OUT", "y.Gbw", "z.Out"):
            self.stage(name, "data\n")
        result = self.commit()
        self.assertNotEqual(result.returncode, 0)
        for name in ("a.GBW", "bundle.tgz", "x.OUT", "y.Gbw", "z.Out"):
            self.assertIn(name, result.stderr)

    def test_sensitive_names_rejected(self):
        for name in ("ledger-backup.json", "settlement_run1.json", "my-budget-policy.yaml",
                     "account-proof.pdf", "chemflow-cloud.json"):
            with self.subTest(name=name):
                self.stage(name, "{}\n")
                self.assert_rejected(name)
                self.git("rm", "-q", "--cached", name)

    # --- content: keys and tokens -------------------------------------------
    def test_private_key_header_rejected(self):
        self.stage("notes/key.txt", "hello\n" + PEM_HEADER + "\nMIIE...\n")
        self.assert_rejected("private-key block header")

    def test_pgp_private_key_block_rejected(self):
        self.stage("notes/pgp.asc", PGP_HEADER + "\n\nlQOYBF...\n")
        self.assert_rejected("private-key block header")

    def test_json_private_key_field_rejected(self):
        self.stage("sa.json", JSON_KEY)
        self.assert_rejected("JSON private-key field")

    def test_github_tokens_rejected(self):
        for name, token in (("ci.sh", GH_TOKEN), ("notes.md", GH_PAT)):
            with self.subTest(name=name):
                self.stage(name, "export TOKEN=" + token + "\n")
                self.assert_rejected("access token")
                self.git("rm", "-q", "--cached", name)

    def test_token_prefix_alone_is_not_a_token(self):
        self.stage("doc.md", "Fine-grained tokens start with gh" + "p_ or github" + "_pat_.\n")
        self.assert_accepted()

    # --- content: ORCA output -------------------------------------------------
    def test_orca_banner_in_renamed_log_rejected(self):
        self.stage("results/res.log", "\n" + ORCA_BANNER + "\nFINAL SINGLE POINT ENERGY -76.1\n")
        self.assert_rejected("looks like ORCA output")

    def test_orca_termination_line_rejected(self):
        self.stage("tail.txt", "...\n" + ORCA_END)
        self.assert_rejected("looks like ORCA output")

    def test_orca_allowlist_applies_to_code_only(self):
        self.write(".precommit-allowlist", "orca:parsers/*\n")
        self.git("add", ".precommit-allowlist")
        self.stage("parsers/reader.py", "MARK = '" + ORCA_END.strip() + "'\n")
        self.assert_accepted()
        # an orca: entry still enforces the key checks ...
        self.stage("parsers/other.py", "MARK = '" + ORCA_END.strip() + "'\n" + PEM_HEADER + "\n")
        self.assert_rejected("private-key block header")
        self.git("rm", "-q", "--cached", "parsers/other.py")
        # ... and never covers text logs, whatever the path
        for name in ("parsers/copied.log", "parsers/notes.TXT", "parsers/run.dat"):
            with self.subTest(name=name):
                self.stage(name, ORCA_BANNER + ORCA_END)
                self.assert_rejected("looks like ORCA output")
                self.git("rm", "-q", "--cached", name)

    def test_unmarked_realistic_log_in_fixture_dir_rejected(self):
        # even with the old path-based entry, a real-looking log is refused
        self.write(".precommit-allowlist", "orca:opskit/tests/*\n")
        self.git("add", ".precommit-allowlist")
        self.stage("opskit/tests/fixtures/real_job.log",
                   "\n" + ORCA_BANNER + "\nFINAL SINGLE POINT ENERGY -1076.1\n" + ORCA_END)
        self.assert_rejected("real_job.log")

    def test_marked_synthetic_fixture_passes(self):
        self.stage("opskit/tests/fixtures/fake.log",
                   "# " + FIXTURE_MARKER + " (hand-written, not a real calculation)\n"
                   + ORCA_BANNER + "FINAL SINGLE POINT ENERGY -1.0\n" + ORCA_END)
        self.assert_accepted()

    def test_marker_must_be_on_first_line(self):
        self.stage("opskit/tests/fixtures/late_marker.log",
                   ORCA_BANNER + "# " + FIXTURE_MARKER + "\n" + ORCA_END)
        self.assert_rejected("looks like ORCA output")

    def test_marked_fixture_still_gets_key_token_and_size_checks(self):
        head = FIXTURE_MARKER + "\n" + ORCA_BANNER
        self.stage("fx/key.log", head + PEM_HEADER + "\n")
        self.assert_rejected("private-key block header")
        self.git("rm", "-q", "--cached", "fx/key.log")
        self.stage("fx/token.log", head + GH_TOKEN + "\n")
        self.assert_rejected("access token")
        self.git("rm", "-q", "--cached", "fx/token.log")
        self.stage("fx/run.out", head)
        self.assert_rejected("run.out")
        self.git("rm", "-q", "--cached", "fx/run.out")
        with open(self.root / "fx" / "big.log", "wb") as handle:
            handle.write((head).encode())
            handle.truncate(SIXTY_MB)
        self.git("add", "fx/big.log")
        self.assert_rejected("exceeds limit")

    # --- awkward paths (fail closed) ------------------------------------------
    def test_stage_number_like_names_cannot_bypass(self):
        self.stage("0:key.txt", PEM_HEADER + "\n")
        self.assert_rejected("0:key.txt")
        self.git("rm", "-q", "--cached", "0:key.txt")
        self.stage("1:big.bin", size=SIXTY_MB)
        self.assert_rejected("exceeds limit")

    def test_names_with_space_colon_cjk_and_newline(self):
        names = ["with space.txt", "a:b:c.txt", "结果 数据.txt", "line\nbreak.txt"]
        for name in names:
            self.stage(name, PEM_HEADER + "\n")
        result = self.commit()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stderr.count("REJECT"), len(names), result.stderr)
        for name in names:
            self.assertIn(name, result.stderr)

    def test_glob_like_name_does_not_hit_another_entry(self):
        os.symlink("target", self.root / "a1")
        self.git("add", "a1")
        self.assert_accepted()
        self.stage("a?", PEM_HEADER + "\n")
        self.assert_rejected("a?")

    def test_type_change_symlink_to_file_rejected(self):
        os.symlink("target", self.root / "lnk")
        self.git("add", "lnk")
        self.assert_accepted()
        os.unlink(self.root / "lnk")
        self.stage("lnk", PEM_HEADER + "\n")
        status = self.git("diff", "--cached", "--name-status").stdout
        self.assertTrue(status.startswith("T"), status)
        self.assert_rejected("lnk")

    def test_unreadable_blob_fails_closed(self):
        self.stage("data.txt", "harmless\n")
        sha = self.git("rev-parse", ":data.txt").stdout.strip()
        (self.root / ".git" / "objects" / sha[:2] / sha[2:]).unlink()
        result = self.guard()
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("fail closed", result.stderr)

    # --- allowlist ------------------------------------------------------------
    def test_allowlist_exempts_content_and_name_checks(self):
        self.stage("docs/secrets.md", "Example header: " + PEM_HEADER + "\n")
        self.assert_rejected("docs/secrets.md")
        self.write(".precommit-allowlist", "# documents that discuss the key patterns\n\ndocs/*.md\nfixtures/x.out\n")
        self.git("add", ".precommit-allowlist")
        self.stage("fixtures/x.out", "synthetic log\n")
        result = self.assert_accepted()
        self.assertIn("WARNING .precommit-allowlist is changed", result.stderr)

    def test_unstaged_allowlist_edit_has_no_effect(self):
        self.write(".precommit-allowlist", "*\n")      # working tree only
        self.stage("x.out", "data\n")
        self.assert_rejected("x.out")

    def test_allowlist_does_not_lift_size_limit(self):
        self.write(".precommit-allowlist", "big/*\n")
        self.git("add", ".precommit-allowlist")
        self.stage("big/blob.bin", size=SIXTY_MB)
        self.assert_rejected("exceeds limit")

    def test_deleting_a_flagged_file_is_allowed(self):
        self.stage("old.out", "x\n")
        self.assertEqual(self.commit("legacy", verify=False).returncode, 0)
        self.git("rm", "-q", "old.out")
        self.assert_accepted()

    # --- installer and hook wrapper ---------------------------------------------
    def test_installer_refuses_foreign_hook_without_force(self):
        hook = self.root / ".git" / "hooks" / "pre-commit"
        hook.write_text("#!/bin/sh\necho other\n")
        refused = self.run_cmd(["bash", "tools/install_precommit.sh"])
        self.assertNotEqual(refused.returncode, 0)
        forced = self.run_cmd(["bash", "tools/install_precommit.sh", "--force"])
        self.assertEqual(forced.returncode, 0, forced.stderr)
        self.assertTrue((hook.parent / "pre-commit.bak").exists())
        self.assertIn("precommit_guard.sh", hook.read_text())

    def test_installer_from_subdirectory_installs_into_this_repository(self):
        hook = self.root / ".git" / "hooks" / "pre-commit"
        hook.unlink()
        sub = self.root / "sub" / "deeper"
        sub.mkdir(parents=True)
        result = self.run_cmd(["bash", "../../tools/install_precommit.sh"], cwd=sub)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(hook.is_file())
        self.assertIn(str(hook.resolve()), result.stdout)
        self.assertFalse((self.root / "sub" / ".git").exists())
        self.assertFalse((self.tmp / ".git").exists())

    def test_installer_rejects_core_hooks_path(self):
        self.git("config", "core.hooksPath", ".githooks")
        result = self.run_cmd(["bash", "tools/install_precommit.sh", "--force"])
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("core.hooksPath", result.stderr)

    def test_hook_fails_closed_when_guard_is_missing(self):
        self.git("rm", "-q", "tools/precommit_guard.sh")
        self.stage("ok.py", "x = 1\n")
        result = self.commit()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("missing on this branch", result.stderr)

    # --- range (CI) mode ------------------------------------------------------------
    def commit_unchecked(self, name, content, message):
        self.write(name, content)
        self.git("add", "-f", "--", name)
        self.assertEqual(self.commit(message, verify=False).returncode, 0)
        return self.git("rev-parse", "HEAD").stdout.strip()

    def test_range_clean_passes(self):
        base = self.git("rev-parse", "HEAD").stdout.strip()
        head = self.commit_unchecked("pkg/a.py", "a = 1\n", "clean")
        result = self.guard("--range", f"{base}..{head}")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_range_catches_secret_removed_later_in_history(self):
        base = self.git("rev-parse", "HEAD").stdout.strip()
        self.commit_unchecked("leak.txt", PEM_HEADER + "\n", "oops")
        head = self.commit_unchecked("leak.txt", "removed\n", "remove")
        result = self.guard("--range", f"{base}..{head}")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("leak.txt", result.stderr)
        self.assertIn("private-key block header", result.stderr)

    def test_range_checks_sizes_and_names(self):
        base = self.git("rev-parse", "HEAD").stdout.strip()
        self.write("big.bin", size=SIXTY_MB)
        self.git("add", "big.bin")
        self.assertEqual(self.commit("big", verify=False).returncode, 0)
        head = self.commit_unchecked("calc/run.OUT", "x\n", "out")
        result = self.guard("--range", f"{base}...{head}")
        self.assertEqual(result.returncode, 1)
        self.assertIn("exceeds limit", result.stderr)
        self.assertIn("run.OUT", result.stderr)

    def test_range_uses_head_allowlist_and_warns(self):
        base = self.git("rev-parse", "HEAD").stdout.strip()
        self.commit_unchecked(".precommit-allowlist", "orca:parsers/*\n", "allow")
        head = self.commit_unchecked("parsers/reader.py", "MARK = '" + ORCA_END.strip() + "'\n", "parser")
        result = self.guard("--range", f"{base}..{head}")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("WARNING .precommit-allowlist is changed", result.stderr)

    def test_range_zero_base_scans_whole_head(self):
        head = self.commit_unchecked("deep/x.out", "x\n", "out")
        result = self.guard("--range", f"{ZERO}..{head}")
        self.assertEqual(result.returncode, 1)
        self.assertIn("deep/x.out", result.stderr)

    def test_range_rejects_unmarked_log_and_accepts_marked_one(self):
        base = self.git("rev-parse", "HEAD").stdout.strip()
        self.commit_unchecked(".precommit-allowlist", "orca:opskit/tests/*\n", "allow")
        head = self.commit_unchecked("opskit/tests/fixtures/real.log", ORCA_BANNER + ORCA_END, "real")
        result = self.guard("--range", f"{base}..{head}")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("real.log", result.stderr)
        head = self.commit_unchecked("opskit/tests/fixtures/real.log",
                                     FIXTURE_MARKER + "\n" + ORCA_BANNER + ORCA_END, "mark")
        result = self.guard("--range", f"{head}~1..{head}")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_range_with_bad_revision_fails_closed(self):
        result = self.guard("--range", "nosuchrev..HEAD")
        self.assertEqual(result.returncode, 2)
        self.assertIn("ERROR", result.stderr)


class RepositoryIgnoreRulesTest(unittest.TestCase):
    """The public repository ignores result/state files but no tracked file,
    and the current tree passes its own guard."""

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
                 "cloud-run1.json", "ledger.json", "settlement_2026.json", "profile.json",
                 "budget-policy.json", "evidence_run1/receipt.txt", "m.gbw", "m.densities",
                 "m.uco", "m.uno", "m.qro", ".env"]
        ignored = set(self.check_ignore(paths).stdout.split())
        self.assertEqual(set(paths) - ignored, set())

    def test_no_tracked_file_is_ignored(self):
        tracked = subprocess.run(["git", "ls-files"], cwd=REPO, capture_output=True, text=True).stdout.split("\n")
        result = self.check_ignore([p for p in tracked if p])
        self.assertEqual(result.stdout.strip(), "", "tracked files hidden by .gitignore")

    def test_current_tree_passes_guard(self):
        files = subprocess.run(["git", "ls-files", "-co", "--exclude-standard", "-z"], cwd=REPO,
                               capture_output=True, text=True, check=True).stdout.split("\0")
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            home = tmp / "home"
            home.mkdir()
            dest = tmp / "tree"
            dest.mkdir()
            for name in filter(None, files):
                source = REPO / name
                if not source.is_file():
                    continue      # deleted in the work tree
                target = dest / name
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, target)
            env = git_env(home)
            for argv in (["git", "init", "-q"], ["git", "add", "-A"]):
                subprocess.run(argv, cwd=dest, env=env, check=True, capture_output=True)
            result = subprocess.run(["bash", "tools/precommit_guard.sh"], cwd=dest, env=env,
                                    capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_workflow_is_read_only_and_uses_the_guard(self):
        text = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("contents: read", text)
        self.assertIn("fetch-depth: 0", text)
        self.assertIn("persist-credentials: false", text)
        self.assertIn("tools/precommit_guard.sh --range", text)
        self.assertIn("pull_request", text)
        self.assertIn("push", text)
        self.assertNotIn("secrets.", text)


if __name__ == "__main__":
    unittest.main()
