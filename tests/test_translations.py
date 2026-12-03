"""Every translation key referenced in code exists, in en and ru alike."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from component_loader import COMPONENT

yaml = pytest.importorskip("yaml")

TRANSLATIONS = {
    language: json.loads((COMPONENT / "translations" / f"{language}.json").read_text())
    for language in ("en", "ru")
}
SOURCES = {path.stem: path.read_text() for path in COMPONENT.glob("*.py")}


def _paths(node: Any, prefix: str = "") -> set[str]:
    if not isinstance(node, dict):
        return {prefix}
    return set().union(*(_paths(value, f"{prefix}/{key}") for key, value in node.items()))


def _assert_present(path: str) -> None:
    for language, data in TRANSLATIONS.items():
        node: Any = data
        for part in path.split("/"):
            assert isinstance(node, dict) and part in node, f"{language}.json: {path}"
            node = node[part]


def _found(pattern: str, source: str) -> set[str]:
    return set(re.findall(pattern, SOURCES[source]))


def test_languages_have_same_keys() -> None:
    assert _paths(TRANSLATIONS["en"]) == _paths(TRANSLATIONS["ru"])


def test_config_flow_steps_errors_and_aborts() -> None:
    for step in _found(r'step_id="(\w+)"', "config_flow"):
        _assert_present(f"config/step/{step}")
    errors = _found(r'errors\["base"\] = "(\w+)"', "config_flow")
    errors |= _found(r'errors=\{"base": "(\w+)"\}', "config_flow")
    for error in errors:
        _assert_present(f"config/error/{error}")
    for reason in _found(r'reason="(\w+)"', "config_flow"):
        _assert_present(f"config/abort/{reason}")


def test_entity_translation_keys() -> None:
    platforms = ("binary_sensor", "button", "camera", "sensor")
    for platform in platforms:
        for key in _found(r'_attr_translation_key = "(\w+)"', platform):
            _assert_present(f"entity/{platform}/{key}")


def test_exception_translation_keys() -> None:
    keys = set().union(
        *(set(re.findall(r'translation_key="(\w+)"', text)) for text in SOURCES.values())
    )
    assert keys
    for key in keys:
        _assert_present(f"exceptions/{key}/message")


def test_services_and_fields_are_translated() -> None:
    services = yaml.safe_load((COMPONENT / "services.yaml").read_text())
    assert services
    for service, spec in services.items():
        _assert_present(f"services/{service}/name")
        _assert_present(f"services/{service}/description")
        for field in (spec or {}).get("fields", {}):
            _assert_present(f"services/{service}/fields/{field}/name")
            _assert_present(f"services/{service}/fields/{field}/description")


def test_sip_status_states_are_translated() -> None:
    from component_loader import load

    for state in load("runtime_status").SIP_STATES:
        _assert_present(f"entity/sensor/sip_status/state/{state}")
