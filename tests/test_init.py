"""Tests for config-entry setup/unload and coordinator dedupe."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch

from custom_components.ica.api.auth import IcaToken
from custom_components.ica.api.exceptions import IcaAuthError, IcaGatewayBlockedError
from custom_components.ica.api.models import ShoppingList, ShoppingListItem
from custom_components.ica.const import (
    CONF_LIST_ID,
    CONF_LIST_TITLE,
    CONF_TOKEN,
    DOMAIN,
    ISSUE_GATEWAY_BLOCKED,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from pytest_homeassistant_custom_component.common import MockConfigEntry


def _entry(list_id: str = "G1", title: str = "Inköpslista") -> MockConfigEntry:
    token = IcaToken("a", "r", datetime.now(UTC) + timedelta(hours=1), "c", "s", "sc")
    return MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_TOKEN: token.to_dict(),
            CONF_LIST_ID: list_id,
            CONF_LIST_TITLE: title,
        },
        entry_id="entry1",
        unique_id=list_id,
    )


def _patch_lists(*lists: ShoppingList):  # type: ignore[no-untyped-def]
    return patch(
        "custom_components.ica.IcaClient.get_lists", AsyncMock(return_value=list(lists))
    )


async def test_setup_and_unload(hass: HomeAssistant) -> None:
    entry = _entry()
    entry.add_to_hass(hass)

    lst = ShoppingList(
        id="G1",
        name="Inköpslista",
        items=[ShoppingListItem("R1", "Mjölk", False)],
    )
    with (
        _patch_lists(lst),
        patch("custom_components.ica.IcaClient.get_list", AsyncMock(return_value=lst)),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    coordinator = entry.runtime_data.coordinator
    assert coordinator.data is not None
    assert coordinator.data.has_active_item("mjölk") is True
    assert coordinator.data.has_active_item("saknas") is False

    assert await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state is ConfigEntryState.NOT_LOADED


async def test_setup_auth_error_triggers_reauth(hass: HomeAssistant) -> None:
    # A4: a hard 401 during the coordinator's first refresh must fail setup
    # and start the HA reauth flow (ConfigEntryAuthFailed path).
    entry = _entry()
    entry.add_to_hass(hass)

    with (
        _patch_lists(ShoppingList(id="G1", name="Inköpslista")),
        patch(
            "custom_components.ica.IcaClient.get_list",
            AsyncMock(side_effect=IcaAuthError("401")),
        ),
    ):
        assert not await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert entry.async_get_active_flows(hass, {"reauth"})


async def test_coordinator_gateway_blocked_and_recovery(hass: HomeAssistant) -> None:
    # A4: the coordinator's own gateway-blocked branch must create the
    # `gateway_blocked` repair issue, and a subsequent successful refresh
    # must delete it again.
    entry = _entry()
    entry.add_to_hass(hass)

    lst = ShoppingList(
        id="G1",
        name="Inköpslista",
        items=[ShoppingListItem("R1", "Mjölk", False)],
    )
    with (
        _patch_lists(lst),
        patch("custom_components.ica.IcaClient.get_list", AsyncMock(return_value=lst)),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    coordinator = entry.runtime_data.coordinator

    with patch(
        "custom_components.ica.IcaClient.get_list",
        AsyncMock(side_effect=IcaGatewayBlockedError("403")),
    ):
        await coordinator.async_refresh()

    issue = ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_GATEWAY_BLOCKED)
    assert issue is not None

    with patch("custom_components.ica.IcaClient.get_list", AsyncMock(return_value=lst)):
        await coordinator.async_refresh()

    assert ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_GATEWAY_BLOCKED) is None


def _get_list_by_id(*lists: ShoppingList):  # type: ignore[no-untyped-def]
    by_id = {lst.id: lst for lst in lists}

    async def _get_list(self: object, list_id: str) -> ShoppingList:
        return by_id[list_id]

    return patch("custom_components.ica.IcaClient.get_list", _get_list)


async def test_setup_keeps_known_list_id(hass: HomeAssistant) -> None:
    entry = _entry("L-1", "Att handla")
    entry.add_to_hass(hass)
    lst = ShoppingList(id="L-1", name="Att handla")
    with (
        _patch_lists(lst),
        _get_list_by_id(lst),
        patch.object(hass.config_entries, "async_update_entry") as update,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert not [
        c for c in update.call_args_list if CONF_LIST_ID in c.kwargs.get("data", {})
    ]
    assert entry.unique_id == "L-1"


async def test_setup_repoints_list_by_title(hass: HomeAssistant) -> None:
    # Entries created against the removed web API store its list GUID; the
    # mobile API knows the same list under another id.
    entry = _entry("OLD-GUID", "Att handla")
    entry.add_to_hass(hass)
    new = ShoppingList(id="L-1", name=" att handla ")
    other = ShoppingList(id="L-2", name="Systembolaget")
    with _patch_lists(other, new), _get_list_by_id(other, new):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert entry.data[CONF_LIST_ID] == "L-1"
    assert entry.unique_id == "L-1"
    assert entry.runtime_data.coordinator.list_id == "L-1"


async def test_setup_repoint_no_match_is_setup_error(hass: HomeAssistant) -> None:
    entry = _entry("OLD-GUID", "Att handla")
    entry.add_to_hass(hass)
    with _patch_lists(ShoppingList(id="L-2", name="Systembolaget")):
        assert not await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert entry.data[CONF_LIST_ID] == "OLD-GUID"


async def test_setup_repoint_ambiguous_title_is_setup_error(
    hass: HomeAssistant,
) -> None:
    entry = _entry("OLD-GUID", "Att handla")
    entry.add_to_hass(hass)
    with _patch_lists(
        ShoppingList(id="L-1", name="Att handla"),
        ShoppingList(id="L-3", name="att handla"),
    ):
        assert not await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert entry.data[CONF_LIST_ID] == "OLD-GUID"


async def test_setup_repoint_auth_error_triggers_reauth(hass: HomeAssistant) -> None:
    # The stored refresh token may have hit its 90-day cap: that is a reauth,
    # not a broken entry.
    entry = _entry("OLD-GUID", "Att handla")
    entry.add_to_hass(hass)
    with patch(
        "custom_components.ica.IcaClient.get_lists",
        AsyncMock(side_effect=IcaAuthError("401")),
    ):
        assert not await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert entry.async_get_active_flows(hass, {"reauth"})


async def test_setup_repoint_connection_error_retries(hass: HomeAssistant) -> None:
    entry = _entry("OLD-GUID", "Att handla")
    entry.add_to_hass(hass)
    with patch(
        "custom_components.ica.IcaClient.get_lists",
        AsyncMock(side_effect=IcaGatewayBlockedError("403")),
    ):
        assert not await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_setup_repoint_gateway_blocked_creates_repair_issue(
    hass: HomeAssistant,
) -> None:
    # A 403 at startup must still tell the user WHY setup keeps retrying.
    entry = _entry("OLD-GUID", "Att handla")
    entry.add_to_hass(hass)
    with patch(
        "custom_components.ica.IcaClient.get_lists",
        AsyncMock(side_effect=IcaGatewayBlockedError("403")),
    ):
        assert not await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_GATEWAY_BLOCKED) is not None
