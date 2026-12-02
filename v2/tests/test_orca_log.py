"""ORCA log parsing: block-wise convergence, DLPNO/CC components, thermochemistry T/P.

Synthetic logs only (workflow-v3, repo_audit B7 / C-vii / B6 / D3). They imitate
the ORCA 6 line formats; real ORCA 6.1 fixtures should be added from the
private repository once they are reviewed for publication.
"""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from chemflow2.worker import read_orca_log, run_task

CYCLE = "\n                     *************************************************\n" \
        "                     *               GEOMETRY OPTIMIZATION CYCLE   {n}  *\n" \
        "                     *************************************************\n"
HURRAY = ("\n                    ***********************HURRAY********************\n"
          "                    ***        THE OPTIMIZATION HAS CONVERGED     ***\n"
          "                    *************************************************\n")
NOT_YET = "The optimization has not yet converged - more geometry cycles are needed\n"
MAX_CYCLES = ("The optimization did not converge but reached the maximum number of\n"
              "optimization cycles.\n")
MAX_CYCLES_ONE_LINE = ("The optimization did not converge but reached the maximum number of "
                       "optimization cycles.\n")
END = "FINAL SINGLE POINT ENERGY      -76.123456789\n" \
      "                             ****ORCA TERMINATED NORMALLY****\n"


def cycles(*numbers):
    return "".join(CYCLE.format(n=n) + NOT_YET for n in numbers)


class ReadOrcaLogTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.log = Path(self.temp.name) / "orca.out"

    def parse(self, text):
        self.log.write_text(text)
        return read_orca_log(self.log)

    # --- convergence -------------------------------------------------------
    def test_earlier_converged_block_cannot_qualify_a_later_failed_block(self):
        text = (cycles(1, 2) + HURRAY            # e.g. constrained/scan optimization
                + cycles(1, 2, 3) + MAX_CYCLES    # new block runs out of cycles
                + END)
        obs = self.parse(text)
        self.assertTrue(obs["normal_termination"])
        self.assertFalse(obs["optimization_converged"])

    def test_lowercase_orca6_message_alone_is_negative(self):
        text = cycles(1) + HURRAY + MAX_CYCLES_ONE_LINE + END
        self.assertFalse(self.parse(text)["optimization_converged"])

    def test_new_block_without_verdict_is_not_converged(self):
        # the log stops inside a new optimization block (no verdict printed)
        self.assertFalse(self.parse(cycles(1) + HURRAY + cycles(1, 2) + END)["optimization_converged"])

    def test_scants_style_log_converges_on_ts_segment(self):
        scan = "".join("\n*** RELAXED SURFACE SCAN STEP %d ***\n" % step + cycles(1, 2) + HURRAY
                       for step in range(1, 4))
        ts = "\n*** Optimizing the TS ***\n" + cycles(1, 2, 3, 4) + HURRAY
        self.assertTrue(self.parse(scan + ts + END)["optimization_converged"])

    def test_scants_style_log_with_failed_ts_segment(self):
        scan = "".join(cycles(1) + HURRAY for _ in range(3))
        ts = cycles(1, 2) + MAX_CYCLES
        self.assertFalse(self.parse(scan + ts + END)["optimization_converged"])

    def test_cycle_ten_does_not_reset(self):
        text = cycles(1) + HURRAY + "GEOMETRY OPTIMIZATION CYCLE  10\n" + END
        self.assertTrue(self.parse(text)["optimization_converged"])

    def test_plain_converged_opt(self):
        self.assertTrue(self.parse(cycles(1, 2, 3) + HURRAY + END)["optimization_converged"])

    def test_echoed_input_cannot_reset_or_qualify(self):
        text = "|  1> # THE OPTIMIZATION HAS CONVERGED\n" + cycles(1) + HURRAY \
               + "|  2> # GEOMETRY OPTIMIZATION CYCLE 1\n" + END
        self.assertTrue(self.parse(text)["optimization_converged"])
        self.assertFalse(self.parse("|  1> THE OPTIMIZATION HAS CONVERGED\n" + END)["optimization_converged"])

    # --- DLPNO / coupled cluster -------------------------------------------
    DLPNO = """
----------------------
COUPLED CLUSTER ENERGY
----------------------

E(0)                                       ...  -1076.100000000
E(CORR)(strong-pairs)                      ...     -3.200000000
E(CORR)(weak-pairs)                        ...     -0.004000000
E(CORR)(corrected)                         ...     -3.205000000
E(TOT)                                     ...  -1079.305000000
Singles Norm <S|S>**1/2                    ...      0.080000000
T1 diagnostic                              ...      0.012000000

Triples Correction (T)                     ...     -0.150000000
Final correlation energy                   ...     -3.355000000
E(CCSD)                                    ...  -1079.305000000
E(CCSD(T))                                 ...  -1079.455000000
"""

    def test_dlpno_components(self):
        obs = self.parse(self.DLPNO + END)
        self.assertEqual(obs["reference_energy_eh"], -1076.1)
        self.assertEqual(obs["ccsd_correlation_eh"], -3.205)
        self.assertEqual(obs["triples_correction_eh"], -0.15)
        self.assertEqual(obs["correlation_energy_eh"], -3.355)
        self.assertEqual(obs["ccsd_energy_eh"], -1079.305)
        self.assertEqual(obs["ccsd_t_energy_eh"], -1079.455)
        self.assertEqual(obs["t1_diagnostic"], 0.012)
        self.assertAlmostEqual(obs["reference_energy_eh"] + obs["correlation_energy_eh"],
                               obs["ccsd_t_energy_eh"], places=9)

    def test_corrected_correlation_wins_regardless_of_order(self):
        text = ("E(0)  ...  -10.0\nE(CORR)(corrected)  ...  -0.30\nE(CORR)  ...  -0.29\n"
                "E(0)  ...  -20.0\nE(CORR)  ...  -0.50\n")
        obs = self.parse(text + END)
        # second block has no corrected value: its plain E(CORR) is the last one
        self.assertEqual(obs["reference_energy_eh"], -20.0)
        self.assertEqual(obs["ccsd_correlation_eh"], -0.50)
        obs = self.parse("E(0)  ...  -10.0\nE(CORR)(corrected)  ...  -0.30\nE(CORR)  ...  -0.29\n" + END)
        self.assertEqual(obs["ccsd_correlation_eh"], -0.30)

    def test_canonical_ccsd_components_last_occurrence(self):
        first = "E(0)  ...  -1.0\nE(CORR)  ...  -0.1\nE(CCSD)  ...  -1.1\n"
        second = "E(0)  ...  -2.0\nE(CORR)  ...  -0.2\nE(CCSD)  ...  -2.2\nE(CCSD(T))  ...  -2.25\n"
        obs = self.parse(first + second + END)
        self.assertEqual((obs["reference_energy_eh"], obs["ccsd_correlation_eh"], obs["ccsd_energy_eh"],
                          obs["ccsd_t_energy_eh"]), (-2.0, -0.2, -2.2, -2.25))
        self.assertNotIn("triples_correction_eh", self.parse(first + END))

    # --- thermochemistry -----------------------------------------------------
    @staticmethod
    def thermo(temperature, pressure, gibbs):
        return (f"\n--------------------------\nTHERMOCHEMISTRY AT {temperature:.2f}K\n"
                "--------------------------\n\n"
                f"Temperature         ...   {temperature:.2f} K\n"
                f"Pressure            ...   {pressure:.2f} atm\n"
                "Total Mass          ...    18.02 AMU\n\n"
                "GIBBS FREE ENERGY\n"
                f"Final Gibbs free energy         ...    {gibbs:.8f} Eh\n")

    def test_gibbs_carries_its_temperature_and_pressure(self):
        obs = self.parse(self.thermo(298.15, 1.0, -76.4) + END)
        self.assertEqual(obs["gibbs_free_energy_eh"], -76.4)
        self.assertEqual(obs["thermochemistry_temperature_K"], 298.15)
        self.assertEqual(obs["thermochemistry_pressure_atm"], 1.0)

    def test_last_gibbs_and_its_own_conditions(self):
        obs = self.parse(self.thermo(298.15, 1.0, -76.4) + self.thermo(323.15, 24.47, -76.5) + END)
        self.assertEqual(obs["gibbs_free_energy_eh"], -76.5)
        self.assertEqual(obs["thermochemistry_temperature_K"], 323.15)
        self.assertEqual(obs["thermochemistry_pressure_atm"], 24.47)

    def test_gibbs_without_conditions_does_not_inherit_stale_values(self):
        text = self.thermo(298.15, 1.0, -76.4) + "THERMOCHEMISTRY AT 350.00K\n" \
            + "Final Gibbs free energy  ...  -76.6 Eh\n" + END
        obs = self.parse(text)
        self.assertEqual(obs["gibbs_free_energy_eh"], -76.6)
        self.assertNotIn("thermochemistry_temperature_K", obs)
        self.assertNotIn("thermochemistry_pressure_atm", obs)


class WorkerConvergenceIntegrationTests(unittest.TestCase):
    """verify_orca is unchanged; it now sees the corrected flag."""

    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.work = root / "attempt"
        self.work.mkdir()
        self.binary = root / "fixture"
        mock_env = patch.dict(os.environ, {"CHEMFLOW_ORCA": str(self.binary)})
        mock_env.start()
        self.addCleanup(mock_env.stop)

    def test_opt_that_ran_out_of_cycles_is_rejected(self):
        log = "Program Version 6.1.0\n" + cycles(1) + HURRAY + cycles(1, 2) + MAX_CYCLES + END
        xyz = "2\n\nH 0 0 0\nH 0 0 0.74\n"
        self.binary.write_text("#!/usr/bin/env python3\nfrom pathlib import Path\n"
                               f"print({log!r})\nPath('job.xyz').write_text({xyz!r})\n")
        self.binary.chmod(0o700)
        (self.work / "job.inp").write_text("! HF def2-SVP Opt\n%maxcore 128\n* xyz 0 1\nH 0 0 0\nH 0 0 1\n*\n")
        task = dict(id="fixture", stage="opt", engine="orca", input="job.inp",
                    outputs=["orca.out", "job.xyz"], resources=dict(cores=1, memory_mb=2048, scratch_mb=0))
        result = run_task(task, self.work)
        self.assertFalse(result["ok"])
        self.assertEqual(result["failure_kind"], "validation")
        self.assertFalse(result["observations"]["optimization_converged"])


if __name__ == "__main__":
    unittest.main()
