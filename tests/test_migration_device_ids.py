"""Entries from before device selection (< 1.3) must not lose their devices.

The 1.4 migration builds device_ids only from what entries already stored, so
a 1.2 entry ended up with [] and setup silently skipped everything.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

pytest.importorskip("homeassistant", reason="homeassistant package required")
pytest.importorskip("aiophyn", reason="aiophyn package required")

from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.phyn import async_migrate_entry, resolve_device_ids
from custom_components.phyn.const import CONF_DEVICE_IDS, DOMAIN

USER = "user@example.com"
HOMES = [
    {"id": "h1", "name": "Home", "devices": [
        {"device_id": "AAA111", "product_code": "PP2"},
        {"device_id": "BBB222", "product_code": "PW1"},
    ]},
    {"id": "h2", "name": "Cabin", "devices": [{"device_id": "AAA111", "product_code": "PP2"}]},
]


def _legacy_entry(hass, entry_id="e1"):
    entry = MockConfigEntry(
        domain=DOMAIN, entry_id=entry_id, version=1, minor_version=2,
        title="Paimon Manor",
        data={CONF_USERNAME: USER, CONF_PASSWORD: "x", "Brand": "phyn"},
    )
    entry.add_to_hass(hass)
    return entry


async def test_legacy_entry_gets_all_devices_after_migration(hass):
    entry = _legacy_entry(hass)
    assert await async_migrate_entry(hass, entry)
    assert (entry.version, entry.minor_version) == (1, 4)
    assert entry.data[CONF_DEVICE_IDS] == []  # what the migration alone leaves

    assert resolve_device_ids(hass, entry, HOMES) == ["AAA111", "BBB222"]
    assert entry.data[CONF_DEVICE_IDS] == ["AAA111", "BBB222"]  # persisted
    assert "Brand" not in entry.data


async def test_selected_devices_are_kept(hass):
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=USER, version=1, minor_version=4,
        data={CONF_USERNAME: USER, CONF_PASSWORD: "x", CONF_DEVICE_IDS: ["BBB222"]},
    )
    entry.add_to_hass(hass)
    assert resolve_device_ids(hass, entry, HOMES) == ["BBB222"]


async def test_non_primary_sibling_still_skips(hass):
    primary = _legacy_entry(hass, "a-first")
    sibling = _legacy_entry(hass, "b-second")
    assert await async_migrate_entry(hass, primary)
    assert await async_migrate_entry(hass, sibling)
    assert sibling.unique_id != USER
    assert resolve_device_ids(hass, sibling, HOMES) == []
    assert resolve_device_ids(hass, primary, HOMES) == ["AAA111", "BBB222"]
