"""Entity ID naming for Load Detective. Pure Python, no Home Assistant imports.

Friendly names stay short ("Dryer", "Dryer power") because that is what the
Energy dashboard shows. Entity IDs carry the integration name as a prefix so
they can't collide with other integrations (sensor.dryer, sensor.other):

    sensor.load_detective_dryer_power
    sensor.load_detective_dryer_energy
"""
from __future__ import annotations

import re
import unicodedata

DEFAULT_PREFIX = "load_detective"


def slug(text: str) -> str:
    """Lower-case ASCII with single underscores, like Home Assistant's slugify."""
    ascii_text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "_", ascii_text.lower()).strip("_")


def object_id(title: str, target: str, kind: str = "") -> str:
    """Object part of an entity ID: <title>_<target>[_<kind>].

    target is an appliance label ("dryer"), a device key
    ("climate.home|cooling"), a group ("group:light") or the boiler id.
    """
    prefix = slug(title) or DEFAULT_PREFIX
    if target.startswith("named:"):  # a load the user named: the name speaks for itself
        target = target[len("named:"):]
    body = slug(target)
    # the boiler's internal id already starts with the domain name
    if body.startswith(DEFAULT_PREFIX + "_"):
        body = body[len(DEFAULT_PREFIX) + 1:]
    return "_".join(p for p in (prefix, body, kind) if p)
