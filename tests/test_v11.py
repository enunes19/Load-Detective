"""Tests for the pure-Python parts added in 1.1: saved learning, setup suggestions, renames, teaching."""
from __future__ import annotations

import importlib
import json
import os
import random
import sys
import types
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
PKG = os.path.join(ROOT, "custom_components", "load_detective")


def pkg_module(name):
    """Import custom_components/load_detective/<name>.py (it may use relative imports)."""
    if "ld_pure" not in sys.modules:
        pkg = types.ModuleType("ld_pure")
        pkg.__path__ = [PKG]
        sys.modules["ld_pure"] = pkg
    return importlib.import_module(f"ld_pure.{name}")


C = pkg_module("classifier")
L = pkg_module("learning")
R = pkg_module("renames")
S = pkg_module("suggest")


class SavedLearningTests(unittest.TestCase):
    def test_record_round_trip(self):
        m = L.DeviceModel("fan.a")
        for d in (0.11, 0.12, 0.13):
            m.add(d)
        m.until = 1234.5
        rec = json.loads(json.dumps(m.to_record()))
        n = L.DeviceModel("fan.a")
        n.load_record(rec)
        self.assertEqual(n.deltas, m.deltas)
        self.assertEqual(n.until, 1234.5)
        self.assertEqual(n.summary()["status"], m.summary()["status"])

    def test_damaged_records_are_ignored(self):
        for bad in (None, "x", {"deltas": ["a"]}, {"deltas": [1], "until": "never"}, 5):
            m = L.DeviceModel("fan.a")
            m.load_record(bad)
            self.assertEqual((m.deltas, m.until), ([], 0.0))

    def test_only_the_newest_measurements_are_kept(self):
        m = L.DeviceModel("fan.a")
        m.load_record({"deltas": list(range(500)), "until": 1})
        self.assertEqual(len(m.deltas), L.MAX_DELTAS)
        self.assertEqual(m.deltas[-1], 499.0)

    def _house(self, switches=6):
        """A fan using 2 kW that switches on and off every 30 minutes."""
        step = L.STEP_S
        t0 = 1_000_000.0
        n = 2 * 3600 // step + 120
        times = [t0 + i * step for i in range(n)]
        values = [0.5] * n
        transitions = []
        for k in range(switches):
            on = t0 + 600 + k * 1200
            off = on + 600
            transitions += [L.Transition(on, "fan.a", True), L.Transition(off, "fan.a", False)]
            for i, t in enumerate(times):
                if on <= t < off:
                    values[i] = 2.5
        return times, values, transitions

    def test_relearning_after_a_restart_does_not_count_twice(self):
        times, values, transitions = self._house()
        models = {"fan.a": L.DeviceModel("fan.a")}
        first = L.learn(times, values, transitions, models)
        self.assertGreater(first, 4)
        saved = json.loads(json.dumps(models["fan.a"].to_record()))
        self.assertAlmostEqual(models["fan.a"].estimate()[0], 2.0, places=1)

        # restart: restore what was saved, then learn from the same history again
        models2 = {"fan.a": L.DeviceModel("fan.a")}
        models2["fan.a"].load_record(saved)
        again = L.learn(times, values, transitions, models2)
        self.assertEqual(again, 0)
        self.assertEqual(models2["fan.a"].n, models["fan.a"].n)

    def test_only_newer_switches_are_added_after_a_restart(self):
        times, values, transitions = self._house(switches=6)
        older, newer = transitions[:6], transitions[6:]
        models = {"fan.a": L.DeviceModel("fan.a")}
        L.learn(times, values, older, models)
        n_before = models["fan.a"].n
        models["fan.a"].load_record(json.loads(json.dumps(models["fan.a"].to_record())))
        added = L.learn(times, values, transitions, models)  # old + new history together
        self.assertEqual(models["fan.a"].n, n_before + added)
        self.assertGreater(added, 0)

    def test_unmeasurable_switches_are_not_retried(self):
        times, values, _ = self._house()
        models = {"fan.a": L.DeviceModel("fan.a")}
        t = L.Transition(times[-1] + 10, "fan.a", True)  # after the data ends: can't be measured
        self.assertEqual(L.learn(times, values, [t], models), 0)
        self.assertEqual(models["fan.a"].until, t.ts)


class SetupSuggestionTests(unittest.TestCase):
    CANDIDATES = [
        ("sensor.home_energy_gateway_load_power", "Home Energy Gateway Load power", "W", "5400"),
        ("sensor.home_energy_gateway_solar_power", "Home Energy Gateway Solar power", "W", "6200"),
        ("sensor.home_energy_gateway_battery_power", "Home Energy Gateway Battery power", "W", "-800"),
        ("sensor.home_energy_gateway_site_power", "Home Energy Gateway Site power", "W", "200"),
        ("sensor.dryer_plug_power", "Dryer plug power", "W", "0"),
        ("sensor.broken_total_power", "Broken total power", "W", "unavailable"),
    ]

    def test_picks_the_whole_home_sensor(self):
        self.assertEqual(S.best_power_sensor(self.CANDIDATES), "sensor.home_energy_gateway_load_power")

    def test_unusable_sensors_are_left_out(self):
        ranked = S.rank_power_sensors(self.CANDIDATES)
        self.assertNotIn("sensor.broken_total_power", ranked)
        self.assertEqual(ranked[0], "sensor.home_energy_gateway_load_power")

    def test_no_guess_when_nothing_looks_like_a_whole_home_sensor(self):
        only_parts = [
            ("sensor.gateway_solar_power", "Gateway Solar power", "W", "6200"),
            ("sensor.gateway_battery_power", "Gateway Battery power", "W", "-800"),
            ("sensor.gateway_site_power", "Gateway Site power", "W", "200"),
        ]
        self.assertIsNone(S.best_power_sensor(only_parts))
        self.assertIsNone(S.best_power_sensor([]))

    def test_kilowatt_sensors_rank_by_real_size(self):
        both = [("sensor.house_a_usage", "House A usage", "kW", "0.9"), ("sensor.house_b_usage", "House B usage", "W", "5000")]
        self.assertEqual(S.rank_power_sensors(both)[0], "sensor.house_b_usage")

    def test_source_problems(self):
        self.assertIsNone(S.source_problem("1200", "W"))
        self.assertIsNone(S.source_problem("1.2", "kW"))
        self.assertEqual(S.source_problem(None, "W"), "source_unavailable")
        self.assertEqual(S.source_problem("unavailable", "W"), "source_unavailable")
        self.assertEqual(S.source_problem("12", "Wh"), "source_bad_unit")

    def test_suggested_devices(self):
        found = [
            ("climate.upstairs", {"hvac_action": "idle"}),
            ("climate.old_thermostat", {}),
            ("climate.basement", {"hvac_action": None}),
            ("humidifier.dehumidifier", {}),
            ("climate.den", {"hvac_action": "heating"}),
        ]
        self.assertEqual(S.suggest_devices(found), ["climate.den", "climate.upstairs", "humidifier.dehumidifier"])


class DifferentHomesTests(unittest.TestCase):
    def test_a_net_grid_sensor_is_refused(self):
        self.assertEqual(S.source_problem("-1200", "W"), "source_negative")
        self.assertIsNone(S.source_problem("0", "W"))
        self.assertIsNone(S.source_problem("0.0", "kW"))

    def test_a_negative_sensor_is_never_suggested(self):
        cands = [
            ("sensor.grid_power", "Grid power", "W", "-900"),
            ("sensor.house_load_power", "House load power", "W", "800"),
        ]
        self.assertEqual(S.rank_power_sensors(cands), ["sensor.house_load_power"])

    def _gas_house(self, rng):
        """A dryer with an electric 5 kW heater and a water heater step: used to test the switches."""
        return _dryer(rng, 5.2, 2.6, 45), _heater(rng, 4.4, 40)

    def test_rules_can_be_switched_off_for_gas_appliances(self):
        import dataclasses

        rng = random.Random(11)
        dryer_run, heater_run = self._gas_house(rng)
        hours = [12] * 240
        for values, label, flag in (
            (dryer_run, C.DRYER, "dryer_enabled"),
            (heater_run, C.WATER_HEATER, "wh_enabled"),
        ):
            on = C.Settings()
            off = dataclasses.replace(on, **{flag: False})
            _o, events = C.classify(values, hours, on)
            self.assertIn(label, [e["label"] for e in events], label)
            _o, events = C.classify(values, hours, off)
            self.assertNotIn(label, [e["label"] for e in events], label)

    def test_switching_one_rule_off_leaves_the_other_working(self):
        import dataclasses

        rng = random.Random(12)
        dryer_run, heater_run = self._gas_house(rng)
        hours = [12] * 240
        s = dataclasses.replace(C.Settings(), dryer_enabled=False)
        _o, events = C.classify(heater_run, hours, s)
        self.assertIn(C.WATER_HEATER, [e["label"] for e in events])

    def test_oil_amounts_in_litres(self):
        B = pkg_module("boiler")
        per = B.LITRES_PER_GALLON
        got = B.parse_deliveries("2026-11-03: 540 L\n2026-10-01: 378.5 litres\n# note\n2026-09-01: 100", per)
        gallons = [round(g, 2) for _d, g in got]
        self.assertEqual(gallons, [round(100 / per, 2), round(378.5 / per, 2), round(540 / per, 2)])
        # gallons still work the old way
        self.assertEqual(B.parse_deliveries("2026-11-03: 142.5 gal")[0][1], 142.5)
        with self.assertRaises(ValueError):
            B.parse_deliveries("2026-11-03: -5 L", per)


class FuelTests(unittest.TestCase):
    B = pkg_module("boiler")

    def test_every_fuel_unit_parses_and_converts(self):
        B = self.B
        cases = {
            "pellets:bag": ("2026-11-03: 3 bags", 120.0),
            "pellets:kg": ("2026-11-03: 100 kg", 220.46),
            "pellets:lb": ("2026-11-03: 200 lbs", 200.0),
            "gas:therm": ("2026-11-03: 55 therms", 55.0),
            "gas:ccf": ("2026-11-03: 100 ccf", 103.7),
            "gas:m3": ("2026-11-03: 100 m3", 36.6),
            "propane:gal": ("2026-11-03: 120 gal", 120.0),
            "propane:L": ("2026-11-03: 454 L", 119.9),
        }
        for choice, (text, base) in cases.items():
            got = B.parse_deliveries(text, B.fuel_spec(choice)["per_base"])[0][1]
            self.assertAlmostEqual(got, base, delta=base * 0.01, msg=choice)

    def test_a_switch_that_is_on_counts_like_a_thermostat_that_is_heating(self):
        B = self.B
        changes = B.merge_zones({"switch.stove": [(100, "on"), (200, None)], "climate.z": [(150, "heating"), (300, "idle")]})
        self.assertEqual(changes, [(100, "on"), (300, None)])

    def test_unit_factors_cover_all_units(self):
        factors = self.B.all_unit_factors()
        for unit in ("gal", "L", "therm", "ccf", "m\u00b3", "lb", "kg", "bags"):
            self.assertIn(unit, factors)


class WattageHelperTests(unittest.TestCase):
    def test_typical_values_by_device_type(self):
        self.assertEqual(S.typical_watts("light.kitchen")[0], 9.0)
        self.assertEqual(S.typical_watts("media_player.tv")[0], 100.0)
        self.assertIsNone(S.typical_watts("switch.pump"))

    def test_add_multiplies_and_modes_only_for_climate(self):
        w = S.add_wattage({}, "light.kitchen", 6, 9)
        self.assertEqual(w, {"light.kitchen": 54.0})
        w = S.add_wattage(w, "climate.den", 1, 800, "cooling")
        self.assertEqual(w["climate.den|cooling"], 800.0)
        w = S.add_wattage(w, "light.hall", 1, 5, "cooling")
        self.assertIn("light.hall", w)
        for bad in ((0, 9), (2, 0), (2, -1)):
            with self.assertRaises(ValueError):
                S.add_wattage({}, "light.a", *bad)

    def test_describe(self):
        self.assertEqual(S.describe_watts({}), "Nothing added yet.")
        self.assertIn("Kitchen: 54 W", S.describe_watts({"light.k": 54.0}, {"light.k": "Kitchen"}))


class RenameTests(unittest.TestCase):
    DATA = {"source": "sensor.home_load"}
    OPTIONS = {
        "devices": ["climate.upstairs", "fan.a"],
        "boiler_zones": ["climate.zone1", "climate.zone2"],
        "exclude": ["light.hall"],
        "watts": {"fan.a": 40, "climate.upstairs|cooling": 3000, "light.hall": 9, "boiler": 120},
        "thresholds": {"dryer_min_minutes": 20},
    }

    def test_source_rename(self):
        data, options, changed = R.rename_in_config(self.DATA, self.OPTIONS, "sensor.home_load", "sensor.house_power")
        self.assertTrue(changed)
        self.assertEqual(data["source"], "sensor.house_power")
        self.assertEqual(options, self.OPTIONS)

    def test_device_zone_exclude_and_watts_follow(self):
        data, options, changed = R.rename_in_config(self.DATA, self.OPTIONS, "climate.upstairs", "climate.second_floor")
        self.assertTrue(changed)
        self.assertEqual(options["devices"], ["climate.second_floor", "fan.a"])
        self.assertEqual(options["watts"]["climate.second_floor|cooling"], 3000)
        self.assertNotIn("climate.upstairs|cooling", options["watts"])
        _d, options, _c = R.rename_in_config(self.DATA, self.OPTIONS, "climate.zone2", "climate.zone_b")
        self.assertEqual(options["boiler_zones"], ["climate.zone1", "climate.zone_b"])
        _d, options, _c = R.rename_in_config(self.DATA, self.OPTIONS, "light.hall", "light.corridor")
        self.assertEqual(options["exclude"], ["light.corridor"])
        self.assertEqual(options["watts"]["light.corridor"], 9)

    def test_unrelated_rename_changes_nothing_and_inputs_are_untouched(self):
        before = json.dumps([self.DATA, self.OPTIONS], sort_keys=True)
        _d, _o, changed = R.rename_in_config(self.DATA, self.OPTIONS, "sensor.other", "sensor.other2")
        self.assertFalse(changed)
        R.rename_in_config(self.DATA, self.OPTIONS, "fan.a", "fan.b")
        self.assertEqual(json.dumps([self.DATA, self.OPTIONS], sort_keys=True), before)

    def test_similar_prefix_is_not_renamed(self):
        _d, options, changed = R.rename_in_config(self.DATA, {"watts": {"fan.ab": 1}}, "fan.a", "fan.z")
        self.assertFalse(changed)
        self.assertEqual(options["watts"], {"fan.ab": 1})

    def test_model_keys(self):
        keys = ["climate.upstairs|heating", "climate.upstairs|cooling", "fan.a", "load_detective.boiler"]
        self.assertEqual(
            R.rename_model_keys(keys, "climate.upstairs", "climate.x"),
            {"climate.upstairs|heating": "climate.x|heating", "climate.upstairs|cooling": "climate.x|cooling"},
        )


def _noise(rng):
    return rng.uniform(-0.03, 0.03)


def _dryer(rng, hi, lo, minutes, n=240, start=30):
    v = [0.4 + _noise(rng) for _ in range(n)]
    i, end = start, start + minutes * 2
    while i < end:
        length = rng.choice([2, 3, 4])
        for k in range(i, min(i + length, end)):
            v[k] = 0.4 + (hi if (k // 2) % 2 == 0 else lo) + _noise(rng)
        i += length + rng.choice([1, 2])
    return v


def _heater(rng, step, minutes, n=240, start=60):
    v = [0.4 + _noise(rng) for _ in range(n)]
    for k in range(start, start + minutes * 2):
        v[k] += step
    return v


class TeachTests(unittest.TestCase):
    HOURS = [12] * 240

    def setUp(self):
        self.rng = random.Random(7)

    def test_a_6kw_water_heater_is_learned(self):
        v = _heater(self.rng, 6.0, 40)
        self.assertFalse(C.detects(C.WATER_HEATER, v, self.HOURS, {}))
        t = C.teach_thresholds("water_heater", v)
        self.assertAlmostEqual(t["found"]["step_kw"], 6.0, delta=0.15)
        self.assertIsNone(C.validate_overrides(t["overrides"]))
        self.assertTrue(C.detects(C.WATER_HEATER, v, self.HOURS, t["overrides"]))

    def test_a_small_dryer_is_learned(self):
        v = _dryer(self.rng, 3.0, 1.5, 40)
        self.assertFalse(C.detects(C.DRYER, v, self.HOURS, {}))
        t = C.teach_thresholds("dryer", v)
        self.assertIsNone(C.validate_overrides(t["overrides"]))
        self.assertTrue(C.detects(C.DRYER, v, self.HOURS, t["overrides"]))

    def test_dryer_thresholds_only_ever_loosen(self):
        d = C.Settings()
        t = C.teach_thresholds("dryer", _dryer(self.rng, 5.2, 2.6, 45))
        o = t["overrides"]
        self.assertLessEqual(o["dryer_edge_kw"], d.dryer_edge_kw)
        self.assertLessEqual(o["dryer_min_peak_kw"], d.dryer_min_peak_kw)
        self.assertLessEqual(o["dryer_min_minutes"], d.dryer_min_minutes)

    def test_taught_values_stay_inside_the_setup_screen_ranges(self):
        for v, appliance in ((_heater(self.rng, 6.0, 40), "water_heater"), (_dryer(self.rng, 3.0, 1.5, 40), "dryer")):
            for key, value in C.teach_thresholds(appliance, v)["overrides"].items():
                low, high = C.THRESHOLD_SPECS[key][:2]
                self.assertTrue(low <= value <= high, key)

    def test_helpful_errors(self):
        quiet = [0.4 + _noise(self.rng) for _ in range(240)]
        cases = [
            ("dryer", quiet, "swings"),
            ("water_heater", quiet, "steady jump"),
            ("water_heater", _heater(self.rng, 4.4, 3), "only 3 minutes"),
            ("dryer", _heater(self.rng, 4.4, 30), "swings"),
            ("water_heater", _dryer(self.rng, 5.2, 2.6, 40), "steady"),
            ("dryer", [0.4] * 5, "enough"),
            ("toaster", quiet, "only be taught"),
        ]
        for appliance, values, words in cases:
            with self.assertRaises(ValueError, msg=appliance) as ctx:
                C.teach_thresholds(appliance, values)
            self.assertIn(words, str(ctx.exception), appliance)

    def test_gaps_in_the_data_are_tolerated(self):
        v = _dryer(self.rng, 3.0, 1.5, 40)
        for i in (50, 51, 90, 91, 92):
            v[i] = None
        t = C.teach_thresholds("dryer", v)
        self.assertTrue(C.detects(C.DRYER, [x if x is not None else 0.4 for x in v], self.HOURS, t["overrides"]))


class ServiceFilesTests(unittest.TestCase):
    def test_service_is_described_everywhere_it_is_used(self):
        with open(os.path.join(PKG, "translations", "en.json")) as f:
            t = json.load(f)
        with open(os.path.join(PKG, "services.yaml")) as f:
            yaml_text = f.read()
        for service in ("teach_appliance", "name_load", "remove_named_load"):
            self.assertIn(service, t["services"])
            self.assertIn(f"\n{service}:" if service != "teach_appliance" else "teach_appliance:", yaml_text)
            for field in t["services"][service]["fields"]:
                self.assertIn(f"    {field}:", yaml_text)
        for key in C.TEACHABLE:
            self.assertIn(f"value: {key}", yaml_text)
        for err in ("source_unavailable", "source_bad_unit"):
            self.assertIn(err, t["config"]["error"])


if __name__ == "__main__":
    unittest.main()
