"""A stand-in for Home Assistant, so the integration's own code can be tested without it.

It fakes just enough of Home Assistant to import and run sensor.py and __init__.py:
states, a storage file, a service registry, the issue registry and notifications.
It is not a replacement for trying the integration in a real Home Assistant.

install() returns None (and the tests skip) if a real Home Assistant is present.
"""
from __future__ import annotations

import copy
import importlib.util
import json
import sys
import types

PKG_DIR = None  # set by install()


class Meta(type):
    def __new__(mcs, name, bases, ns, **kwargs):  # allow class Flow(Base, domain=...)
        return super().__new__(mcs, name, bases, ns)

    def __init__(cls, name, bases, ns, **kwargs):
        super().__init__(name, bases, ns)

    def __getattr__(cls, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return name  # enum-like: SensorDeviceClass.POWER -> "POWER"


class Anything(metaclass=Meta):
    def __init__(self, *args, **kwargs):
        self.args, self.kwargs = args, kwargs

    def __class_getitem__(cls, item):
        return cls


class StubModule(types.ModuleType):
    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        if name == "callback":
            def callback(f):
                f._hass_callback = True  # what Home Assistant's is_callback() looks for
                return f

            return callback
        if name[0].isupper() or name.isupper():
            cls = Meta(name, (Anything,), {})
            setattr(self, name, cls)
            return cls
        fn = lambda *a, **k: None  # noqa: E731
        setattr(self, name, fn)
        return fn


class ServiceValidationError(Exception):
    pass


class Store:
    """In-memory 'disk' shared by every Store; data goes through JSON like the real one."""

    DISK: dict = {}

    def __init__(self, hass, version, key):
        self.key = key
        self._pending = None

    async def async_load(self):
        data = Store.DISK.get(self.key)
        return copy.deepcopy(data) if data is not None else None

    async def async_save(self, data):
        Store.DISK[self.key] = json.loads(json.dumps(data))

    def async_delay_save(self, func, delay=0):
        self._pending = func

    def flush(self):
        """What Home Assistant does when it shuts down."""
        if self._pending:
            Store.DISK[self.key] = json.loads(json.dumps(self._pending()))
            self._pending = None


class State:
    def __init__(self, state, **attributes):
        self.state, self.attributes = state, attributes
        self.entity_id = None
        self.last_updated = None


class States:
    def __init__(self):
        self.d: dict[str, State] = {}

    def get(self, entity_id):
        return self.d.get(entity_id)

    def async_all(self, domain=None):
        return [s for e, s in self.d.items() if domain is None or e.startswith(domain + ".")]

    def async_entity_ids(self, domain=None):
        return [e for e in self.d if domain is None or e.startswith(domain + ".")]


class Services:
    def __init__(self):
        self.handlers = {}

    def async_register(self, domain, name, handler, schema=None, supports_response=None):
        self.handlers[(domain, name)] = handler


class Entry:
    def __init__(self, data, options=None, entry_id="e1"):
        self.data, self.options, self.entry_id = dict(data), dict(options or {}), entry_id
        self.unique_id = data.get("source")
        self.title = "Load Detective"
        self.runtime_data = None
        self.unload = []

    def add_update_listener(self, fn):
        return lambda: None

    def async_on_unload(self, fn):
        self.unload.append(fn)


class ConfigEntries:
    def __init__(self):
        self.entries = []
        self.updates = []

    def async_entries(self, domain=None):
        return list(self.entries)

    def async_update_entry(self, entry, **kwargs):
        self.updates.append(kwargs)
        for key in ("data", "options", "unique_id"):
            if key in kwargs:
                setattr(entry, key, kwargs[key])

    async def async_forward_entry_setups(self, entry, platforms):
        return None


class Bus:
    def __init__(self):
        self.listeners = []

    def async_listen(self, event_type, listener, event_filter=None):
        if event_filter is not None and not getattr(event_filter, "_hass_callback", False):
            raise RuntimeError(f"Event filter {event_filter} is not a callback")  # as real Home Assistant does
        self.listeners.append((event_type, listener, event_filter))
        return lambda: None


class Hass:
    def __init__(self):
        self.states = States()
        self.services = Services()
        self.config_entries = ConfigEntries()
        self.bus = Bus()
        self.tasks = []

    async def async_add_executor_job(self, fn, *args):
        return fn(*args)

    def async_create_task(self, coro):
        self.tasks.append(coro)
        return coro


class Recorder:
    """What the fake issue registry and notifications saw."""

    def __init__(self):
        self.created, self.deleted, self.notes = [], [], []

    def reset(self):
        self.created.clear()
        self.deleted.clear()
        self.notes.clear()


def install(package_dir):
    """Install the stubs; returns (recorder, load) or None when real Home Assistant exists."""
    global PKG_DIR
    try:
        import homeassistant  # noqa: F401
        if not isinstance(sys.modules["homeassistant"], StubModule):
            return None
    except ImportError:
        pass
    PKG_DIR = package_dir
    rec = Recorder()

    def mod(name, **attrs):
        m = StubModule(name)
        m.__path__ = []
        for k, v in attrs.items():
            setattr(m, k, v)
        sys.modules[name] = m
        return m

    for name in [
        "homeassistant", "homeassistant.components", "homeassistant.components.recorder",
        "homeassistant.components.sensor", "homeassistant.config_entries", "homeassistant.const",
        "homeassistant.core", "homeassistant.helpers", "homeassistant.helpers.entity_registry",
        "homeassistant.helpers.device_registry", "homeassistant.helpers.entity",
        "homeassistant.helpers.event", "homeassistant.helpers.start",
        "homeassistant.helpers.config_validation", "homeassistant.helpers.typing",
        "homeassistant.util", "homeassistant.util.dt", "homeassistant.data_entry_flow",
        "homeassistant.helpers.selector",
    ]:
        mod(name)
    if "voluptuous" not in sys.modules:
        try:
            import voluptuous  # noqa: F401
        except ImportError:
            mod("voluptuous")
    sys.modules["homeassistant.components"].persistent_notification = mod(
        "homeassistant.components.persistent_notification",
        async_create=lambda hass, message, title=None, notification_id=None: rec.notes.append(
            {"title": title, "id": notification_id, "message": message}
        ),
    )
    const = sys.modules["homeassistant.const"]
    const.STATE_UNAVAILABLE, const.STATE_UNKNOWN = "unavailable", "unknown"
    sys.modules["homeassistant.core"].ServiceCall = Anything
    mod("homeassistant.exceptions", ServiceValidationError=ServiceValidationError)
    sys.modules["homeassistant.helpers.storage"] = mod("homeassistant.helpers.storage", Store=Store)
    ir = mod(
        "homeassistant.helpers.issue_registry",
        async_create_issue=lambda hass, domain, iid, **kw: rec.created.append((iid, kw)),
        async_delete_issue=lambda hass, domain, iid: rec.deleted.append(iid),
    )
    ir.IssueSeverity = type("IssueSeverity", (), {"WARNING": "warning"})
    helpers = sys.modules["homeassistant.helpers"]
    helpers.issue_registry = ir
    helpers.selector = sys.modules["homeassistant.helpers.selector"]
    sys.modules["homeassistant"].config_entries = sys.modules["homeassistant.config_entries"]
    helpers.entity_registry = sys.modules["homeassistant.helpers.entity_registry"]
    helpers.config_validation = sys.modules["homeassistant.helpers.config_validation"]
    sys.modules["homeassistant.helpers.entity_registry"].EVENT_ENTITY_REGISTRY_UPDATED = "entity_registry_updated"
    dt = sys.modules["homeassistant.util.dt"]
    dt.as_local = lambda d: d
    sys.modules["homeassistant.util"].dt = dt

    pkg = types.ModuleType("load_detective")
    pkg.__path__ = [package_dir]
    sys.modules["load_detective"] = pkg

    def load(name):
        key = f"load_detective.{name}"
        if key in sys.modules:
            return sys.modules[key]
        spec = importlib.util.spec_from_file_location(key, f"{package_dir}/{name}.py")
        m = importlib.util.module_from_spec(spec)
        sys.modules[key] = m
        spec.loader.exec_module(m)
        return m

    return rec, load
