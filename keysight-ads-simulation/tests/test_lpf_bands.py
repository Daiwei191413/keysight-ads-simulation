"""Regression cases for whole-band LPF metrics used in scheme comparisons."""
import math
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from read_lpf_bands import analyze


class LPFMarkers(unittest.TestCase):
    def setUp(self):
        self.f = list(range(10, 101))
        self.s21 = [1.0 if f <= 25 else .01 for f in self.f]
        for f, db in [(26, -2), (27, -4), (40, -40), (41, -22), (42, -52),
                      (43, -52), (44, -46), (45, -21), (60, -35)]:
            self.s21[f - 10] = 10 ** (db / 20)
        self.s11 = [.04] * len(self.f)
        self.s22 = [.09] * len(self.f)

    def read(self, **kw):
        return analyze(self.f, self.s11, self.s21, self.s22, [20, 25], [2], **kw)

    def test_worst_is_interior_not_deepest_notch_or_band_edge(self):
        result = self.read(max_step=1, notch_window=[41, 45])
        self.assertEqual(45, result["harmonics"]["2"]["frequency_mhz"])
        self.assertEqual(11, result["harmonics"]["2"]["points"])
        self.assertAlmostEqual(21, result["harmonics"]["2"]["min_attenuation_db"])
        self.assertEqual([42], [n["frequency_mhz"] for n in result["sampled_local_notches"]])
        self.assertAlmostEqual(26.5, result["absolute_minus_3db"]["frequency_mhz"])
        self.assertNotEqual(result["passband"]["input"], result["passband"]["output"])

    def test_unsampled_band_or_incomplete_frequency_grid(self):
        with self.assertRaisesRegex(ValueError, "Missing sampled band edge"):
            self.read(notch_window=[41.5, 45])
        with self.assertRaisesRegex(ValueError, "exceeds"):
            self.read(max_step=.1)
        self.f[1] = self.f[0]
        with self.assertRaisesRegex(ValueError, "increasing"):
            self.read()

    def test_ideal_zero_and_no_false_notch_at_window_edge(self):
        self.s21[42 - 10] = 0j
        result = self.read(notch_window=[41, 43])
        self.assertEqual(-math.inf, result["sampled_local_notches"][0]["s21_db"])
        self.assertEqual([], self.read(notch_window=[42, 43])["sampled_local_notches"])

    def test_distinguish_unreached_cutoff_from_simulation_failure(self):
        self.s21 = [.99j] * len(self.f)
        self.assertEqual("no_downward_crossing_in_sweep", self.read()["absolute_minus_3db"]["status"])
        self.s21[0] = complex(math.nan, 0)
        with self.assertRaisesRegex(ValueError, "finite"):
            self.read()
