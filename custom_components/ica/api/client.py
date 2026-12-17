"""ICA product and mobile shopping-list API client (no Home Assistant imports)."""

from __future__ import annotations

import uuid
from typing import Any

import aiohttp

from .auth import IcaAuth
from .const import ARTICLE_GROUPS_URL, PRODUCT_URL, SHOPPING_LISTS_URL, USER_AGENT
from .exceptions import (
    IcaAuthError,
    IcaConnectionError,
    IcaError,
    IcaGatewayBlockedError,
)
from .models import Product, ShoppingList, ShoppingListItem, utc_timestamp


class IcaClient:
    """Async client for ICA product lookup and mobile shopping-list operations."""

    def __init__(self, session: aiohttp.ClientSession, auth: IcaAuth) -> None:
        self._session = session
        self._auth = auth
        self._article_groups: dict[int, str] | None = None

    async def get_product(self, ean: str) -> Product | None:
        data = await self._request("GET", f"{PRODUCT_URL}/{ean}", allow_404=True)
        if data is None:
            return None
        return Product.from_api(data)

    async def get_article_groups(self) -> dict[int, str]:
        """Return the `{group id: name}` reference table, fetched once and cached.

        The table is static, so it is fetched on first use and reused for the
        life of this client. A failure returns an empty map WITHOUT caching it
        (so a later call retries): resolving a category must never fail the
        operation that asked for it.
        """
        if self._article_groups is not None:
            return self._article_groups
        try:
            data = await self._request("GET", ARTICLE_GROUPS_URL)
        except IcaError:
            return {}
        groups = (data or {}).get("articleGroups") or []
        self._article_groups = {
            group["id"]: group["name"]
            for group in groups
            if group.get("id") is not None and group.get("name")
        }
        return self._article_groups

    async def get_lists(self) -> list[ShoppingList]:
        data = await self._request("GET", SHOPPING_LISTS_URL)
        lists = (data or {}).get("shoppingLists") or []
        return [ShoppingList.from_api(item) for item in lists]

    async def get_list(self, list_id: str) -> ShoppingList:
        for lst in await self.get_lists():
            if lst.id == list_id:
                return lst
        raise IcaError(f"Shopping list {list_id} not found")

    async def add_item(
        self, list_id: str, text: str, fields: dict[str, Any] | None = None
    ) -> None:
        """Add a row. `fields` carries product data (see `Product.to_row_fields`).

        `sourceId` -1 marks a row created by a client rather than from an
        offer or recipe; ICA assigns the numeric row id itself.
        """
        row: dict[str, Any] = {
            "offlineId": str(uuid.uuid4()).upper(),
            "productName": text,
            "isStrikedOver": False,
            "sourceId": -1,
            "recipes": [],
            "latestChange": utc_timestamp(),
            **(fields or {}),
        }
        await self._sync(list_id, {"createdRows": [row]})

    async def update_item(
        self,
        list_id: str,
        item: ShoppingListItem,
        *,
        text: str | None = None,
        is_checked: bool | None = None,
    ) -> None:
        """Update a row's text and/or checked state.

        The complete row is sent back with only the requested fields changed
        (see `ShoppingListItem.to_updated_row`), so its category survives.
        """
        row = item.to_updated_row(text=text, is_checked=is_checked)
        await self._sync(list_id, {"changedRows": [row]})

    async def remove_item(self, list_id: str, item_id: str) -> None:
        """Delete a row by its offlineId."""
        await self._sync(list_id, {"deletedRows": [item_id]})

    async def _sync(self, list_id: str, payload: dict[str, Any]) -> None:
        """POST a row change set. The response body (the list) is not used:
        callers re-read the list after every write."""
        await self._request(
            "POST", f"{SHOPPING_LISTS_URL}/{list_id}/sync", json=payload
        )

    async def _request(
        self,
        method: str,
        url: str,
        *,
        json: dict[str, Any] | None = None,
        allow_404: bool = False,
        _retry: bool = True,
    ) -> Any:
        access = await self._auth.async_get_access_token()
        headers = {
            "Authorization": f"Bearer {access}",
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
        }
        try:
            async with self._session.request(
                method, url, json=json, headers=headers
            ) as resp:
                if resp.status == 404 and allow_404:
                    return None
                if resp.status == 401 and _retry:
                    self._auth.invalidate_token()
                    return await self._request(
                        method, url, json=json, allow_404=allow_404, _retry=False
                    )
                if resp.status == 401:
                    raise IcaAuthError("ICA rejected the access token (401)")
                if resp.status == 403:
                    raise IcaGatewayBlockedError(
                        "ICA gateway returned 403 (non-Swedish IP or blocked)"
                    )
                if resp.status >= 400:
                    text = await resp.text()
                    raise IcaError(f"ICA API error {resp.status}: {text}")
                if resp.status == 204:
                    return None
                body = await resp.read()
                if not body:
                    return None
                try:
                    return await resp.json()
                except ValueError as err:
                    raise IcaError(
                        f"ICA API returned a non-JSON body for {method} {url}"
                    ) from err
        except aiohttp.ClientError as err:
            raise IcaConnectionError(str(err)) from err
