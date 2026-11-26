"""Check the shipped automation blueprints: valid YAML, consistent inputs, working templates.

Needs PyYAML and Jinja2 (both ship with Home Assistant); skipped if missing.
"""
from __future__ import annotations

import os
import re
import unittest

try:
    import jinja2
    import yaml
except ImportError:  # pragma: no cover
    jinja2 = yaml = None

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
BP = os.path.join(ROOT, "blueprints", "automation", "load_detective")


def _loader():
    class L(yaml.SafeLoader):
        pass

    L.add_constructor("!input", lambda loader, node: {"__input__": loader.construct_scalar(node)})
    return L


def _walk(node):
    if isinstance(node, dict):
        yield node
        for v in node.values():
            yield from _walk(v)
    elif isinstance(node, list):
        for v in node:
            yield from _walk(v)


@unittest.skipIf(yaml is None, "PyYAML/Jinja2 not installed")
class BlueprintTests(unittest.TestCase):
    def load(self, name):
        with open(os.path.join(BP, name)) as f:
            return yaml.load(f, Loader=_loader())

    def test_every_blueprint_is_well_formed(self):
        names = sorted(n for n in os.listdir(BP) if n.endswith(".yaml"))
        self.assertEqual(names, ["appliance_finished.yaml", "oil_low.yaml"])
        for name in names:
            doc = self.load(name)
            bp = doc["blueprint"]
            self.assertEqual(bp["domain"], "automation")
            self.assertTrue(bp["source_url"].endswith(f"load_detective/{name}"))
            declared = set(bp["input"])
            used = {d["__input__"] for d in _walk(doc) if "__input__" in d}
            self.assertEqual(used - declared, set(), f"{name}: undeclared inputs used")
            self.assertEqual(declared - used, set(), f"{name}: inputs declared but never used")
            for key in ("triggers", "actions"):
                self.assertIn(key, doc)
            for inp in bp["input"].values():
                self.assertIn("selector", inp)

    def test_templates_parse(self):
        env = jinja2.Environment()
        for name in os.listdir(BP):
            with open(os.path.join(BP, name)) as f:
                text = f.read()
            for block in re.findall(r"\{[{%].*?[}%]\}", text, flags=re.S):
                env.parse(block)

    def _fires(self, events, appliance="Dryer", min_minutes=0):
        doc = self.load("appliance_finished.yaml")
        tpl = doc["triggers"][0]["value_template"]
        env = jinja2.Environment()
        env.globals["state_attr"] = lambda ent, attr: events
        out = env.from_string(tpl).render(activity="sensor.x", appliance=appliance, min_minutes=min_minutes)
        return out.strip() == "True"

    def test_appliance_finished_trigger_logic(self):
        done = {"appliance": "Dryer", "minutes": 52.0, "kwh": 3.1, "ongoing": False, "start": "x"}
        running = dict(done, ongoing=True)
        other = {"appliance": "Range / cooking", "minutes": 10, "kwh": 1.0, "ongoing": False}
        self.assertTrue(self._fires([done]))
        self.assertFalse(self._fires([running]))
        self.assertFalse(self._fires([]))
        self.assertFalse(self._fires(None))
        self.assertFalse(self._fires([other]))
        self.assertTrue(self._fires([other, done]))
        # the newest event for the appliance decides, not an older finished one
        self.assertFalse(self._fires([done, other, running]))
        self.assertTrue(self._fires([running, done]))
        self.assertFalse(self._fires([done], min_minutes=60))
        self.assertTrue(self._fires([done], min_minutes=30))
        self.assertTrue(self._fires([other], appliance="Range / cooking"))

    def test_appliance_options_match_the_integration(self):
        import importlib.util
        import sys

        path = os.path.join(ROOT, "custom_components", "load_detective", "classifier.py")
        spec = importlib.util.spec_from_file_location("ld_c2", path)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = mod
        spec.loader.exec_module(mod)
        options = self.load("appliance_finished.yaml")["blueprint"]["input"]["appliance"]["selector"]["select"]["options"]
        names = set(mod.LABEL_NAMES.values())
        self.assertLessEqual(set(options), names)
        self.assertNotIn("Always on", options)
        self.assertNotIn("Other", options)


if __name__ == "__main__":
    unittest.main()
