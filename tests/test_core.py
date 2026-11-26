"""Tests that run without Home Assistant installed:  python3 -m unittest discover tests

They cover the pure-Python parts (classifier, naming, threshold handling, the
backtest tool) and guard the files Home Assistant reads (translations).
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
PKG = os.path.join(ROOT, "custom_components", "load_detective")


def _load(name):
    spec = importlib.util.spec_from_file_location(f"ld_{name}", os.path.join(PKG, f"{name}.py"))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


C = _load("classifier")
N = _load("naming")


class NamingTests(unittest.TestCase):
    def test_labels_get_the_integration_prefix(self):
        self.assertEqual(N.object_id("Load Detective", "dryer", "power"), "load_detective_dryer_power")
        self.assertEqual(N.object_id("Load Detective", "other", "energy"), "load_detective_other_energy")

    def test_watched_devices_groups_and_boiler(self):
        self.assertEqual(
            N.object_id("Load Detective", "climate.home|cooling", "power"),
            "load_detective_climate_home_cooling_power",
        )
        self.assertEqual(N.object_id("Load Detective", "group:light", "energy"), "load_detective_group_light_energy")
        # the boiler's internal id already starts with the domain: no doubled prefix
        self.assertEqual(N.object_id("Load Detective", "load_detective.boiler", "power"), "load_detective_boiler_power")
        self.assertEqual(N.object_id("Load Detective", "boiler:oil_kwh"), "load_detective_boiler_oil_kwh")

    def test_custom_and_odd_titles(self):
        self.assertEqual(N.object_id("Home Load!", "dryer", "power"), "home_load_dryer_power")
        self.assertEqual(N.object_id("Maison é", "dryer", "power"), "maison_e_dryer_power")
        self.assertEqual(N.object_id("日本", "dryer", "power"), "load_detective_dryer_power")


class ThresholdTests(unittest.TestCase):
    def test_defaults_are_inside_their_own_ranges(self):
        d = C.Settings()
        for key, (low, high, _step, _unit) in C.THRESHOLD_SPECS.items():
            self.assertTrue(low <= getattr(d, key) <= high, key)
        self.assertIsNone(C.validate_overrides({}))

    def test_only_changed_known_values_are_kept(self):
        got = C.clean_overrides({"wh_min_kw": 3.6, "dryer_min_minutes": 30, "bogus": 1, "burst_on_kw": "x"})
        self.assertEqual(got, {"dryer_min_minutes": 30.0})

    def test_hours_stay_integers(self):
        s = C.settings_from_overrides({"morning_start_hour": 6.0})
        self.assertEqual(s.morning_start_hour, 6)
        self.assertIsInstance(s.morning_start_hour, int)

    def test_contradictions_are_rejected(self):
        self.assertEqual(C.validate_overrides({"wh_min_kw": 6.0}), "invalid_thresholds")
        self.assertEqual(C.validate_overrides({"coffee_max_minutes": 25}), "invalid_thresholds")
        self.assertEqual(C.validate_overrides({"morning_start_hour": 11}), "invalid_thresholds")
        self.assertEqual(C.validate_overrides({"dryer_min_minutes": 500}), "invalid_thresholds")
        self.assertIsNone(C.validate_overrides({"wh_min_kw": 4.0, "morning_start_hour": 6}))


class GridTests(unittest.TestCase):
    def test_grid_round_trip(self):
        samples = [(1000.0, 0.5), (1100.0, 1.5)]
        g = C.grid_payload(samples, 1000.0, 1200.0)
        self.assertEqual(g["step_seconds"], C.STEP_S)
        self.assertEqual(g["start_ts"], 990)
        self.assertEqual(g["kw"][0], None)  # before the first reading
        self.assertEqual(g["kw"][1], 0.5)
        self.assertIn(1.5, g["kw"])


class TranslationTests(unittest.TestCase):
    def setUp(self):
        with open(os.path.join(PKG, "translations", "en.json")) as f:
            self.t = json.load(f)

    def test_every_threshold_has_a_label_with_the_right_default(self):
        d = C.Settings()
        for where in (self.t["config"]["step"]["devices"], self.t["options"]["step"]["init"]):
            labels = where["sections"]["thresholds"]["data"]
            self.assertEqual(set(labels), set(C.THRESHOLD_SPECS))
            for key, text in labels.items():
                m = re.search(r"default ([0-9.]+)", text)
                self.assertIsNotNone(m, key)
                self.assertAlmostEqual(float(m.group(1)), float(getattr(d, key)), msg=key)

    def test_error_and_issue_strings_exist(self):
        for errors in (self.t["config"]["error"], self.t["options"]["error"]):
            self.assertIn("invalid_thresholds", errors)
        with open(os.path.join(PKG, "sensor.py")) as f:
            src = f.read()
        used = set(re.findall(r'_set_issue\(\s*f?"([a-z_]+)', src))
        self.assertTrue(used)
        self.assertLessEqual(used, set(self.t["issues"]))
        for name in used:
            for part in ("title", "description"):
                self.assertTrue(self.t["issues"][name][part])

    def test_issue_placeholders_match_what_the_code_passes(self):
        # the unit placeholder is only used by the bad-unit notice
        self.assertIn("{unit}", self.t["issues"]["source_bad_unit"]["description"])
        for name, doc in self.t["issues"].items():
            self.assertIn("{entity}", doc["description"], name)


class DashboardTests(unittest.TestCase):
    """The shipped dashboard may only use entity IDs the integration really creates."""

    def _expected_ids(self):
        ids = {"activity", "learned_devices"}
        for label in C.LABELS:
            ids |= {N.object_id("Load Detective", label, "power"), N.object_id("Load Detective", label, "energy")}
        ids |= {
            N.object_id("Load Detective", "load_detective.boiler", "power"),
            N.object_id("Load Detective", "load_detective.boiler", "energy"),
            N.object_id("Load Detective", "boiler:hours"),
            N.object_id("Load Detective", "boiler:oil"),
            N.object_id("Load Detective", "boiler:oil_kwh"),
        }
        for field in ("used_since_delivery", "rate", "remaining"):
            ids.add(N.object_id("Load Detective", f"boiler_oil_{field}"))
        ids |= {N.object_id("Load Detective", "activity"), N.object_id("Load Detective", "learned_devices"), N.object_id("Load Detective", "unknown_loads")}
        return {f"sensor.{i}" for i in ids}

    def test_entity_ids_exist(self):
        for name in ("load-detective.yaml", "load-detective-boiler.yaml"):
            with open(os.path.join(ROOT, "dashboards", name)) as f:
                lines = [ln for ln in f if not ln.lstrip().startswith("#")]
            used = set(re.findall(r"sensor\.[a-z0-9_]+", "".join(lines)))
            self.assertTrue(used, name)
            self.assertEqual(used - self._expected_ids(), set(), name)

    def test_main_dashboard_needs_no_boiler(self):
        with open(os.path.join(ROOT, "dashboards", "load-detective.yaml")) as f:
            text = "".join(ln for ln in f if not ln.lstrip().startswith("#"))
        self.assertNotIn("sensor.load_detective_boiler", text)

    def test_parses_and_has_the_four_views(self):
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML not installed")
        for name, views in (
            ("load-detective.yaml", ["Now", "Trends", "Devices"]),
            ("load-detective-boiler.yaml", ["Heating"]),
        ):
            with open(os.path.join(ROOT, "dashboards", name)) as f:
                doc = yaml.safe_load(f)
            self.assertEqual([v["title"] for v in doc["views"]], views, name)


class BacktestTests(unittest.TestCase):
    """Run tools/backtest.py on a synthetic day with one clear water heater run."""

    def _diagnostics(self, extra=None):
        n = 2880  # 24 h at 30 s
        kw = [0.4] * n
        for i in range(1000, 1060):  # a 30-minute +4.4 kW step
            kw[i] = 4.8
        d = {
            "timezone": "UTC",
            "thresholds_changed": {},
            "source_history": {"start_ts": 1_700_000_000, "step_seconds": 30, "kw": kw},
        }
        d.update(extra or {})
        return d

    def _run(self, doc, *args):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "diag.json")
            with open(path, "w") as f:
                json.dump(doc, f)
            return subprocess.run(
                [sys.executable, "-I", os.path.join(ROOT, "tools", "backtest.py"), path, "--events", *args],
                capture_output=True, text=True,
            )

    def test_detects_the_water_heater_by_default(self):
        r = self._run(self._diagnostics())
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Thresholds: defaults", r.stdout)
        self.assertIn("Water heater element", r.stdout)

    def test_set_changes_the_result(self):
        r = self._run(self._diagnostics(), "--set", "wh_min_kw=4.6", "--set", "wh_max_kw=6")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("wh_min_kw=4.6", r.stdout)
        self.assertNotIn("Water heater element", r.stdout.split("Events", 1)[1])

    def test_thresholds_from_the_file_are_applied(self):
        r = self._run(self._diagnostics({"thresholds_changed": {"wh_min_kw": 4.6, "wh_max_kw": 6.0}}))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("wh_min_kw=4.6", r.stdout)

    def test_bad_input_is_explained(self):
        r = self._run(self._diagnostics(), "--set", "nope=1")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("expected name=value", r.stderr)
        r = self._run(self._diagnostics(), "--set", "wh_min_kw=9")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("contradict", r.stderr)


if __name__ == "__main__":
    unittest.main()
