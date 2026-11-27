"""Tests for the network and IoT gear section and for sensors that measure their own power."""
from __future__ import annotations

import asyncio
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))
import ha_stub  # noqa: E402

PKG = os.path.join(os.path.dirname(__file__), "..", "custom_components", "load_detective")
INSTALLED = ha_stub.install(os.path.abspath(PKG))


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def steady_house(kw=0.5, now=1_800_000_000.0, hours=7):
    """Whole-home readings every 30 s at a flat load, ending at `now`."""
    start = now - hours * 3600
    n = int((now - start) // 30) + 1
    return [(start + i * 30, kw) for i in range(n)], now


@unittest.skipIf(INSTALLED is None, "real Home Assistant present; stub tests skipped")
class NetworkGearTests(unittest.TestCase):
    def setUp(self):
        self.rec, load = INSTALLED
        self.rec.reset()
        ha_stub.Store.DISK.clear()
        self.sensor = load("sensor")
        self.cf = load("config_flow")
        self.classifier = load("classifier")
        self.hass = ha_stub.Hass()

    def detective(self, **extra):
        config = {"source": "sensor.home_load", "devices": [], **extra}
        return self.sensor.LoadDetective(self.hass, config, "e1", "Load Detective")

    def _options_flow(self, options):
        flow = self.cf.LoadDetectiveOptionsFlow.__new__(self.cf.LoadDetectiveOptionsFlow)
        flow.hass = self.hass
        flow.config_entry = ha_stub.Entry({"source": "sensor.home_load"}, options)
        flow._options = dict(options)
        flow.async_show_form = lambda **kw: ("form", kw)
        flow.async_create_entry = lambda **kw: ("create", kw)
        return flow

    # -- device state ----------------------------------------------------

    def test_always_on_gear_counts_as_on_unless_it_says_it_is_down(self):
        S, mode = ha_stub.State, self.sensor.device_mode
        self.assertEqual(mode("device_tracker.ap", S("home"), True), "on")
        self.assertEqual(mode("binary_sensor.nas_ping", S("on"), True), "on")
        self.assertEqual(mode("sensor.router_uptime", S("123456"), True), "on")
        self.assertIsNone(mode("device_tracker.ap", S("not_home"), True))
        self.assertIsNone(mode("binary_sensor.nas_ping", S("off"), True))
        self.assertIs(mode("device_tracker.ap", S("unavailable"), True), self.sensor.IGNORE)

    def test_ordinary_devices_are_unchanged(self):
        S, mode = ha_stub.State, self.sensor.device_mode
        self.assertIsNone(mode("switch.plug", S("home")))
        self.assertEqual(mode("switch.plug", S("on")), "on")

    # -- setup form ------------------------------------------------------

    def test_form_keeps_network_gear_and_power_sensors_in_their_own_lists(self):
        form = {
            "other": {"devices": ["switch.plug"]},
            "network": {"devices": ["device_tracker.ap_den", "switch.plug", "binary_sensor.nas", "binary_sensor.nas"]},
            "measured": {"devices": ["sensor.ups_power", "sensor.ups_power"]},
            "thresholds": {},
        }
        out = self.cf._clean_devices(form)
        self.assertEqual(out["devices"], ["switch.plug"])
        # a device in another section is not counted twice; repeats collapse
        self.assertEqual(out["network"], ["device_tracker.ap_den", "binary_sensor.nas"])
        self.assertEqual(out["measured"], ["sensor.ups_power"])
        self.assertIsNotNone(self.cf._devices_schema(out))  # saved options build the form again

    def test_removing_everything_from_a_section_clears_it(self):
        existing = {"network": ["device_tracker.ap"], "measured": ["sensor.ups_power"]}
        out = self.cf._clean_devices(
            {"network": {"devices": []}, "measured": {"devices": []}, "thresholds": {}}, existing
        )
        self.assertEqual(out["network"], [])
        self.assertEqual(out["measured"], [])

    def test_new_network_gear_is_asked_for_its_watts(self):
        flow = self._options_flow({"devices": [], "network": [], "watts": {"device_tracker.known": 12.0}})
        flow.config_entry.options["devices"] = []
        kind, kw = run(
            flow.async_step_init(
                {
                    "network": {"devices": ["device_tracker.known", "device_tracker.ap_den", "binary_sensor.nas"]},
                    "measured": {"devices": ["sensor.ups_power"]},
                    "thresholds": {},
                }
            )
        )
        self.assertEqual((kind, kw["step_id"]), ("form", "new_watts"))
        # known watts are skipped; a sensor that measures itself needs none
        self.assertEqual(sorted(flow._new_devices), ["binary_sensor.nas", "device_tracker.ap_den"])
        labels = flow._new_watts_labels()
        kind, kw = run(flow.async_step_new_watts({k: (14 if v == "device_tracker.ap_den" else 0) for k, v in labels.items()}))
        self.assertEqual(kind, "create")
        self.assertEqual(kw["data"]["watts"], {"device_tracker.known": 12.0, "device_tracker.ap_den": 14.0})
        self.assertEqual(kw["data"]["measured"], ["sensor.ups_power"])

    def test_wattage_screen_builds_when_gear_of_another_kind_is_saved(self):
        flow = self._options_flow({"network": ["device_tracker.ap_den", "binary_sensor.nas"]})
        self.assertIsNotNone(flow._wattage_schema({}))

    def test_labels_and_sections_exist_in_the_translations(self):
        with open(os.path.join(PKG, "translations", "en.json"), encoding="utf-8") as f:
            d = json.load(f)
        for part, step in (("config", "devices"), ("options", "init")):
            sections = d[part]["step"][step]["sections"]
            for key in ("network", "measured"):
                self.assertIn(key, sections)
                self.assertLessEqual(len(sections[key]["data"]["devices"]), 40)

    # -- the detective ---------------------------------------------------

    def test_network_gear_is_watched_and_assumed_always_on(self):
        d = self.detective(
            devices=["fan.a"],
            network=["device_tracker.ap_den", "fan.a"],
            watts={"device_tracker.ap_den": 14.0},
        )
        self.assertEqual(d.devices, ["fan.a", "device_tracker.ap_den"])
        self.assertEqual(d.constant, {"device_tracker.ap_den"})  # fan.a is an ordinary watched device
        self.assertAlmostEqual(d.models["device_tracker.ap_den"].kw, 0.014)

    def test_gear_with_known_watts_comes_out_of_always_on(self):
        s = self.sensor
        samples, now = steady_house(0.5)
        start = now - s.BUFFER_S
        settings = self.classifier.Settings()
        before = s._run_job(samples, now, settings, {}, {}, [], [], None)
        gear = {"device_tracker.ap_den": [(start - 3600, None)], "device_tracker.ap_up": [(start - 3600, None)]}
        after = s._run_job(
            samples, now, settings, gear, {"device_tracker.ap_den": 0.014, "device_tracker.ap_up": 0.012}, [], [], None
        )
        self.assertAlmostEqual(before[2]["always_on"][-1], 0.5, places=3)
        self.assertAlmostEqual(after[2]["always_on"][-1], 0.5 - 0.026, places=3)
        self.assertAlmostEqual(after[4]["device_tracker.ap_den"][-1], 0.014)
        # Other did not shrink: always-on gear was never in it
        self.assertAlmostEqual(sum(after[2]["other"]), sum(before[2]["other"]), places=3)

    def test_gear_that_goes_down_stops_being_credited(self):
        s = self.sensor
        samples, now = steady_house(0.5)
        start = now - s.BUFFER_S
        down_at = now - 1800
        ivs = {"device_tracker.ap": [(start - 3600, down_at)]}
        out = s._run_job(samples, now, self.classifier.Settings(), ivs, {"device_tracker.ap": 0.02}, [], [], None)
        series = out[4]["device_tracker.ap"]
        self.assertAlmostEqual(series[0], 0.02)
        self.assertEqual(series[-1], 0.0)

    def test_a_power_sensor_is_used_as_read_and_comes_out_of_always_on(self):
        s = self.sensor
        samples, now = steady_house(0.5)
        start = now - s.BUFFER_S
        # a steady 30 W reading that last changed a couple of hours ago, then 45 W for the last hour
        readings = {"sensor.nas_power": [(start - 7200, 0.030), (now - 3600, 0.045)]}
        out = s._run_job(samples, now, self.classifier.Settings(), {}, {}, [], [], None, (), readings)
        series = out[4]["sensor.nas_power"]
        self.assertAlmostEqual(series[10], 0.030)  # the reading holds even with no new state for hours
        self.assertAlmostEqual(series[-1], 0.045)
        self.assertAlmostEqual(out[2]["always_on"][-1], 0.5 - 0.045, places=3)

    def test_a_power_sensor_never_credits_more_than_the_house_uses(self):
        s = self.sensor
        samples, now = steady_house(0.2)
        readings = {"sensor.big_plug": [(now - s.BUFFER_S - 60, 0.9)]}
        out = s._run_job(samples, now, self.classifier.Settings(), {}, {}, [], [], None, (), readings)
        self.assertLessEqual(out[4]["sensor.big_plug"][-1], 0.2 + 1e-9)

    def test_power_sensor_readings_come_in_with_units_and_unavailable_means_zero(self):
        S, kw = ha_stub.State, self.sensor._measured_kw
        self.assertAlmostEqual(kw(S("0.045", unit_of_measurement="kW")), 0.045)
        self.assertEqual(kw(S("unavailable")), 0.0)
        self.assertIsNone(kw(S("garbage", unit_of_measurement="kW")))
        self.assertIsNone(kw(None))

    def test_live_power_readings_are_recorded_in_order(self):
        d = self.detective(measured=["sensor.nas_power"])
        st = ha_stub.State("0.04", unit_of_measurement="kW")
        import datetime as dt
        st.last_updated = dt.datetime.fromtimestamp(1000.0, tz=dt.timezone.utc)
        d._handle_measured(types_event("sensor.nas_power", st))
        d._handle_measured(types_event("sensor.nas_power", st))  # a repeat is ignored
        self.assertEqual(list(d.measured_samples["sensor.nas_power"]), [(1000.0, 0.040)])

    def test_network_total_adds_up_the_gear(self):
        d = self.detective(network=["device_tracker.a", "device_tracker.b"])
        d.device_now = {"device_tracker.a": 0.014, "device_tracker.b": 0.012, "fan.x": 0.5}
        self.assertAlmostEqual(d.power_for(self.sensor.NETWORK_GROUP), 0.026)

    def test_renaming_gear_follows_into_the_saved_lists(self):
        ren = INSTALLED[1]("renames")
        self.assertIn("network", ren.LIST_OPTIONS)
        self.assertIn("measured", ren.LIST_OPTIONS)


def types_event(entity_id, state):
    class Event:
        data = {"entity_id": entity_id, "new_state": state}

    return Event()


if __name__ == "__main__":
    unittest.main()
