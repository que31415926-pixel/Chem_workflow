# CHANGES — branch `workflow-v3-lessons`

Four changes taken from the code audit (`repo_audit`, items B1, B6, B7, C-vii, C-ix, D3, D5, D6) and the lessons list (`MASTER_lessons`, items A-05, A-08, A-10, G-02, K-13). Each one has tests. Only D5 is a breaking change.

> **Before merging D5:** finish one of the following first, and record it in the PR description.
> 1. Audit the private scripts for `import chemflow` / `from chemflow` / `chemflow2` (read-only grep) and show that no frozen pipeline (for example a frozen analysis pipeline) uses the vendored `equilibrium.py` defaults; **or**
> 2. Pin the ChemFlow commit used by every freeze point in the private `ops/PINS.md` (commit sha plus install method, non-editable).
>
> Otherwise a frozen script that relied on the old defaults would fail on replay, or would silently pick up new behaviour (red-team review M11).

| # | Change | Breaking? |
|---|---|---|
| D6 | Leak guard: `.gitignore` patterns, a pre-commit scanner (fail closed) and its installer, plus a GitHub Actions check on every PR and push | No (new hook and new CI check) |
| D5 | The equilibrium solver no longer has the default H2 standard state or the default borane charge | **Yes**: a recipe without these fields now raises an error |
| D3 | ORCA log parser: convergence is judged per optimization block; the parser now reads DLPNO/CC energy components and the T/P that belong to each Gibbs energy | No: new observation keys; logs whose optimization did not converge are now rejected, as they should have been |
| — | This file | — |

---

## D6 — repository leak guard (repo_audit C-ix, D6; MASTER_lessons G-02, K-13)

**Why.** Unpublished research results were pushed to this public repository once already. A push like that cannot be undone, because the data stays in git history. The old root `.gitignore` did not cover ORCA logs, archives, run receipts, cloud profiles or budget ledgers. `batch fetch` and `cloud_setup` write to any path the user gives, so their output could be swept into a commit by `git add .`. A local hook alone is not enough: it has to be installed by hand in every clone, some clients skip hooks, and `--no-verify` turns it off. So the same scanner also runs in CI.

**What changed.**
- **Root `.gitignore`.** Added `*.out *.tgz values.json chemflow-result.json submission.json cloud-*.json ledger*.json settlement_*.json profile*.json budget-policy*.json evidence*/ *.densities *.uco *.uno *.qro`. `*.gbw` and `.env` were already listed, and the existing rules are kept. The two tracked templates `v2/examples/*.example.json` are let through again with a `!` rule. A check with `git ls-files | git check-ignore --stdin --no-index` finds no tracked file hidden by the new rules.
- **`tools/precommit_guard.sh`** (bash, `set -euo pipefail`, written for macOS bash 3.2).
  - **Hook mode** (no arguments) scans the staged blobs.
  - **`--range BASE..HEAD`** (`...` also works) scans every commit in `merge-base(BASE,HEAD)..HEAD` separately. A file that was added and removed again inside the range, and therefore still sits in history, is caught too. A BASE of 40 zeros scans all of HEAD.
  - Files come from `git diff-index` / `git diff-tree -z --raw --no-renames --diff-filter=ACMRT`, so type changes (T) are included. Blobs are read **by object id**, never as `<rev>:<path>`. A file name such as `0:key.txt` used to be read as "stage 0 of key.txt" and slipped through; that is fixed. Names containing spaces, colons, CJK characters, newlines or glob characters are handled.
  - **Fail closed:** a blob that cannot be read counts as a rejection, and a git or grep error stops the scan with exit status 2.
- **What the guard rejects:**
  - any file over 50 MB (`PRECOMMIT_MAX_BYTES`);
  - `*.out`, `*.gbw` and `*.tgz`, compared case-insensitively (`.OUT` and `.Gbw` are caught);
  - file names containing `ledger`, `settlement`, `budget-policy`, `account-proof` or `cloud.json`;
  - content containing any of the following: a PEM or PGP private-key block header (including `... PRIVATE KEY BLOCK`), a JSON private-key field, a GitHub token (`ghp_` and the other `gh?_` prefixes, `github_pat_`), an AWS `AKIA` key, a Google `AIza` key or a Slack `xox?-` token;
  - **any file with an ORCA output signature** (the program banner or the normal-termination line), whatever its extension. Renaming a log to `.log` or `.txt` no longer gets it through, and neither does putting it in a fixture directory.
  - **Synthetic test logs** are exempt from this one check only when their **first line** contains the marker `SYNTHETIC-ORCA-FIXTURE`. They still get the key, token, name and size checks. The exemption follows content, not path, so a real log copied into `opskit/tests/fixtures/` is still rejected (second-round review C-3).

  All of these patterns are built by joining string pieces, so the script, its tests and this document do not trigger them.
- **`.precommit-allowlist`**: one glob per line (`*` also matches `/`).
  - `<glob>` skips the name, extension and all content checks.
  - `orca:<glob>` skips only the ORCA-signature check. It is meant for parser **source code** (`.py`, README, Dockerfile), which still gets the key and token checks. It never applies to text logs (`*.log *.txt *.out *.dat *.err *.stdout *.stderr`, case-insensitive). A log can be exempted only by the fixture marker.
  - The size limit always applies.
  - The copy that counts is the one being committed: the staged copy in hook mode, HEAD's copy in range mode. An unstaged edit has no effect. Any change to the allowlist prints a WARNING, so reviewers see it.
  - The repository ships entries for `v2/examples/*.example.json` and `orca:` entries for the existing ORCA parser code only: `chemflow/qm.py`, the vendored `qm.py`, `v2/chemflow2/worker.py`, the Dockerfile self-check, `check_toolchain.py`, the test `.py` files, and opskit's `*.py`, README and examples. The path entry for `opskit/tests/*` was removed; the opskit fixture logs carry the marker instead.
- **`tools/install_precommit.sh [--force]`**
  - Works from any subdirectory. It changes to the top level and resolves `git rev-parse --git-path hooks` to an absolute path. Before this fix, running it from a subdirectory installed the hook outside the repository.
  - Stops with an explanation if `core.hooksPath` is set.
  - Without `--force`, it will not overwrite a hook it did not write; with `--force`, it keeps the old hook as `pre-commit.bak`.
  - The installed wrapper runs the guard from the working tree. On a branch that has no guard, it refuses the commit and tells you to use `--no-verify` after checking the staged files by hand.
- **`tools/ci/leak-guard.yml`** (a GitHub Actions workflow, shipped outside `.github/workflows/` because pushing workflow files needs a token with the `workflow` scope). A repository admin enables it by copying it to `.github/workflows/leak-guard.yml` (for example with GitHub's web editor). Once enabled it runs on `pull_request` and `push`.
  - It is read-only (`permissions: contents: read`, `persist-credentials: false`) and uses no secrets.
  - It checks out the full history (`fetch-depth: 0`) and runs `tools/precommit_guard.sh --range base..head`.
  - For a PR, base is the PR's base sha and head is the test merge commit. For a push, base is `before`; for a new branch or a force-push, it falls back to the merge-base with the default branch.
  - **Make this a required check for the default branch** in the repository settings. This takes a repository admin.

**Impact and migration.** No runtime code changed.
- Each clone installs the hook once with `bash tools/install_precommit.sh`.
- Real results belong in `runs/`, in `private/` or in the private results repository.
- For a false positive you have reviewed, add an allowlist entry with a comment (`orca:` if only the ORCA check is wrong and the file is code). For a hand-written ORCA-style test log, put `SYNTHETIC-ORCA-FIXTURE` on its first line. Never put a real ORCA log in this repository; real fixtures belong in the private repository.
- Bootstrapping: the allowlist entries take effect from the commit that contains them. If your clone ran a guard before this change, the first commit of these files may need to include the allowlist itself.
- `git commit --no-verify` skips only the local hook. CI still runs.

**Tests.** `tests/test_precommit_guard.py` (root suite, 42 tests). Each test sets up a temporary git repository, installs the hook and runs real `git commit`s, or runs the guard with `--range`. The tests cover:
- the size limit, the extension check (case-insensitive) and the sensitive file names;
- PEM, PGP, JSON private-key fields and GitHub tokens (`ghp_`, `github_pat_`); a bare token prefix in prose passes;
- ORCA banner and termination-line detection under other extensions;
- the `orca:` allowlist covers code but never `.log`/`.TXT`/`.dat`, and still enforces the key checks;
- the fixture marker: an unmarked realistic log under `opskit/tests/fixtures/` is rejected even with the old path entry; a marked one passes; a marker that is not on the first line does not count; a marked file still gets the key, token, extension and size checks;
- awkward names: `0:key.txt` and a 60 MB `1:big.bin`; names with spaces, colons, CJK characters and newlines; a glob-like name `a?` next to a symlink `a1`;
- a symlink-to-file type change (T);
- an unreadable blob (fail closed);
- the allowlist, including its warning, the fact that an unstaged edit has no effect, and the fact that it never lifts the size limit;
- deleting a flagged file is allowed;
- the installer: a foreign hook, a subdirectory install, `core.hooksPath`;
- the wrapper when the guard is missing;
- range mode: a clean range passes; a secret added and removed inside the range is caught; size and name checks; HEAD's allowlist with its warning; an unmarked log rejected and the marked version accepted; a zero base; a bad revision gives exit status 2;
- the ignore rules; the current tree passes its own guard; the workflow is read-only and calls the guard.

**Not done here (still open from D6).**
- `batch fetch` and `cloud_setup` still accept an output path inside the git work tree without a warning.
- New `.xyz`/`.inp`/`.hess`/`.csv`/`.xlsx` files are not yet limited to whitelisted directories (review S2-10, suggestion 2).
- There is no private list of project-specific forbidden words yet.

---

## D5 — no dangerous defaults in the equilibrium solver (repo_audit B1, S3-b, D5; MASTER_lessons A-05)

File: `v2/vendor/chemflow-v1/chemflow/equilibrium.py`.

**Why.** A missing `deltaG_standard` used to be read silently as `"H2(aq,1M)"`. In the audit's exp2 case (ΔG = 0, H = 1300 bar·L/mol, 323 K), that gives K = 1.0, while the gas-phase convention `"H2(g,1bar)"` gives K = 1/H = 7.69e-4. The two differ by about three orders of magnitude, and the user got no warning. Likewise, a missing `borane_equivalents` was read silently as 1.0.

**What changed.**
- Every reaction must now give `deltaG_standard`. If it is missing, `ValueError` names both allowed values and what they mean:
  - `"H2(g,1bar)"`: ΔG refers to H2 as an ideal gas at 1 bar, with solutes at 1 M. The solver adds RT ln H.
  - `"H2(aq,1M)"`: ΔG refers to dissolved H2 at 1 mol/L and is used as given.
- The output report shows the declared standard state. It no longer fills in a default.
- The recipe must give either `borane_M` or `borane_equivalents`. If it gives neither, `ValueError` explains both fields. Giving both is still an error.

**Impact (breaking).** Any recipe that relied on either default now stops with an error, at plan validation (`runner` calls `solve`) and at run time. No recipe in this repository, including `projects/*/examples`, `v2/examples` and the tests, called the solver, so there were no examples to update. Private recipes and frozen analyses must be updated, or pinned to the old ChemFlow commit. **Do not merge D5 before the import audit or the `ops/PINS.md` pin described at the top of this file is done.**

**Migration.** To keep exactly the old numbers, write the old defaults out explicitly:

```json
{
  "borane_equivalents": 1.0,
  "reactions": [
    {"id": "r1", "arene_M": 0.1, "deltaG_kJ_per_mol": 0.0, "deltaG_standard": "H2(aq,1M)"}
  ]
}
```

Before doing that, check which convention your ΔG actually uses. A ΔG assembled from gas-phase or implicit-solvent thermochemistry, with H2 treated as a gas, needs `"H2(g,1bar)"`.

**Tests.** `v2/tests/test_equilibrium.py` (8 tests) covers:
- a missing standard state, an unknown standard state, a missing borane charge, and both borane fields at once all raise errors;
- at ΔG = 0, H = 1300 bar·L/mol and T = 323 K:
  - K(g, 1 bar) = 1/1300 = 7.692307692307692e-4, and K(aq, 1 M) = 1.0;
  - ΔG(T) under the gas convention is 19.25586816447972 kJ/mol;
  - with no headspace, 0.1 M arene and 1 equivalent of borane, conversion is 0.026986537917351727 (gas convention) and 0.5 (aq convention);
- the old defaults, written out explicitly, give the old numbers;
- sweeps swap `borane_M` and `borane_equivalents` correctly;
- `run_equilibrium` reports the declared standard state.

---

## D3 — ORCA log parsing (repo_audit B6, B7, C-vii, D3; MASTER_lessons A-08, A-10)

File: `v2/chemflow2/worker.py`, function `read_orca_log`. `verify_orca` is unchanged.

**Why.**
- Convergence used to flip line by line on an upper-case marker. A log with an early `THE OPTIMIZATION HAS CONVERGED` (for example from a relaxed-scan step) that ended with ORCA 6's lower-case "The optimization did not converge but reached the maximum number of optimization cycles." was recorded as converged (the audit's exp1).
- DLPNO/CC energy components were not parsed, so the composite and CBS inputs had to be copied by hand.
- The generic `gibbs_free_energy_eh` did not record which temperature and pressure it belonged to.

**What changed.**
- (a) Convergence is now judged per optimization block. These events are matched case-insensitively and tolerate extra whitespace, and the last one wins:
  - `GEOMETRY OPTIMIZATION CYCLE 1` sets the state to False (a new block starts; cycle 10 and later do not count);
  - `THE OPTIMIZATION HAS CONVERGED` sets it to True;
  - any `did not converge` or `has not converged` sets it to False. This matching is broad on purpose: a false "not converged" is rejected and can be inspected, while a false "converged" would be accepted silently. One consequence: in an opt or ts task, any later line containing "did not converge", even after the HURRAY banner (for example a CP-SCF warning in an Opt+Freq job), makes the task fail. Check this on a real Opt+Freq log.

  For ScanTS logs, the TS segment starts a new block. The result is therefore True only if the TS segment itself converged.
- (b) New observation keys hold the last occurrence of each value:

  | Key | Log line |
  |---|---|
  | `reference_energy_eh` | `E(0)` |
  | `ccsd_correlation_eh` | `E(CORR)(corrected)`; plain `E(CORR)` is used only when no corrected value appears in the same block |
  | `triples_correction_eh` | `Triples Correction (T)` |
  | `correlation_energy_eh` | `Final correlation energy` |
  | `ccsd_energy_eh` | `E(CCSD)` |
  | `ccsd_t_energy_eh` | `E(CCSD(T))` |
- (c) Inside each `THERMOCHEMISTRY AT` block the parser reads `Temperature ... K` and `Pressure ... atm`, in the same line style as `pathway.read_thermochemistry`. Each `gibbs_free_energy_eh` now comes with `thermochemistry_temperature_K` and `thermochemistry_pressure_atm` from its own block. If its block has no T/P, these keys are left out rather than carried over from an earlier block.

  The existing check of the registered T/P (`thermochemistry_condition` in `pathway.py`) is unchanged.

**Impact.** Values that existing users already received do not change. One thing does: opt and ts tasks whose last optimization block did not converge are now rejected with `failure_kind = validation`, as intended. Nothing else checks the set of observation keys, so the new keys are additive.

**Tests.** `v2/tests/test_orca_log.py` (15 tests) covers:
- the audit's counterexample: an upper-case CONVERGED, then a new CYCLE 1, then the lower-case "did not converge", gives False;
- a ScanTS-style log (several converged scan steps, then a converged TS segment) gives True; the same log with a failed TS segment gives False;
- cycle 10 does not reset the state, and echoed input lines are ignored;
- every DLPNO field is parsed from a synthetic block, the corrected correlation energy takes precedence, and the last occurrence wins;
- the thermochemistry T/P is read, multiple blocks are handled, and a Gibbs energy does not inherit T/P from an earlier block;
- an end-to-end `run_task` on an opt log that ran out of cycles is rejected.

**Still open.** All fixtures are synthetic. Real ORCA 6.1 logs (an opt that hit the cycle limit, ScanTS, closed- and open-shell DLPNO-CCSD(T)) should be added from the private repository after review. Things to confirm on those logs:
- the exact wording ORCA 6.1 prints at the cycle limit;
- whether ScanTS prints a full banner at every scan step;
- the pressure unit ORCA 6.1 prints;
- the open-shell DLPNO labels.

PNO settings, strong/weak pair energies and a T1 gate are not parsed or applied yet.
