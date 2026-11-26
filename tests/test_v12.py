"""Tests for finding and naming recurring loads (discovery.py)."""
from __future__ import annotations

import importlib
import os
import random
import sys
import types
import unittest

PKG = os.path.join(os.path.dirname(__file__), "..", "custom_components", "load_detective")


def _discovery():
    if "ld_disc" not in sys.modules:
        pkg = types.ModuleType("ld_disc")
        pkg.__path__ = [os.path.abspath(PKG)]
        sys.modules["ld_disc"] = pkg
    return importlib.import_module("ld_disc.discovery")


D = _discovery()
STEP = 30
T0 = 1_700_000_000.0  # a Tuesday, 22:13 UTC


def house(days=7, fridge=True, dishwasher=True, seed=3):
    """Noisy whole-home kW: 0.45 base, a 0.14 kW fridge compressor, a 1.1 kW evening dishwasher."""
    rng = random.Random(seed)
    n = days * 2880
    times = [T0 + i * STEP for i in range(n)]
    v = [0.45 + rng.uniform(-0.05, 0.05) for _ in range(n)]
    if fridge:
        i = rng.randrange(40)
        while i < n:
            on, off = rng.randrange(16, 30) * 2, rng.randrange(24, 50) * 2
            for k in range(i, min(n, i + on)):
                v[k] += 0.14
            i += on + off
    if dishwasher:
        for d in range(days):
            s = d * 2880 + rng.randrange(1500, 1560)
            for k in range(s, min(n, s + 90)):
                v[k] += 1.1
    return times, v


class PulseTests(unittest.TestCase):
    def test_a_clean_pulse_is_found_with_its_size_and_length(self):
        times = [T0 + i * STEP for i in range(200)]
        v = [0.4] * 200
        for k in range(60, 100):
            v[k] += 0.8
        pulses, still_open = D.find_pulses(times, v)
        self.assertEqual(len(pulses), 1)
        start, end, kw = pulses[0]
        self.assertAlmostEqual(kw, 0.8, places=2)
        self.assertAlmostEqual((end - start) / 60, 20, delta=1.0)
        self.assertEqual(still_open, [])

    def test_a_step_up_with_no_step_down_is_left_open(self):
        times = [T0 + i * STEP for i in range(200)]
        v = [0.4] * 120 + [1.2] * 80
        pulses, still_open = D.find_pulses(times, v)
        self.assertEqual(pulses, [])
        self.assertEqual(len(still_open), 1)
        self.assertAlmostEqual(still_open[0][1], 0.8, places=2)

    def test_a_short_blip_is_not_a_pulse(self):
        times = [T0 + i * STEP for i in range(200)]
        v = [0.4] * 200
        for k in range(100, 103):  # 1.5 minutes
            v[k] += 1.0
        self.assertEqual(D.find_pulses(times, v)[0], [])

    def test_nested_loads_are_paired_by_size(self):
        times = [T0 + i * STEP for i in range(400)]
        v = [0.4] * 400
        for k in range(50, 300):
            v[k] += 2.0  # long big load
        for k in range(100, 140):
            v[k] += 0.3  # fridge-like pulse inside it
        pulses, _ = D.find_pulses(times, v)
        sizes = sorted(round(p[2], 1) for p in pulses)
        self.assertEqual(sizes, [0.3, 2.0])

    def test_gaps_in_the_data_do_not_break_it(self):
        times = [T0 + i * STEP for i in range(200)]
        v = [0.4] * 200
        for k in range(60, 100):
            v[k] += 0.8
        for k in (30, 31, 75, 120):
            v[k] = None
        self.assertEqual(len(D.find_pulses(times, v)[0]), 1)


class ClusterTests(unittest.TestCase):
    def test_fridge_and_dishwasher_are_found_in_noisy_week(self):
        times, v = house()
        pulses, _ = D.find_pulses(times, v)
        clusters = D.cluster_pulses(pulses, observed_days=7)
        kinds = {c["watts"] // 100: c for c in clusters}
        fridge = next(c for c in clusters if c["watts"] < 300)
        dish = next(c for c in clusters if c["watts"] > 800)
        self.assertEqual(fridge["kind"], "cycling")
        self.assertAlmostEqual(fridge["watts"], 140, delta=15)
        self.assertAlmostEqual(fridge["minutes"], 22, delta=5)
        self.assertAlmostEqual(fridge["kwh_per_day"], 1.25, delta=0.25)
        self.assertEqual(dish["kind"], "recurring")
        self.assertAlmostEqual(dish["minutes"], 45, delta=3)
        self.assertEqual(len(clusters), 2, kinds)
        self.assertEqual(clusters[0]["kwh_per_day"], max(c["kwh_per_day"] for c in clusters))

    def test_sensor_noise_alone_makes_no_loads(self):
        times, v = house(fridge=False, dishwasher=False)
        pulses, _ = D.find_pulses(times, v)
        self.assertEqual(D.cluster_pulses(pulses, observed_days=7), [])

    def test_one_off_events_are_not_reported(self):
        pulses = [(T0 + i * 86400, T0 + i * 86400 + 1800, 1.5) for i in range(2)]
        self.assertEqual(D.cluster_pulses(pulses, observed_days=2), [])

    def test_named_sizes_are_left_out(self):
        times, v = house()
        pulses, _ = D.find_pulses(times, v)
        clusters = D.cluster_pulses(pulses, named_kw=[0.14], observed_days=7)
        self.assertEqual([c["watts"] // 100 for c in clusters], [11])

    def test_daily_event_at_the_same_hour_is_recurring_not_cycling(self):
        pulses = [(T0 + d * 86400, T0 + d * 86400 + 3000, 0.9) for d in range(6)]
        (c,) = D.cluster_pulses(pulses, observed_days=6)
        self.assertEqual(c["kind"], "recurring")
        self.assertEqual(len(c["typical_hours"]), 1)

    def test_sizes_far_apart_are_separate_loads(self):
        pulses = [(T0 + d * 86400, T0 + d * 86400 + 1800, 0.5) for d in range(5)]
        pulses += [(T0 + d * 86400 + 7200, T0 + d * 86400 + 9000, 1.5) for d in range(5)]
        self.assertEqual(sorted(c["watts"] for c in D.cluster_pulses(pulses, observed_days=5)), [500, 1500])


class FilterAndMergeTests(unittest.TestCase):
    def test_pulses_inside_a_rule_event_or_next_to_a_watched_switch_are_dropped(self):
        pulses = [(1000, 2000, 0.5), (5000, 6000, 0.5), (9000, 9900, 0.5)]
        kept = D.drop_explained(pulses, rule_spans=[(1500, 3000)], change_ts=[9020])
        self.assertEqual(kept, [(5000, 6000, 0.5)])

    def test_merge_skips_duplicates_and_expired_pulses(self):
        now = T0 + 30 * 86400
        old = [(T0, T0 + 600, 0.5), (now - 3600, now - 3000, 0.5)]
        new = [(now - 3600, now - 3000, 0.5), (now - 1800, now - 1200, 0.5)]
        merged = D.merge_pulses(old, new, now)
        self.assertEqual(merged, [(now - 3600, now - 3000, 0.5), (now - 1800, now - 1200, 0.5)])

    def test_merge_is_capped(self):
        now = T0 + 86400
        many = [(T0 + i, T0 + i + 600, 0.5) for i in range(D.MAX_PULSES + 50)]
        self.assertEqual(len(D.merge_pulses([], many, now)), D.MAX_PULSES)


class MatchTests(unittest.TestCase):
    named = [("named:fridge", 0.14, 3600.0), ("named:pump", 0.9, 3600.0)]

    def test_pulses_go_to_the_closest_named_size(self):
        got = D.match_named([(0, 600, 0.15), (700, 900, 0.95), (1000, 1200, 2.0)], [], self.named, 5000)
        self.assertEqual(sorted(got), ["named:fridge", "named:pump"])
        self.assertEqual(got["named:fridge"], [(0, 600, 0.15)])

    def test_an_unfinished_pulse_counts_only_while_it_is_plausible(self):
        now = 100_000.0
        recent = D.match_named([], [(now - 600, 0.14)], self.named, now)
        stale = D.match_named([], [(now - 7200, 0.14)], self.named, now)
        self.assertEqual(recent["named:fridge"], [(now - 600, None, 0.14)])
        self.assertEqual(stale, {})

    def test_open_limit_grows_with_typical_length(self):
        self.assertEqual(D.open_limit_s(5), 30 * 60)
        self.assertEqual(D.open_limit_s(45), 90 * 60)


if __name__ == "__main__":
    unittest.main()
