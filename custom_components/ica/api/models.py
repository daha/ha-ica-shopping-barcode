"""Typed models for the ICA mobile shopping-list API (no Home Assistant imports)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from .exceptions import IcaError


def _required(data: dict[str, Any], key: str) -> Any:
    """Return `data[key]`, mapping a malformed (missing-key) payload to IcaError."""
    try:
        return data[key]
    except KeyError as err:
        raise IcaError(f"Malformed ICA API payload: missing '{key}'") from err


def utc_timestamp() -> str:
    """Return now in the ICA row timestamp format (`latestChange`)."""
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(slots=True)
class Product:
    """A product from the ICA lookup.

    Field aliases handle both the product-service (`gtin`/`articleId`) and the
    article-search (`productEan`/`id`) shapes. `raw` keeps the full payload.
    """

    name: str
    ean: str | None
    article_id: int | None
    article_group_id: int | None
    extended_article_group_id: int | None
    raw: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_api(cls, data: dict[str, Any]) -> Product:
        group = data.get("articleGroupId")
        ean = data.get("gtin")
        if ean is None:
            ean = data.get("productEan")
        article_id = data.get("articleId")
        if article_id is None:
            article_id = data.get("id")
        return cls(
            name=_required(data, "name"),
            ean=ean,
            article_id=article_id,
            article_group_id=group,
            extended_article_group_id=data.get("expandedArticleGroupId", group),
            raw=dict(data),
        )

    def to_row_fields(self) -> dict[str, Any]:
        """Return the product fields for a new shopping-list row.

        `articleGroupIdExtended` is the category the ICA app shows and
        `articleGroupId` its main group; ICA stores the pair as sent. Keys
        without a value are omitted rather than sent as null.
        """
        fields = {
            "productEan": self.ean,
            "articleGroupId": self.article_group_id,
            "articleGroupIdExtended": self.extended_article_group_id,
        }
        return {key: value for key, value in fields.items() if value is not None}


@dataclass(slots=True)
class ShoppingListItem:
    """A single row on an ICA shopping list (mobile dialect).

    `id` is the row `offlineId` (a GUID), which is what the sync endpoint
    addresses. The FULL raw row is kept: a changed row is sent back whole
    (see `to_updated_row`), so its category and order survive an edit.
    """

    id: str  # row offlineId
    text: str
    is_checked: bool
    article_group_id: int | None = None
    raw: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_api(cls, data: dict[str, Any]) -> ShoppingListItem:
        return cls(
            id=_required(data, "offlineId"),
            text=_required(data, "productName"),
            is_checked=bool(data.get("isStrikedOver", False)),
            article_group_id=data.get("articleGroupId"),
            raw=dict(data),
        )

    def to_updated_row(
        self, *, text: str | None = None, is_checked: bool | None = None
    ) -> dict[str, Any]:
        """Return the full row with ONLY the given fields changed.

        Everything else from the original payload passes through untouched
        (`articleGroupId`/`articleGroupIdExtended`, `internalOrder`,
        `quantity`, ...); `latestChange` is stamped now. Omitted arguments
        keep the current value. The result is a SHALLOW copy: treat nested
        values as read-only.
        """
        row = dict(self.raw)
        row["offlineId"] = self.id
        row["productName"] = self.text if text is None else text
        row["isStrikedOver"] = self.is_checked if is_checked is None else is_checked
        row["latestChange"] = utc_timestamp()
        return row


@dataclass(slots=True)
class ShoppingList:
    """An ICA shopping list with its rows (mobile dialect).

    `id` is the list `offlineId` (a GUID); the numeric `id` ICA also sends
    is not what the list endpoints address.
    """

    id: str  # list offlineId
    name: str
    items: list[ShoppingListItem] = field(default_factory=list)

    @classmethod
    def from_api(cls, data: dict[str, Any]) -> ShoppingList:
        rows = data.get("rows") or []
        return cls(
            id=_required(data, "offlineId"),
            name=data.get("title", ""),
            items=[ShoppingListItem.from_api(row) for row in rows],
        )

    def has_active_item(self, name: str) -> bool:
        """True if an UNCHECKED row matches name (case-insensitive)."""
        target = name.strip().casefold()
        return any(
            not item.is_checked and item.text.strip().casefold() == target
            for item in self.items
        )
