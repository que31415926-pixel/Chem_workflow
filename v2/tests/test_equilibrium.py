"""Regression tests for the vendored v1 equilibrium module (workflow-v3, D5).

The former silent defaults deltaG_standard="H2(aq,1M)" and
borane_equivalents=1.0 were removed (repo_audit B1, S3-b; MASTER_lessons A-05):
a missing field must now raise, and the two H2 standard-state conventions must
give K values that differ by exactly the Henry volatility H.
"""

import copy
import importlib.util
import json
import math
from pathlib import Path
import tempfile
import unittest

VENDOR_EQUILIBRIUM = (
    Path(__file__).resolve().parents[1] / "vendor" / "chemflow-v1" / "chemflow" / "equilibrium.py"
)
_spec = importlib.util.spec_from_file_location("chemflow_v1_equilibrium", VENDOR_EQUILIBRIUM)
equilibrium = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(equilibrium)

# audit exp2: dG = 0, H = 1300 bar L/mol, T = 323 K
T_K = 323.0
H_BAR_L = 1300.0
K_GAS_1BAR = 1.0 / H_BAR_L  # 7.692307692307692e-04, exp(-RT ln H / RT)
K_AQ_1M = 1.0
DG_GAS_AT_T = 19.25586816447972  # kJ/mol: 0 + R T ln H with R = 8.31446261815324 J/mol/K
# One reaction, no headspace (gamma = 1), arene = borane = 0.1 M:
# x^2 = K (a - x)^2  ->  conversion = sqrt(K) / (1 + sqrt(K))
CONVERSION_GAS = 0.026986537917351727
CONVERSION_AQ = 0.5


def recipe(standard="H2(g,1bar)", **borane):
    reaction = {"id": "r1", "arene_M": 0.1, "deltaG_kJ_per_mol": 0.0}
    if standard is not None:
        reaction["deltaG_standard"] = standard
    out = {
        "temperature_K": T_K,
        "liquid_volume_L": 1.0,
        "headspace_volume_L": 0.0,
        "henry": {"value_bar_L_per_mol": H_BAR_L, "source": "audit exp2"},
        "reactions": [reaction],
        "data_status": "illustrative regression",
    }
    out.update(borane if borane else {"borane_equivalents": 1.0})
    return out


class EquilibriumDefaultsTest(unittest.TestCase):
    def test_missing_standard_state_is_an_error(self):
        with self.assertRaises(ValueError) as caught:
            equilibrium.solve(recipe(standard=None))
        message = str(caught.exception)
        self.assertIn("r1.deltaG_standard is required", message)
        self.assertIn("H2(g,1bar)", message)
        self.assertIn("H2(aq,1M)", message)
        self.assertIn("1 bar", message)
        self.assertIn("1 mol/L", message)

    def test_unknown_standard_state_is_an_error(self):
        with self.assertRaisesRegex(ValueError, "must be one of"):
            equilibrium.solve(recipe(standard="H2(g,1atm)"))

    def test_missing_borane_charge_is_an_error(self):
        bare = recipe()
        del bare["borane_equivalents"]
        with self.assertRaises(ValueError) as caught:
            equilibrium.solve(bare)
        self.assertIn("borane_M", str(caught.exception))
        self.assertIn("borane_equivalents", str(caught.exception))

    def test_both_borane_fields_still_rejected(self):
        with self.assertRaisesRegex(ValueError, "not both"):
            equilibrium.solve(recipe(borane_M=0.1, borane_equivalents=1.0))

    def test_k_for_both_conventions(self):
        gas = equilibrium.solve(recipe("H2(g,1bar)"))["reactions"][0]
        aq = equilibrium.solve(recipe("H2(aq,1M)"))["reactions"][0]
        self.assertAlmostEqual(gas["K"] / K_GAS_1BAR, 1.0, places=12)
        self.assertAlmostEqual(aq["K"], K_AQ_1M, places=15)
        self.assertAlmostEqual(aq["K"] / gas["K"], H_BAR_L, places=8)
        self.assertAlmostEqual(gas["deltaG_kJ_per_mol_at_T"], DG_GAS_AT_T, places=10)
        self.assertEqual(aq["deltaG_kJ_per_mol_at_T"], 0.0)
        self.assertEqual(gas["deltaG_standard"], "H2(g,1bar)")
        self.assertEqual(aq["deltaG_standard"], "H2(aq,1M)")
        self.assertAlmostEqual(gas["conversion"], CONVERSION_GAS, places=12)
        self.assertAlmostEqual(aq["conversion"], CONVERSION_AQ, places=12)

    def test_explicit_fields_reproduce_former_default_behaviour(self):
        # what used to be the silent default, now written out
        explicit = equilibrium.solve(recipe("H2(aq,1M)", borane_equivalents=1.0))
        as_molarity = equilibrium.solve(recipe("H2(aq,1M)", borane_M=0.1))
        self.assertAlmostEqual(explicit["total_conversion"], CONVERSION_AQ, places=12)
        self.assertAlmostEqual(as_molarity["total_conversion"], explicit["total_conversion"], places=12)
        self.assertEqual(explicit["borane_equivalents"], 1.0)

    def test_sweep_swaps_borane_field(self):
        base = recipe("H2(g,1bar)", borane_M=0.1)
        base["sweeps"] = {"borane_equivalents": [0.5, 1.0]}
        rows = equilibrium.sweep(copy.deepcopy(base))
        self.assertEqual(len(rows), 2)
        self.assertAlmostEqual(rows[1]["total_conversion"], CONVERSION_GAS, places=12)

    def test_run_equilibrium_reports_declared_standard(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "recipe.json"
            path.write_text(json.dumps(recipe("H2(g,1bar)")), encoding="utf-8")
            summary = equilibrium.run_equilibrium(path, Path(tmp) / "out")
            written = json.loads((Path(tmp) / "out" / "summary.json").read_text(encoding="utf-8"))
        self.assertEqual(written["summary"]["reactions"][0]["deltaG_standard"], "H2(g,1bar)")
        self.assertTrue(math.isclose(summary["reactions"][0]["K"], K_GAS_1BAR, rel_tol=1e-12))


if __name__ == "__main__":
    unittest.main()
