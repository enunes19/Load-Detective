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

    def detective(self):
        return self.sensor.LoadDetective(self.hass, self.config, "e1", "Load Detective")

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


if __name__ == "__main__":
    unittest.main()
