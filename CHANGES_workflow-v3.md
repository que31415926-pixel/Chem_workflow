# CHANGES — branch `workflow-v3-lessons`

Four changes taken from the code audit (`repo_audit`, items B1, B6, B7, C-vii, C-ix, D3, D5, D6) and the lessons list (`MASTER_lessons`, items A-05, A-08, A-10, G-02, K-13). Each one has tests. Only D5 is a breaking change.

| # | Change | Breaking? |
|---|---|---|
| D6 | Leak guard for the repository: `.gitignore` patterns, a pre-commit scanner and its installer | No (new opt-in hook) |
| D5 | The equilibrium solver no longer has the default H2 standard state or the default borane charge | **Yes**: a recipe without these fields now raises an error |
| D3 | ORCA log parser: convergence is judged per optimization block; the parser now reads DLPNO/CC energy components and the T/P that belong to each Gibbs energy | No: new observation keys; logs whose optimization did not converge are now rejected, as they should have been |
| — | This file | — |

---

## D6 — repository leak guard (repo_audit C-ix, D6; MASTER_lessons G-02, K-13)

**Why.** Unpublished K3 results were pushed to this public repository once already. A push like that cannot be undone, because the data stays in git history. The old root `.gitignore` did not cover ORCA logs, archives, run receipts, cloud profiles or budget ledgers. `batch fetch` and `cloud_setup` write to any path the user gives, so their output could be swept into a commit by `git add .`.

**What changed.**
- Root `.gitignore`: added `*.out *.tgz values.json chemflow-result.json submission.json cloud-*.json ledger*.json settlement_*.json profile*.json budget-policy*.json evidence*/ *.densities *.uco *.uno *.qro`. `*.gbw` was already listed, and the existing rules are kept. The two tracked templates `v2/examples/*.example.json` are let through again with a `!` rule. A check with `git ls-files | git check-ignore --stdin --no-index` finds no tracked file hidden by the new rules.
- `tools/precommit_guard.sh` (bash, `set -euo pipefail`, written for macOS bash 3.2) scans the **staged** blobs and rejects:
  - any file over 50 MB (set `PRECOMMIT_MAX_BYTES` to change the limit);
  - `*.out`, `*.gbw` and `*.tgz` files;
  - file names containing `ledger`, `settlement`, `budget-policy`, `account-proof` or `cloud.json`;
  - content with a PEM private-key header or a JSON private-key field.

  The script builds its own regexes by joining string pieces, so committing the script itself does not trigger it.
- `.precommit-allowlist` holds reviewed false positives, one path or glob per line, with `#` for comments. An entry skips the name, extension and content checks. The size limit still applies. The repository ships one entry, for `v2/examples/*.example.json`.
- `tools/install_precommit.sh [--force]` installs a small `.git/hooks/pre-commit` wrapper that runs the guard from the working tree. Later edits to the guard therefore take effect without reinstalling. Without `--force`, the installer will not overwrite a hook it did not write; with `--force`, it keeps the old hook as `pre-commit.bak`. It stops with an error if `core.hooksPath` is set.

**Impact and migration.** No runtime code changed. Each clone has to install the hook once:

```bash
bash tools/install_precommit.sh
```

Real results belong in `runs/`, in `private/` or in the private results repository. If a file you have reviewed is wrongly flagged, add it to `.precommit-allowlist` and explain why in a comment. `git commit --no-verify` skips the hook. Use it only after checking that nothing private is staged.

**Tests.** `tests/test_precommit_guard.py` (root suite, 14 tests). Each test sets up a temporary git repository, installs the hook and runs real `git commit`s. The tests check that:
- a 60 MB file is rejected, and an allowlist entry does not lift the size limit;
- `x.out`, `*.gbw` and `*.tgz` files are rejected;
- every sensitive file name in the list is rejected;
- a PEM header or a JSON private-key field in the content is rejected;
- the allowlist works;
- an ordinary `.py` file passes, and deleting a flagged file is allowed;
- the installer refuses to replace a foreign hook unless `--force` is given;
- in this checkout, every new pattern is ignored and no tracked file is ignored.

**Not done here (still open from D6).** `batch fetch` and `cloud_setup` still accept an output path inside the git work tree without a warning.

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

**Impact (breaking).** Any recipe that relied on either default now stops with an error, at plan validation (`runner` calls `solve`) and at run time. No recipe in this repository, including `projects/*/examples`, `v2/examples` and the tests, called the solver, so there were no examples to update. Private recipes and frozen analyses must be updated, or pinned to the old ChemFlow commit (see the red-team review, item M11, on pinning the version before D5 is merged).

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
  - any `did not converge` or `has not converged` sets it to False. This matching is broad on purpose: a false "not converged" is rejected and can be inspected, while a false "converged" would be accepted silently.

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
