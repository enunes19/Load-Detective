"""Integration-style tests of sensor.py and __init__.py against a stand-in Home Assistant."""
from __future__ import annotations

import asyncio
import os
import sys
import time
import types
import unittest

sys.path.insert(0, os.path.dirname(__file__))
import ha_stub  # noqa: E402

PKG = os.path.join(os.path.dirname(__file__), "..", "custom_components", "load_detective")
INSTALLED = ha_stub.install(os.path.abspath(PKG))


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


@unittest.skipIf(INSTALLED is None, "real Home Assistant present; stub tests skipped")
class HarnessTests(unittest.TestCase):
    def setUp(self):
        self.rec, load = INSTALLED
        self.rec.reset()
        ha_stub.Store.DISK.clear()
        self.sensor = load("sensor")
        self.init = load("__init__")
        self.classifier = load("classifier")
        self.hass = ha_stub.Hass()
        self.config = {"source": "sensor.home_load", "devices": ["climate.upstairs", "fan.a"]}

    def detective(self, **extra):
        return self.sensor.LoadDetective(self.hass, {**self.config, **extra}, "e1", "Load Detective")

    def test_learned_wattage_survives_a_restart(self):
        d = self.detective()
        m = d.models["fan.a"]
        for x in (0.040, 0.041, 0.042):
            m.add(x)
        m.until = 5000.0
        d._save()
        d._store.flush()
        d2 = self.detective()
        d2._restore(run(d2._store.async_load()))
        self.assertEqual(d2.models["fan.a"].deltas, m.deltas)
        self.assertEqual(d2.models["fan.a"].until, 5000.0)

    def test_shutdown_saves_before_a_reload(self):
        d = self.detective()
        d.started = True
        d.models["fan.a"].add(0.05)
        run(d.async_shutdown())
        self.assertFalse(d.started)
        self.assertEqual(ha_stub.Store.DISK["load_detective.e1"]["models"]["fan.a"]["deltas"], [0.05])

    def test_shutdown_of_a_never_started_instance_does_not_overwrite_saved_data(self):
        ha_stub.Store.DISK["load_detective.e1"] = {"daily": {}, "models": {"fan.a": {"deltas": [0.05], "until": 1}}}
        d = self.detective()
        run(d.async_shutdown())
        self.assertEqual(ha_stub.Store.DISK["load_detective.e1"]["models"]["fan.a"]["deltas"], [0.05])

    def test_stale_saved_devices_are_dropped(self):
        d = self.detective()
        d._restore({"daily": {}, "models": {"fan.gone": {"deltas": [1], "until": 1}, "fan.a": {"deltas": [0.05], "until": 1}}})
        self.assertNotIn("fan.gone", d.models)
        self.assertEqual(d.models["fan.a"].deltas, [0.05])

    def test_garbage_in_the_store_is_ignored(self):
        d = self.detective()
        for bad in (None, [], "x", {"models": 5}, {"models": {"fan.a": "x"}}):
            d._restore(bad)
        self.assertEqual(d.models["fan.a"].deltas, [])

    def test_rename_moves_learning_to_the_new_name(self):
        d = self.detective()
        d.models["fan.a"].add(0.05)
        d.rename_entity("fan.a", "fan.b")
        self.assertNotIn("fan.a", d.models)
        self.assertEqual(d.models["fan.b"].deltas, [0.05])
        self.assertEqual(d.models["fan.b"].key, "fan.b")

    def test_other_is_hidden_and_learned_devices_is_diagnostic(self):
        s = self.sensor
        d = self.detective()
        other = s.PowerSensor(d, "e1", "Load Detective", s.OTHER, "Other", "mdi:x")
        dryer = s.PowerSensor(d, "e1", "Load Detective", "dryer", "Dryer", "mdi:x")
        self.assertFalse(other._attr_entity_registry_visible_default)
        self.assertNotEqual(getattr(dryer, "_attr_entity_registry_visible_default", True), False)
        self.assertEqual(s.LearnedDevicesSensor._attr_entity_category, "DIAGNOSTIC")

    def test_more_device_types_can_be_watched(self):
        S = ha_stub.State
        mode = self.sensor.device_mode
        self.assertEqual(mode("binary_sensor.mower_charging", S("on")), "on")
        self.assertIsNone(mode("binary_sensor.mower_charging", S("off")))
        self.assertEqual(mode("water_heater.tank", S("electric")), "on")
        self.assertIsNone(mode("water_heater.tank", S("off")))
        self.assertIs(mode("binary_sensor.x", S("unavailable")), self.sensor.IGNORE)

    def test_bulbs_times_watts(self):
        flow = INSTALLED[1]("config_flow")
        parse = flow._text_to_watts
        self.assertEqual(
            parse("light.kitchen: 6 x 9\nlight.hall: 4x7.5\nlight.den: 3*10w\nmedia_player.tv: 110\n# note"),
            {"light.kitchen": 54.0, "light.hall": 30.0, "light.den": 30.0, "media_player.tv": 110.0},
        )
        for bad in ("light.a: x9", "light.a: 6 x", "light.a: 0 x 9", "light.a: -5", "light.a"):
            with self.assertRaises(ValueError, msg=bad):
                parse(bad)

    def _options_flow(self, options):
        cf = INSTALLED[1]("config_flow")
        flow = cf.LoadDetectiveOptionsFlow.__new__(cf.LoadDetectiveOptionsFlow)
        flow.hass = self.hass
        flow.config_entry = ha_stub.Entry({"source": "sensor.home_load"}, options)
        flow._options = dict(options)
        flow.async_show_form = lambda **kw: ("form", kw)
        flow.async_create_entry = lambda **kw: ("create", kw)
        return flow

    def test_wattage_step_picks_a_device_and_fills_a_typical_value(self):
        flow = self._options_flow({"named_loads": {"x": 1}, "watts": {"fan.a": 40.0}})
        kind, kw = run(flow.async_step_wattages(None))
        self.assertEqual(kind, "form")
        self.assertIn("40", kw["description_placeholders"]["current"])
        # a light with no watts: a typical bulb is filled in, nothing saved yet
        kind, kw = run(flow.async_step_wattages({"entity": "light.kitchen", "count": 6, "watts_each": 0}))
        self.assertEqual(kind, "form")
        self.assertIn("LED bulb", kw["description_placeholders"]["note"])
        self.assertNotIn("light.kitchen", flow._options["watts"])
        # submit with the filled-in value: 6 x 9 W, and the flow finishes keeping named loads
        kind, kw = run(flow.async_step_wattages({"entity": "light.kitchen", "count": 6, "watts_each": 9, "remove": ["fan.a"]}))
        self.assertEqual(kind, "create")
        self.assertEqual(kw["data"]["watts"], {"light.kitchen": 54.0})
        self.assertEqual(kw["data"]["named_loads"], {"x": 1})

    def test_wattage_step_needs_watts_when_there_is_no_typical_value(self):
        flow = self._options_flow({})
        kind, kw = run(flow.async_step_wattages({"entity": "switch.pump", "count": 1, "watts_each": 0}))
        self.assertEqual(kind, "form")
        self.assertEqual(kw["errors"], {"watts_each": "watts_needed"})

    def test_wattage_step_add_another_keeps_the_screen_open(self):
        flow = self._options_flow({})
        kind, _ = run(flow.async_step_wattages({"entity": "media_player.tv", "count": 1, "watts_each": 110, "add_another": True}))
        self.assertEqual(kind, "form")
        self.assertEqual(flow._options["watts"], {"media_player.tv": 110.0})

    def test_saving_the_devices_form_keeps_wattages_and_named_loads(self):
        cf = INSTALLED[1]("config_flow")
        existing = {"watts": {"light.a": 9.0}, "named_loads": {"k": {"name": "Pump"}}}
        out = cf._clean_devices({"thresholds": {}, "edit_wattages": True}, existing)
        self.assertEqual(out["watts"], {"light.a": 9.0})
        self.assertEqual(out["named_loads"], {"k": {"name": "Pump"}})
        self.assertNotIn("edit_wattages", out)

    def test_sectioned_form_flattens_and_sorts_devices(self):
        cf = INSTALLED[1]("config_flow")
        form = {
            "hvac": {"devices": ["climate.den"]},
            "air": {"devices": ["fan.purifier", "humidifier.dehu"]},
            "lighting": {"devices": ["light.kitchen"]},
            "media": {"devices": []},
            "other": {"devices": ["switch.plug", "light.kitchen"]},
            "grouping": {"groups": ["light"], "exclude": ["light.kitchen"]},
            "heating": {"boiler_zones": ["climate.den"], "fuel": "oil:gal", "boiler_name": "Boiler"},
            "learning": {"learn_days": 3},
            "thresholds": {},
        }
        out = cf._clean_devices(form)
        self.assertEqual(out["devices"], ["climate.den", "fan.purifier", "humidifier.dehu", "light.kitchen", "switch.plug"])
        self.assertEqual(out["groups"], ["light"])
        self.assertEqual(out["boiler_zones"], ["climate.den"])
        self.assertEqual(out["learn_days"], 3)
        schema = cf._devices_schema(out)  # saved options build the sectioned form again
        self.assertIsNotNone(schema)

    def test_new_devices_get_a_watts_screen_and_known_ones_are_skipped(self):
        flow = self._options_flow({"devices": ["fan.old"], "watts": {"light.known": 9.0}, "named_loads": {"x": 1}})
        flow.config_entry.options["devices"] = ["fan.old"]
        kind, kw = run(flow.async_step_init({
            "air": {"devices": ["fan.old", "fan.new"]},
            "lighting": {"devices": ["light.known", "light.new"]},
            "thresholds": {},
        }))
        self.assertEqual(kind, "form")
        self.assertEqual(kw["step_id"], "new_watts")
        self.assertEqual(sorted(flow._new_devices), ["fan.new", "light.new"])
        labels = flow._new_watts_labels()
        kind, kw = run(flow.async_step_new_watts({k: (40 if v == "fan.new" else 0) for k, v in labels.items()}))
        self.assertEqual(kind, "create")
        self.assertEqual(kw["data"]["watts"], {"light.known": 9.0, "fan.new": 40.0})
        self.assertEqual(kw["data"]["named_loads"], {"x": 1})

    def test_no_new_devices_goes_straight_to_saving(self):
        flow = self._options_flow({"devices": ["fan.old"]})
        kind, kw = run(flow.async_step_init({"air": {"devices": ["fan.old"]}, "thresholds": {}}))
        self.assertEqual(kind, "create")

    def test_form_labels_are_short(self):
        import json
        d = json.load(open(os.path.join(PKG, "translations", "en.json")))
        for part in ("config", "options"):
            step = d[part]["step"]["devices" if part == "config" else "init"]
            for key, label in step["data"].items():
                self.assertLessEqual(len(label), 40, key)
            for sec_key, sec in step["sections"].items():
                if sec_key == "thresholds":
                    continue
                for key, label in sec.get("data", {}).items():
                    self.assertLessEqual(len(label), 40, (sec_key, key))
            for sec_key in ("hvac", "air", "lighting", "media", "other", "grouping", "heating", "learning"):
                self.assertIn(sec_key, step["sections"])
            self.assertIn("new_watts", d[part]["step"])
            self.assertIn("wattages", d[part]["step"])
            self.assertIn("watts_needed", d[part]["error"])

    def test_non_electric_appliances_switch_rules_off_and_hide_their_sensors(self):
        s = self.sensor
        d = self.detective(electric_appliances=["water_heater"])  # dryer is gas
        self.assertFalse(d.settings.dryer_enabled)
        self.assertTrue(d.settings.wh_enabled)
        self.assertEqual(d.disabled_labels, {self.classifier.DRYER})
        dryer = s.PowerSensor(d, "e1", "Load Detective", self.classifier.DRYER, "Dryer", "mdi:x")
        heater = s.PowerSensor(d, "e1", "Load Detective", self.classifier.WATER_HEATER, "Water", "mdi:x")
        self.assertFalse(dryer._attr_entity_registry_visible_default)
        self.assertNotEqual(getattr(heater, "_attr_entity_registry_visible_default", True), False)

    def test_older_installs_keep_both_rules_on(self):
        d = self.detective()
        self.assertTrue(d.settings.dryer_enabled and d.settings.wh_enabled)
        self.assertEqual(d.disabled_labels, set())

    def test_teaching_a_rule_that_is_off_explains_why(self):
        d = self.detective(electric_appliances=[])
        with self.assertRaises(ValueError) as ctx:
            run(d.async_teach("dryer", 90))
        self.assertIn("isn't electric", str(ctx.exception))

    def _fuel_sensors(self, fuel=None, **extra):
        s = self.sensor
        d = self.detective(boiler_zones=["climate.z1"], **({"fuel": fuel} if fuel else {}), **extra)
        ctx = (d, "e1", "Load Detective")
        rate = s.OilSensor(*ctx, "rate", "r")
        used = s.OilSensor(*ctx, "used_since_delivery", "u")
        left = s.OilSensor(*ctx, "remaining", "l")
        for x in (rate, used, left):
            x.async_write_ha_state = lambda: None
        return d, rate, used, left

    def test_oil_in_litres(self):
        d, rate, used, left = self._fuel_sensors("oil:L")
        self.assertEqual(rate._attr_native_unit_of_measurement, "L/h")
        d.oil = {"rate": 1.0, "calibrated_rate": 0.5, "used_since_delivery": 10.0}
        rate._update()
        used._update()
        self.assertAlmostEqual(rate._attr_native_value, 3.785, places=3)
        self.assertAlmostEqual(used._attr_native_value, 37.854, places=3)
        self.assertEqual(used._attr_native_unit_of_measurement, "L")
        self.assertEqual(used._attr_device_class, "VOLUME")

    def test_old_oil_only_setting_still_works(self):
        gallons = self.detective(boiler_zones=["climate.z1"])
        self.assertEqual(gallons.fuel["choice"], "oil:gal")
        old_litres = self.detective(boiler_zones=["climate.z1"], oil_unit="L")
        self.assertEqual(old_litres.fuel["choice"], "oil:L")

    def test_pellets_in_bags_and_gas_in_therms(self):
        d, rate, used, left = self._fuel_sensors("pellets:bag")
        self.assertEqual(rate._attr_native_unit_of_measurement, "bags/h")
        d.oil = {"rate": 2.0, "used_since_delivery": 80.0, "remaining": 120.0}  # pounds inside
        for x in (rate, used, left):
            x._update()
        self.assertAlmostEqual(rate._attr_native_value, 0.05)  # 2 lb/h = 0.05 bags/h
        self.assertAlmostEqual(used._attr_native_value, 2.0)
        self.assertAlmostEqual(left._attr_native_value, 3.0)
        self.assertIsNone(used._attr_device_class)  # bags aren't a Home Assistant weight unit
        _d, _r, kg, _l = self._fuel_sensors("pellets:kg")
        self.assertEqual(kg._attr_device_class, "WEIGHT")
        gas, grate, _u, _l = self._fuel_sensors("gas:ccf")
        self.assertEqual(grate._attr_native_unit_of_measurement, "ccf/h")
        self.assertEqual(gas.fuel["kwh_per_base"], 29.307)

    def test_fuel_energy_content_follows_the_fuel(self):
        flow = INSTALLED[1]("boiler")
        kwh = {k: flow.fuel_spec(f"{k}:{u}")["kwh_per_base"] for k, u in
               (("oil", "gal"), ("propane", "gal"), ("gas", "therm"), ("pellets", "lb"))}
        self.assertEqual(kwh, {"oil": 40.6, "propane": 26.8, "gas": 29.307, "pellets": 2.22})
        self.assertEqual(flow.fuel_spec("pellets:gal")["choice"], "oil:gal")  # mismatched: safe default
        self.assertEqual(flow.fuel_spec("nonsense")["choice"], "oil:gal")

    def test_a_total_saved_in_another_unit_is_converted(self):
        s = self.sensor
        d = self.detective(boiler_zones=["climate.z1"], fuel="oil:L")
        total = s.TotalSensor(d, "e1", "Load Detective", "boiler:oil", "Oil used", "mdi:oil", "L",
                              "VOLUME", fuel=d.fuel)

        async def last():
            return types.SimpleNamespace(native_value=378.5, native_unit_of_measurement="L")

        total.async_get_last_sensor_data = last
        total._d.add_energy_listener = lambda cb: None
        run(total.async_added_to_hass())
        self.assertAlmostEqual(total._total, 100.0, places=1)  # kept as gallons inside
        self.assertAlmostEqual(total._attr_native_value, 378.5, places=1)
        total.async_write_ha_state = lambda: None
        total._add({"boiler:oil": 1.0})
        self.assertAlmostEqual(total._attr_native_value, 382.285, places=2)
        # the same saved total after switching the choice to gallons
        d2 = self.detective(boiler_zones=["climate.z1"], fuel="oil:gal")
        t2 = s.TotalSensor(d2, "e1", "Load Detective", "boiler:oil", "Oil used", "mdi:oil", "gal",
                           "VOLUME", fuel=d2.fuel)
        t2.async_get_last_sensor_data = last
        t2._d.add_energy_listener = lambda cb: None
        run(t2.async_added_to_hass())
        self.assertAlmostEqual(t2._attr_native_value, 100.0, places=1)

    def test_a_pellet_stove_on_a_switch_counts_as_heating(self):
        d = self.detective(boiler_zones=["switch.pellet_stove"])
        self.assertTrue(d.has_boiler)
        d.pending = []
        stove_on = ha_stub.State("on")
        stove_on.last_updated = types.SimpleNamespace(timestamp=lambda: 1000.0)
        d._handle_zone("switch.pellet_stove", stove_on)
        self.assertEqual(d.changes["load_detective.boiler"][-1], (1000.0, "on"))
        stove_off = ha_stub.State("off")
        stove_off.last_updated = types.SimpleNamespace(timestamp=lambda: 5000.0)
        d._handle_zone("switch.pellet_stove", stove_off)
        self.assertEqual(d.changes["load_detective.boiler"][-1], (5000.0, None))

    def test_setup_form_stores_fuel_in_base_units(self):
        flow = INSTALLED[1]("config_flow")
        form = {
            "fuel": "oil:L", "oil_deliveries_text": "2026-11-03: 378.5 L", "tank_gallons": 1135.6,
            "oil_rate": 3.785, "electric_appliances": ["dryer", "bogus"], "thresholds": {},
        }
        stored = flow._clean_devices(form)
        self.assertEqual(stored["fuel"], "oil:L")
        self.assertAlmostEqual(stored["tank_gallons"], 300.0, places=1)
        self.assertAlmostEqual(stored["oil_rate"], 1.0, places=3)
        self.assertAlmostEqual(stored["oil_deliveries"][0][1], 100.0, places=1)
        self.assertEqual(stored["electric_appliances"], ["dryer"])
        self.assertEqual(flow._deliveries_to_text(stored["oil_deliveries"], flow._per_base("oil:L")), "2026-11-03: 378.5")
        pellets = flow._clean_devices({"fuel": "pellets:bag", "oil_deliveries_text": "2026-11-03: 3 bags",
                                       "tank_gallons": 2, "oil_rate": 0.05, "thresholds": {}})
        self.assertAlmostEqual(pellets["oil_deliveries"][0][1], 120.0)  # pounds
        self.assertAlmostEqual(pellets["tank_gallons"], 80.0)
        self.assertAlmostEqual(pellets["oil_rate"], 2.0)
        default = flow._clean_devices({"thresholds": {}})
        self.assertEqual(default["fuel"], "oil:gal")
        self.assertEqual(default["electric_appliances"], ["water_heater", "dryer"])

    def test_negative_source_readings_raise_a_repair_notice(self):
        d = self.detective()
        now = time.time()
        self.hass.states.d["sensor.home_load"] = ha_stub.State("-0.8", unit_of_measurement="kW")
        d.samples.extend((now - (100 - i) * 30, -0.8 if i % 2 else 1.2) for i in range(100))
        d._problem_since["e1_source_negative"] = now - 2000  # it has lasted a while
        d._check_health()
        self.assertIn("e1_source_negative", d.open_issues)
        d.samples.clear()
        d.samples.extend((now - (100 - i) * 30, 1.2) for i in range(100))
        d._check_health()
        self.assertNotIn("e1_source_negative", d.open_issues)

    # --- services and rename listener --------------------------------------------------

    def _setup(self, with_runtime=True):
        entry = ha_stub.Entry(self.config, {"thresholds": {"dryer_min_minutes": 20}})
        self.hass.config_entries.entries.append(entry)
        run(self.init.async_setup(self.hass, {}))
        run(self.init.async_setup_entry(self.hass, entry))
        if with_runtime:
            entry.runtime_data = self.detective()
        return entry

    def _teach(self, **data):
        handler = self.hass.services.handlers[("load_detective", "teach_appliance")]
        return run(handler(types.SimpleNamespace(data={"minutes": 90, **data})))

    def _fake_heater_samples(self, entry, step_kw=6.0):
        now = time.time()
        n = 90 * 2
        entry.runtime_data.samples.extend(
            (now - (n - i) * 30, 0.4 + (step_kw if 60 <= i < 140 else 0.0)) for i in range(n)
        )

    def test_teach_changes_thresholds_and_tells_the_user(self):
        entry = self._setup()
        self._fake_heater_samples(entry)
        result = self._teach(appliance="water_heater")
        self.assertTrue(result["changed"])
        update = self.hass.config_entries.updates[-1]["options"]["thresholds"]
        self.assertIn("wh_min_kw", update)
        self.assertEqual(update["dryer_min_minutes"], 20)  # earlier settings kept
        self.assertEqual(self.rec.notes[-1]["id"], "load_detective_teach")
        self.assertIn("water heater", self.rec.notes[-1]["message"])

    def test_teach_when_already_recognised_changes_nothing(self):
        entry = self._setup()
        self._fake_heater_samples(entry, step_kw=4.4)
        result = self._teach(appliance="water_heater")
        self.assertFalse(result["changed"])
        self.assertEqual(self.hass.config_entries.updates, [])
        self.assertIn("already recognises", result["message"])

    def test_teach_failure_is_a_readable_error(self):
        entry = self._setup()
        now = time.time()
        entry.runtime_data.samples.extend((now - (180 - i) * 30, 0.4) for i in range(180))
        with self.assertRaises(ha_stub.ServiceValidationError):
            self._teach(appliance="dryer")

    def test_teach_needs_a_running_entry(self):
        self._setup(with_runtime=False)
        with self.assertRaises(ha_stub.ServiceValidationError):
            self._teach(appliance="dryer")

    def test_teach_with_two_entries_needs_entry_id(self):
        entry = self._setup()
        other = ha_stub.Entry({"source": "sensor.other"}, entry_id="e2")
        other.runtime_data = self.detective()
        self.hass.config_entries.entries.append(other)
        with self.assertRaises(ha_stub.ServiceValidationError):
            self._teach(appliance="dryer")

    def _rename(self, old, new):
        (_t, listener, event_filter), = self.hass.bus.listeners
        data = {"action": "update", "entity_id": new, "old_entity_id": old}
        self.assertTrue(event_filter(data))
        listener(types.SimpleNamespace(data=data))

    def test_listener_ignores_non_renames(self):
        self._setup()
        (_t, _l, event_filter), = self.hass.bus.listeners
        self.assertFalse(event_filter({"action": "update", "entity_id": "x.y", "changes": {}}))
        self.assertFalse(event_filter({"action": "create", "entity_id": "x.y"}))

    def test_renaming_the_source_updates_setup_and_unique_id(self):
        entry = self._setup()
        self._rename("sensor.home_load", "sensor.house_power")
        self.assertEqual(entry.data["source"], "sensor.house_power")
        self.assertEqual(entry.unique_id, "sensor.house_power")

    def test_renaming_a_watched_device_keeps_what_was_learned(self):
        entry = self._setup()
        entry.runtime_data.models["fan.a"].add(0.05)
        self._rename("fan.a", "fan.b")
        self.assertEqual(entry.data["devices"], ["climate.upstairs", "fan.b"])
        self.assertEqual(entry.runtime_data.models["fan.b"].deltas, [0.05])
        self.assertEqual(entry.unique_id, "sensor.home_load")

    def test_renaming_something_unrelated_does_nothing(self):
        self._setup()
        self._rename("light.x", "light.y")
        self.assertEqual(self.hass.config_entries.updates, [])


def _fridge_house(hours=7, base=0.45, kw=0.14, seed=5):
    """Whole-home samples (ts, kW) every 30 s ending now: noise plus a cycling 0.14 kW motor."""
    import random

    rng = random.Random(seed)
    n = hours * 120
    now = time.time()
    on = [False] * n
    i = 10
    while i < n:
        a, b = rng.randrange(16, 30) * 2, rng.randrange(24, 50) * 2
        for k in range(i, min(n, i + a)):
            on[k] = True
        i += a + b
    return [(now - (n - k) * 30, base + rng.uniform(-0.05, 0.05) + (kw if on[k] else 0.0)) for k in range(n)], on


@unittest.skipIf(INSTALLED is None, "real Home Assistant present; stub tests skipped")
class RecurringLoadTests(unittest.TestCase):
    def setUp(self):
        self.rec, load = INSTALLED
        self.rec.reset()
        ha_stub.Store.DISK.clear()
        self.sensor = load("sensor")
        self.init = load("__init__")
        self.classifier = load("classifier")
        self.hass = ha_stub.Hass()
        self.config = {"source": "sensor.home_load", "devices": ["fan.a"]}

    def detective(self, **extra):
        return self.sensor.LoadDetective(self.hass, {**self.config, **extra}, "e1", "Load Detective")

    def test_a_named_load_is_credited_and_leaves_other(self):
        samples, on = _fridge_house()
        now = samples[-1][0]
        s = self.sensor
        plain = s._run_job(samples, now, self.classifier.Settings(), {}, {}, [], [], None, [])
        named = s._run_job(
            samples, now, self.classifier.Settings(), {}, {}, [], [], None, [("named:fridge", 0.14, 3600.0)]
        )
        times, values, out_plain = plain[0], plain[1], plain[2]
        out_named, dev_power = named[2], named[4]
        self.assertIn("named:fridge", dev_power)
        credited = sum(dev_power["named:fridge"]) * 30 / 3600
        truth = sum(on[-len(times):]) * 0.14 * 30 / 3600
        self.assertAlmostEqual(credited, truth, delta=truth * 0.25)
        # the fridge's energy was sitting in Other (below the burst threshold); it moves out
        other_before = sum(out_plain["other"])
        other_after = sum(out_named["other"])
        self.assertLess(other_after, other_before)

    def test_discovery_finds_the_fridge_but_not_what_the_rules_explain(self):
        samples, _on = _fridge_house(hours=12)
        now = samples[-1][0]
        new = self.sensor._discovery_job(
            samples, samples[0][0], now - 900, now, [], self.classifier.Settings()
        )
        self.assertGreater(len(new), 5)
        self.assertTrue(all(0.08 < kw < 0.22 for _a, _b, kw in new))
        # a watched device switching at the same moment explains the pulse
        starts = [a for a, _b, _k in new]
        none_left = self.sensor._discovery_job(
            samples, samples[0][0], now - 900, now, [t for p in new for t in p[:2]], self.classifier.Settings()
        )
        self.assertEqual(none_left, [])
        self.assertTrue(starts)

    def test_dryer_pulses_are_skipped_but_a_dishwasher_is_kept(self):
        import random

        from test_v11 import _dryer

        rng = random.Random(2)
        n = 8 * 120
        v = _dryer(rng, 5.2, 2.6, 45, n=n, start=300)  # dryer in hour 2.5
        for k in range(700, 790):  # dishwasher-sized load, 45 minutes
            v[k] += 1.1
        now = time.time()
        samples = [(now - (n - k) * 30, x) for k, x in enumerate(v)]
        new = self.sensor._discovery_job(samples, samples[0][0], now - 900, now, [], self.classifier.Settings())
        dryer_start, dryer_end = samples[300][0], samples[300 + 90][0]
        self.assertFalse([p for p in new if p[0] < dryer_end and p[1] > dryer_start])
        self.assertTrue([p for p in new if abs(p[2] - 1.1) < 0.2])

    def test_live_discovery_updates_clusters_and_announces_once(self):
        d = self.detective()
        samples, _on = _fridge_house(hours=12)
        d.samples.extend(samples)
        d.started = True
        now = time.time()
        run(d._async_discover(samples[0][0], now - 900, []))
        # a few hours is not yet "around the clock", so recurring needs days; use a week of pulses
        self.assertGreater(len(d.pulses), 5)
        base = d.pulses[0][0]
        d.pulses = [(a + k * 86400 - 6 * 86400, b + k * 86400 - 6 * 86400, c) for k in range(7) for a, b, c in d.pulses]
        d.discovery_since, d.discovered_until = now - 7 * 86400, now
        d._rebuild_clusters()
        self.assertEqual(len(d.clusters), 1)
        self.assertEqual(d.clusters[0]["kind"], "cycling")
        d._announce(now)
        self.assertEqual(self.rec.notes[-1]["id"], "load_detective_unknown")
        self.assertIn("W", self.rec.notes[-1]["message"])
        count = len(self.rec.notes)
        d._announce(now + 60)
        self.assertEqual(len(self.rec.notes), count)  # not repeated

    def test_pulses_and_progress_survive_a_restart(self):
        d = self.detective()
        d.pulses = [(1000.0, 2000.0, 0.14), (3000.0, 4000.0, 0.15)]
        d.discovered_until, d.discovery_since = 5000.0, 100.0
        d._announced, d._announced_ts = {"cycling:140"}, 77.0
        d._save()
        d._store.flush()
        d2 = self.detective()
        d2._restore(run(d2._store.async_load()))
        self.assertEqual(d2.pulses, d.pulses)
        self.assertEqual((d2.discovered_until, d2.discovery_since), (5000.0, 100.0))
        self.assertEqual((d2._announced, d2._announced_ts), ({"cycling:140"}, 77.0))

    def test_damaged_discovery_data_is_ignored(self):
        d = self.detective()
        d._restore({"discovery": {"pulses": [[1, 2], "x", [5, 3, 0.1], [1, 2, "a"], [1, 9, 0.2]], "until": "x"}})
        self.assertEqual(d.pulses, [(1.0, 9.0, 0.2)])
        self.assertIsNone(d.discovered_until)
        d._restore({"discovery": 5})

    def test_named_loads_come_from_settings_and_bad_entries_are_skipped(self):
        d = self.detective(named_loads=[
            {"name": "Beer fridge", "kw": 0.14, "minutes": 22},
            {"name": "", "kw": 0.2}, {"name": "x", "kw": "a"}, {"kw": 1}, "junk",
            {"name": "beer  fridge", "kw": 0.3},
        ])
        self.assertEqual(list(d.named), ["named:beer_fridge"])
        spec = d.named_specs()[0]
        self.assertEqual((spec[0], spec[1]), ("named:beer_fridge", 0.14))

    def test_named_load_sensors_and_unknown_sensor(self):
        s = self.sensor
        d = self.detective(named_loads=[{"name": "Beer fridge", "kw": 0.14, "minutes": 22}])
        ctx = (d, "e1", "Load Detective")
        power = s.PowerSensor(*ctx, "named:beer_fridge", "Beer fridge", "mdi:flash-outline")
        self.assertEqual(power.entity_id, "sensor.load_detective_beer_fridge_power")
        self.assertEqual(power._attr_name, "Beer fridge power")
        unknown = s.UnknownLoadsSensor(*ctx)
        unknown.async_write_ha_state = lambda: None
        d.clusters = [{"watts": 900, "kw": 0.9}]
        unknown._update()
        self.assertEqual(unknown._attr_native_value, 1)
        self.assertEqual(unknown._attr_extra_state_attributes["named"], [{"name": "Beer fridge", "watts": 140}])

    # --- services ----------------------------------------------------------------------

    def _setup(self, clusters):
        entry = ha_stub.Entry(self.config, {})
        self.hass.config_entries.entries.append(entry)
        run(self.init.async_setup(self.hass, {}))
        entry.runtime_data = self.detective()
        entry.runtime_data.clusters = clusters
        return entry

    def _call(self, service, **data):
        handler = self.hass.services.handlers[("load_detective", service)]
        return run(handler(types.SimpleNamespace(data=data)))

    CLUSTERS = [
        {"watts": 140, "kw": 0.14, "minutes": 22.0, "count": 150, "kind": "cycling"},
        {"watts": 1100, "kw": 1.1, "minutes": 45.0, "count": 7, "kind": "recurring"},
    ]

    def test_naming_a_load_saves_it_with_the_clusters_own_size(self):
        entry = self._setup(self.CLUSTERS)
        result = self._call("name_load", watts=150, name="Beer fridge")
        saved = self.hass.config_entries.updates[-1]["options"]["named_loads"]
        self.assertEqual(saved, [{"name": "Beer fridge", "kw": 0.14, "minutes": 22.0}])
        self.assertEqual(result["watts"], 140)
        self.assertEqual(self.rec.notes[-1]["id"], "load_detective_named")
        # naming a second one keeps the first
        self._call("name_load", watts=1100, name="Dishwasher")
        saved = self.hass.config_entries.updates[-1]["options"]["named_loads"]
        self.assertEqual([x["name"] for x in saved], ["Beer fridge", "Dishwasher"])
        self.assertIs(entry.options["named_loads"], saved)

    def test_naming_errors_are_readable(self):
        self._setup(self.CLUSTERS)
        err = ha_stub.ServiceValidationError
        with self.assertRaises(err) as ctx:
            self._call("name_load", watts=500, name="Mystery")
        self.assertIn("140 W, 1100 W", str(ctx.exception))
        with self.assertRaises(err):
            self._call("name_load", watts=140, name="!!!")
        self._call("name_load", watts=140, name="Beer fridge")
        with self.assertRaises(err):
            self._call("name_load", watts=1100, name="beer  FRIDGE")
        self.assertEqual(len(self.hass.config_entries.updates), 1)

    def test_removing_a_named_load(self):
        self._setup(self.CLUSTERS)
        self._call("name_load", watts=140, name="Beer fridge")
        self._call("remove_named_load", name="beer fridge")
        self.assertEqual(self.hass.config_entries.updates[-1]["options"]["named_loads"], [])
        with self.assertRaises(ha_stub.ServiceValidationError):
            self._call("remove_named_load", name="beer fridge")


if __name__ == "__main__":
    unittest.main()
