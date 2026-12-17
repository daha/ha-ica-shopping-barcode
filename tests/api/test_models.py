"""Tests for ICA API model parsing."""

from __future__ import annotations

import pytest
from custom_components.ica.api.exceptions import IcaError
from custom_components.ica.api.models import (
    Product,
    ShoppingList,
    ShoppingListItem,
    utc_timestamp,
)


def test_product_from_api() -> None:
    # Real product-service response (confirmed against the account).
    product = Product.from_api(
        {
            "gtin": "07318690492931",
            "consumerItemId": 2077069,
            "name": "Tvättservetter Baby Oparfymerade ICA",
            "articleId": 1006101,
            "articleGroupId": 11,
            "expandedArticleGroupId": 32,
        }
    )
    assert product.name == "Tvättservetter Baby Oparfymerade ICA"
    assert product.ean == "07318690492931"
    assert product.article_id == 1006101
    assert product.article_group_id == 11
    assert product.extended_article_group_id == 32
    # Unknown extra fields are retained for pass-through, not dropped.
    assert product.raw["consumerItemId"] == 2077069


def test_product_from_api_search_shape() -> None:
    # The alternative (article-search) shape uses `id`/`productEan`.
    product = Product.from_api(
        {
            "id": 11103,
            "name": "mjölk",
            "productEan": "7310865000293",
            "articleGroupId": 10,
        }
    )
    assert product.article_id == 11103
    assert product.ean == "7310865000293"


# A row exactly as GET .../mobile/shoppinglistservice/v1/shoppinglists returns it
# (key set confirmed against the user's live account on 2026-12-17).
def _row(**overrides: object) -> dict[str, object]:
    row: dict[str, object] = {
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


def test_item_from_api_mobile_row() -> None:
    row = _row()
    item = ShoppingListItem.from_api(row)
    assert item.id == "R-1"
    assert item.text == "Mjölk"
    assert item.is_checked is False
    assert item.article_group_id == 10
    assert item.raw == row


def test_item_from_api_checked_row() -> None:
    assert ShoppingListItem.from_api(_row(isStrikedOver=True)).is_checked is True


def test_item_from_api_missing_product_name_raises_ica_error() -> None:
    row = _row()
    del row["productName"]
    with pytest.raises(IcaError):
        ShoppingListItem.from_api(row)


def test_item_from_api_missing_offline_id_raises_ica_error() -> None:
    row = _row()
    del row["offlineId"]
    with pytest.raises(IcaError):
        ShoppingListItem.from_api(row)


def test_list_from_api_uses_offline_id_and_title() -> None:
    lst = ShoppingList.from_api(
        {"id": 36891048, "offlineId": "L-1", "title": "Att handla", "rows": [_row()]}
    )
    assert lst.id == "L-1"
    assert lst.name == "Att handla"
    assert [i.text for i in lst.items] == ["Mjölk"]


def test_list_from_api_without_rows() -> None:
    assert ShoppingList.from_api({"offlineId": "L-1", "title": "Tom"}).items == []


def test_list_from_api_missing_offline_id_raises_ica_error() -> None:
    with pytest.raises(IcaError):
        ShoppingList.from_api({"id": 36891048, "title": "Tom"})


def test_to_updated_row_checks_and_keeps_category() -> None:
    # Changed rows are sent back WHOLE: dropping the group ids would move the
    # item to the wrong aisle in the ICA app.
    updated = ShoppingListItem.from_api(_row()).to_updated_row(is_checked=True)
    assert updated["isStrikedOver"] is True
    assert updated["productName"] == "Mjölk"
    assert updated["offlineId"] == "R-1"
    assert updated["articleGroupId"] == 10
    assert updated["articleGroupIdExtended"] == 32
    assert updated["internalOrder"] == 3
    assert updated["quantity"] is None
    assert updated["latestChange"] != "2026-12-01T10:00:00Z"


def test_to_updated_row_renames() -> None:
    updated = ShoppingListItem.from_api(_row()).to_updated_row(text="Mellanmjölk")
    assert updated["productName"] == "Mellanmjölk"
    assert updated["isStrikedOver"] is False


def test_to_updated_row_does_not_mutate_cached_raw() -> None:
    item = ShoppingListItem.from_api(_row())
    item.to_updated_row(is_checked=True, text="X")
    assert item.raw["isStrikedOver"] is False
    assert item.raw["productName"] == "Mjölk"


def test_to_updated_row_ensures_offline_id_when_raw_is_empty() -> None:
    updated = ShoppingListItem("R9", "Bröd", False).to_updated_row(is_checked=True)
    assert updated["offlineId"] == "R9"
    assert updated["productName"] == "Bröd"
    assert updated["isStrikedOver"] is True


def test_utc_timestamp_format() -> None:
    import re

    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", utc_timestamp())


def test_product_to_row_fields() -> None:
    product = Product("mjölk", "731", 11103, 10, 32)
    assert product.to_row_fields() == {
        "productEan": "731",
        "articleGroupId": 10,
        "articleGroupIdExtended": 32,
    }


def test_product_to_row_fields_omits_missing() -> None:
    assert Product("okänt", None, None, None, None).to_row_fields() == {}


def test_has_active_item_ignores_checked_rows() -> None:
    # A struck-through ("bought") row must not shadow a re-add of the same
    # name: only UNCHECKED rows count as "active".
    lst = ShoppingList(
        id="L-1",
        name="Att handla",
        items=[
            ShoppingListItem("R1", "Mjölk", True),
            ShoppingListItem("R2", "Bröd", False),
        ],
    )
    assert lst.has_active_item("mjölk") is False
    assert lst.has_active_item("bröd") is True


def test_has_active_item_no_match() -> None:
    assert ShoppingList(id="L-1", name="Att handla").has_active_item("x") is False


def test_product_from_api_missing_name_raises_ica_error() -> None:
    with pytest.raises(IcaError):
        Product.from_api({"gtin": "123"})
