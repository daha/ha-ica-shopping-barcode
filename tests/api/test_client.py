"""Tests for the ICA API client (mocked HTTP)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import aiohttp
import pytest
from aioresponses import CallbackResult, aioresponses
from custom_components.ica.api import const as c
from custom_components.ica.api.auth import IcaAuth, IcaToken
from custom_components.ica.api.client import IcaClient
from custom_components.ica.api.exceptions import (
    IcaAuthError,
    IcaError,
    IcaGatewayBlockedError,
)
from custom_components.ica.api.models import ShoppingListItem


def _fresh_token() -> IcaToken:
    return IcaToken(
        "access",
        "refresh",
        datetime.now(UTC) + timedelta(hours=1),
        "cid",
        "sec",
        "scope",
    )


def _make_client(session: aiohttp.ClientSession) -> IcaClient:
    return IcaClient(session, IcaAuth(session, token=_fresh_token()))


async def test_get_product_found() -> None:
    async with aiohttp.ClientSession() as session:
        client = _make_client(session)
        with aioresponses() as mock:
            mock.get(
                f"{c.PRODUCT_URL}/7310865000293",
                payload={
                    "gtin": "7310865000293",
                    "name": "mjölk",
                    "articleId": 11103,
                    "articleGroupId": 10,
                    "expandedArticleGroupId": 10,
                },
            )
            product = await client.get_product("7310865000293")
    assert product is not None
    assert product.name == "mjölk"
    assert product.article_group_id == 10


async def test_get_product_not_found_returns_none() -> None:
    async with aiohttp.ClientSession() as session:
        client = _make_client(session)
        with aioresponses() as mock:
            mock.get(f"{c.PRODUCT_URL}/000", status=404)
            product = await client.get_product("000")
    assert product is None


SYNC_URL = f"{c.SHOPPING_LISTS_URL}/L-1/sync"


def _row(**overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "id": 9,
        "offlineId": "R-1",
        "productName": "Mjölk",
        "isStrikedOver": False,
        "articleGroupId": 10,
        "articleGroupIdExtended": 32,
        "internalOrder": 3,
        "quantity": None,
        "unit": None,
        "recipes": [],
        "sourceId": -1,
        "latestChange": "2026-12-01T10:00:00Z",
    }
    row.update(overrides)
    return row


def _lists_payload(*lists: dict[str, Any]) -> dict[str, Any]:
    return {"shoppingLists": list(lists)}


_LIST = {"id": 36891048, "offlineId": "L-1", "title": "Att handla", "rows": [_row()]}


def _capture(captured: dict[str, Any]) -> Any:
    def _cb(url: Any, **kwargs: Any) -> CallbackResult:
        captured.update(kwargs.get("json") or {})
        return CallbackResult(status=200, payload=_LIST)

    return _cb


async def test_get_lists_reads_envelope() -> None:
    async with aiohttp.ClientSession() as session:
        client = _make_client(session)
        with aioresponses() as mock:
            mock.get(
                c.SHOPPING_LISTS_URL,
                payload=_lists_payload(
                    _LIST, {"offlineId": "L-2", "title": "Systembolaget", "rows": []}
                ),
            )
            lists = await client.get_lists()
    assert [x.id for x in lists] == ["L-1", "L-2"]
    assert [x.name for x in lists] == ["Att handla", "Systembolaget"]
    assert lists[0].items[0].text == "Mjölk"


async def test_get_lists_missing_envelope_key_is_empty() -> None:
    async with aiohttp.ClientSession() as session:
        client = _make_client(session)
        with aioresponses() as mock:
            mock.get(c.SHOPPING_LISTS_URL, payload={})
            assert await client.get_lists() == []


async def test_get_list_filters_by_offline_id() -> None:
    async with aiohttp.ClientSession() as session:
        client = _make_client(session)
        with aioresponses() as mock:
            mock.get(c.SHOPPING_LISTS_URL, payload=_lists_payload(_LIST))
            lst = await client.get_list("L-1")
    assert lst.items[0].text == "Mjölk"


async def test_get_list_not_found_raises() -> None:
    async with aiohttp.ClientSession() as session:
        client = _make_client(session)
        with aioresponses() as mock:
            mock.get(c.SHOPPING_LISTS_URL, payload=_lists_payload(_LIST))
            with pytest.raises(IcaError):
                await client.get_list("OTHER")


async def test_add_item_product_syncs_created_row() -> None:
    captured: dict[str, Any] = {}
    fields = {"productEan": "731", "articleGroupId": 10, "articleGroupIdExtended": 32}
    async with aiohttp.ClientSession() as session:
        client = _make_client(session)
        with aioresponses() as mock:
            mock.post(SYNC_URL, callback=_capture(captured))
            assert await client.add_item("L-1", "Mjölk", fields) is None
    assert list(captured) == ["createdRows"]
    (row,) = captured["createdRows"]
    assert row["productName"] == "Mjölk"
    assert row["isStrikedOver"] is False
    assert row["sourceId"] == -1
    assert row["recipes"] == []
    assert row["productEan"] == "731"
    assert row["articleGroupId"] == 10
    assert row["articleGroupIdExtended"] == 32
    assert len(row["offlineId"]) == 36
    assert row["offlineId"] == row["offlineId"].upper()
    assert row["latestChange"].endswith("Z")


async def test_add_item_free_text() -> None:
    captured: dict[str, Any] = {}
    async with aiohttp.ClientSession() as session:
        client = _make_client(session)
        with aioresponses() as mock:
            mock.post(SYNC_URL, callback=_capture(captured))
            await client.add_item("L-1", "Okänd vara 123")
    (row,) = captured["createdRows"]
    assert row["productName"] == "Okänd vara 123"
    for key in ("productEan", "articleGroupId", "articleGroupIdExtended"):
        assert key not in row


async def test_add_item_rows_get_distinct_offline_ids() -> None:
    first: dict[str, Any] = {}
    second: dict[str, Any] = {}
    async with aiohttp.ClientSession() as session:
        client = _make_client(session)
        with aioresponses() as mock:
            mock.post(SYNC_URL, callback=_capture(first))
            mock.post(SYNC_URL, callback=_capture(second))
            await client.add_item("L-1", "A")
            await client.add_item("L-1", "B")
    assert first["createdRows"][0]["offlineId"] != second["createdRows"][0]["offlineId"]


async def test_update_item_syncs_full_row() -> None:
    captured: dict[str, Any] = {}
    item = ShoppingListItem.from_api(_row())
    async with aiohttp.ClientSession() as session:
        client = _make_client(session)
        with aioresponses() as mock:
            mock.post(SYNC_URL, callback=_capture(captured))
            assert await client.update_item("L-1", item, is_checked=True) is None
    assert list(captured) == ["changedRows"]
    (row,) = captured["changedRows"]
    expected = _row(isStrikedOver=True)
    del expected["latestChange"]
    sent = dict(row)
    assert sent.pop("latestChange") != "2026-12-01T10:00:00Z"
    assert sent == expected


async def test_update_item_renames() -> None:
    captured: dict[str, Any] = {}
    item = ShoppingListItem.from_api(_row())
    async with aiohttp.ClientSession() as session:
        client = _make_client(session)
        with aioresponses() as mock:
            mock.post(SYNC_URL, callback=_capture(captured))
            await client.update_item("L-1", item, text="Mellanmjölk")
    (row,) = captured["changedRows"]
    assert row["productName"] == "Mellanmjölk"
    assert row["isStrikedOver"] is False


async def test_remove_item_syncs_deleted_row() -> None:
    captured: dict[str, Any] = {}
    async with aiohttp.ClientSession() as session:
        client = _make_client(session)
        with aioresponses() as mock:
            mock.post(SYNC_URL, callback=_capture(captured))
            assert await client.remove_item("L-1", "R-1") is None
    assert captured == {"deletedRows": ["R-1"]}


async def test_sync_empty_body_is_ok() -> None:
    async with aiohttp.ClientSession() as session:
        client = _make_client(session)
        with aioresponses() as mock:
            mock.post(SYNC_URL, status=200, body="")
            assert await client.remove_item("L-1", "R-1") is None


async def test_sync_server_error_raises_ica_error() -> None:
    async with aiohttp.ClientSession() as session:
        client = _make_client(session)
        with aioresponses() as mock:
            mock.post(SYNC_URL, status=500, body="boom")
            with pytest.raises(IcaError):
                await client.add_item("L-1", "Mjölk")


async def test_401_triggers_refresh_and_retry() -> None:
    async with aiohttp.ClientSession() as session:
        auth = IcaAuth(session, token=_fresh_token())
        client = IcaClient(session, auth)
        with aioresponses() as mock:
            mock.get(c.SHOPPING_LISTS_URL, status=401)
            mock.post(
                c.TOKEN_ENDPOINT,
                payload={
                    "access_token": "refreshed",
                    "refresh_token": "r2",
                    "expires_in": 900,
                },
            )
            mock.get(c.SHOPPING_LISTS_URL, payload=_lists_payload(_LIST))
            lists = await client.get_lists()
    assert [x.name for x in lists] == ["Att handla"]
    assert auth.token is not None
    assert auth.token.access_token == "refreshed"


async def test_persistent_401_raises_auth_error() -> None:
    async with aiohttp.ClientSession() as session:
        auth = IcaAuth(session, token=_fresh_token())
        client = IcaClient(session, auth)
        with aioresponses() as mock:
            mock.get(c.SHOPPING_LISTS_URL, status=401)
            mock.post(
                c.TOKEN_ENDPOINT,
                payload={"access_token": "r", "refresh_token": "r2", "expires_in": 900},
            )
            mock.get(c.SHOPPING_LISTS_URL, status=401)
            with pytest.raises(IcaAuthError):
                await client.get_lists()


async def test_generic_server_error_raises_ica_error() -> None:
    async with aiohttp.ClientSession() as session:
        client = _make_client(session)
        with aioresponses() as mock:
            mock.get(c.SHOPPING_LISTS_URL, status=500, body="boom")
            with pytest.raises(IcaError):
                await client.get_lists()


async def test_gateway_block_raises() -> None:
    async with aiohttp.ClientSession() as session:
        client = _make_client(session)
        with aioresponses() as mock:
            mock.get(c.SHOPPING_LISTS_URL, status=403)
            with pytest.raises(IcaGatewayBlockedError):
                await client.get_lists()


async def test_get_article_groups_parses_envelope_and_caches() -> None:
    # Real shape: an {"articleGroups": [...]} envelope with lowercase keys.
    payload = {
        "articleGroups": [
            {
                "id": 10,
                "name": "Mejeri",
                "parentId": 1,
                "lastSyncDate": "2015-09-18T08:36:09",
            },
            {
                "id": 11,
                "name": "Hem & Fritid",
                "parentId": 1,
                "lastSyncDate": "2015-09-21T08:49:05",
            },
        ]
    }
    async with aiohttp.ClientSession() as session:
        client = _make_client(session)
        with aioresponses() as mock:
            mock.get(c.ARTICLE_GROUPS_URL, payload=payload)
            first = await client.get_article_groups()
            # Only ONE response is registered, so a second HTTP request would
            # fail — proving this call is served from the cache.
            second = await client.get_article_groups()
    assert first == {10: "Mejeri", 11: "Hem & Fritid"}
    assert second == first


async def test_get_article_groups_failure_degrades_to_empty_map() -> None:
    # A category lookup must never fail the caller's operation.
    async with aiohttp.ClientSession() as session:
        client = _make_client(session)
        with aioresponses() as mock:
            mock.get(c.ARTICLE_GROUPS_URL, status=500, body="boom")
            assert await client.get_article_groups() == {}
