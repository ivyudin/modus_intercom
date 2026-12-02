"""Import integration modules without running the package __init__ (needs full HA).

If Home Assistant is not installed, a minimal `homeassistant.const` stub is
provided, enough for const.py, api.py and sip.py.
"""
from __future__ import annotations

import importlib
import importlib.util
import sys
import types
from pathlib import Path
from typing import Any

COMPONENT = (
    Path(__file__).resolve().parent.parent / "custom_components" / "modus_intercom"
)
PACKAGE = "modus_intercom_under_test"


def _stub_homeassistant() -> None:
    if "homeassistant" in sys.modules or importlib.util.find_spec("homeassistant"):
        return

    class Platform:
        BUTTON = "button"
        CAMERA = "camera"
        BINARY_SENSOR = "binary_sensor"
        SENSOR = "sensor"

    ha = types.ModuleType("homeassistant")
    ha_const = types.ModuleType("homeassistant.const")
    setattr(ha_const, "Platform", Platform)
    sys.modules["homeassistant"] = ha
    sys.modules["homeassistant.const"] = ha_const


def load(module: str) -> Any:
    _stub_homeassistant()
    if PACKAGE not in sys.modules:
        package = types.ModuleType(PACKAGE)
        package.__path__ = [str(COMPONENT)]
        sys.modules[PACKAGE] = package
    return importlib.import_module(f"{PACKAGE}.{module}")
