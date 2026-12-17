# Migrate to ICA's mobile shopping-list API — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Restore every shopping-list operation after ICA removed the ica.se web API: read lists, add, check/rename, delete. Move them to the mobile `shoppinglistservice`, and silently repoint existing config entries to the new list id.

**Architecture:** Only the API layer changes dialect. `ShoppingList` and `ShoppingListItem` keep their attribute names (`id`, `name`, `text`, `is_checked`), so the HA layer barely changes. All writes go through one endpoint, `POST …/shoppinglists/{list offlineId}/sync`, with `createdRows` / `changedRows` / `deletedRows`. Existing entries are repointed at setup by matching the stored list title. Setup already fetches lists, so this costs no extra call and it can raise HA-native reauth.

**Tech Stack:** Python 3.13, Home Assistant 2025.4.4, aiohttp, aioresponses, pytest-homeassistant-custom-component, uv/ruff/mypy.

**Spec:** `docs/superpowers/specs/2026-08-10-ica-barcode-shopping-list-design.md`. This plan replaces its "confirmed web API" section. The decisions below were made with the user on 2026-12-17.

## Evidence (2026-12-17)

- Every `apimgw-pub.ica.se/sverige/digx/shopping-list/v1/api/*` path returns **404 even unauthenticated**: the route was removed. In HA the user saw the same 404 as "Could not reach ICA".
- `GET …/mobile/shoppinglistservice/v1/shoppinglists` with the user's token returns 200 `{"shoppingLists":[…]}`, which includes the user's lists `Att handla` and `Systembolaget`.
  - List keys: `commentText, id, latestChange, offlineId, rows, sortingStore, title`.
  - Row keys: `articleGroupId, articleGroupIdExtended, id, internalOrder, isStrikedOver, latestChange, offlineId, productName, quantity, recipes, sourceId, unit`.
- The sync row shapes come from kanylbullen/ica-mcp (`ica_mcp/client.py`, verified against a live account): a list is addressed by its `offlineId`, a changed row is sent as the **full row, mutated**, and a deleted row as its `offlineId` string. LazyTarget/ha-ica-todo uses `sourceId=-1`, plus `productEan`, `articleGroupId` and `articleGroupIdExtended`, for product rows.
- The shape of the sync **response** has not been verified. So write methods return `None`, and callers re-read the list (they already refresh after every write).

## Global Constraints

- Work on branch `fix/mobile-shopping-list-api`, created from `fix/log-cannot-connect` so the error logging ships with the fix. Commit locally only; never push.
- No HA imports under `custom_components/ica/api/`.
- Config-entry `VERSION` stays `1`. Repointing happens in setup, not in `async_migrate_entry`. Old web ids and new offline ids are both GUIDs, so the format can't tell them apart. Membership in the fetched lists decides.
- New row `offlineId` = `str(uuid.uuid4()).upper()`. `latestChange` = UTC `"%Y-%m-%dT%H:%M:%SZ"`.
- Item text stays Swedish (`Okänd vara <ean>`). Existing dedupe (merge-no-count, unchecked rows only) is unchanged.
- Gate for every task: `uv run pytest -q`, `uv run ruff check .`, `uv run ruff format --check .`, `uv run mypy custom_components` all green.

## Review Focus

1. **Category lost on check-off:** a check or rename must send back `articleGroupId` and `articleGroupIdExtended` exactly as read. Otherwise the row jumps to "Övrigt" in the app. Tested in Task 2 (`test_update_item_syncs_full_row`).
2. **Two lists share a title, or the title changed in the app:** repointing must not guess. Several matches or none raises `ConfigEntryError` with a message telling the user to re-add the integration. Tested in Task 4.
3. **Stored token expired (90-day refresh cap) when repointing:** this must raise reauth, not a setup error. Tested in Task 4 (`test_setup_repoint_auth_error_triggers_reauth`).
4. **Lookup miss or product without groups:** free-text rows must omit `productEan` and the group keys, not send `null`. Tested in Task 1 (`test_product_to_row_fields_omits_missing`) and Task 2 (`test_add_item_free_text`).
5. **`quantity` is `null` on rows from the app:** parsing must not crash on it, and an update must send it back unchanged. Tested in Task 1 (`test_item_from_api_mobile_row`, whose fixture has `"quantity": None`).

---

### Task 1: Mobile-dialect models

**Files:**
- Modify: `custom_components/ica/api/models.py`
- Test: `tests/api/test_models.py` (rewrite the web-dialect fixtures as mobile ones)

**Interfaces:**
- Produces:
  - `ShoppingList.from_api(data)`: `id = data["offlineId"]` (required), `name = data.get("title", "")`, `items` from `rows`.
  - `ShoppingListItem.from_api(data)`: `id = data["offlineId"]` (required), `text = data["productName"]` (required), `is_checked = bool(data.get("isStrikedOver"))`, `article_group_id = data.get("articleGroupId")`, `raw = dict(data)`.
  - `ShoppingListItem.to_updated_row(*, text=None, is_checked=None) -> dict`: full raw copy, sets `offlineId`, `productName`, `isStrikedOver` and `latestChange` (now). Everything else passes through.
  - `Product.to_row_fields() -> dict[str, Any]`, which **replaces** `to_row_article`. It holds only the keys that have values among `productEan` (← `ean`), `articleGroupId` (← `article_group_id`) and `articleGroupIdExtended` (← `extended_article_group_id`).
  - `utc_timestamp() -> str`, a module-level function in `models.py`.

- [ ] **Step 1: Write the failing tests.** Fixture row: `{"id": 9, "offlineId": "R-1", "productName": "Mjölk", "isStrikedOver": False, "articleGroupId": 10, "articleGroupIdExtended": 32, "internalOrder": 3, "quantity": None, "unit": None, "recipes": [], "sourceId": -1, "latestChange": "2026-12-01T10:00:00Z"}`.
  - `test_item_from_api_mobile_row`: `id == "R-1"`, `text == "Mjölk"`, `is_checked is False`, `article_group_id == 10`, `raw == row`.
  - `test_item_from_api_missing_product_name_raises_ica_error`.
  - `test_list_from_api_uses_offline_id_and_title`: `{"id": 36891048, "offlineId": "L-1", "title": "Att handla", "rows": [row]}` gives `id == "L-1"`, `name == "Att handla"`, one item.
  - `test_list_from_api_missing_offline_id_raises_ica_error`.
  - `test_to_updated_row_checks_and_keeps_category`: `to_updated_row(is_checked=True)` returns `isStrikedOver is True`, `articleGroupId == 10`, `articleGroupIdExtended == 32`, `internalOrder == 3`, `quantity is None`, `productName == "Mjölk"`, and a `latestChange` different from the fixture's.
  - `test_to_updated_row_renames`: `productName == "Mellanmjölk"`, `isStrikedOver is False`.
  - `test_product_to_row_fields`: product (`ean "731"`, groups 10/32) gives `{"productEan": "731", "articleGroupId": 10, "articleGroupIdExtended": 32}`.
  - `test_product_to_row_fields_omits_missing`: a product with all three `None` gives `{}`.
  - Keep the `has_active_item` and `Product.from_api` tests, converting their row fixtures to the mobile shape.
- [ ] **Step 2: Run them.** `uv run pytest tests/api/test_models.py -q`. Expected: the new tests FAIL.
- [ ] **Step 3: Implement** the interfaces above. Remove `to_row_article` and its tests. Update the module and class docstrings to say "mobile shoppinglistservice dialect".
- [ ] **Step 4: Run them.** `uv run pytest tests/api/test_models.py -q`. Expected: PASS. Other test files may fail until Task 3; that's expected.
- [ ] **Step 5: Commit.** `git commit -m "refactor(api): parse ICA mobile shopping-list rows"`

### Task 2: Client on the mobile list service

**Files:**
- Modify: `custom_components/ica/api/const.py`, `custom_components/ica/api/client.py`
- Test: `tests/api/test_client.py`

**Interfaces:**
- Consumes: Task 1 models, `utc_timestamp()`.
- Produces:
  - `const.SHOPPING_LISTS_URL = f"{API_BASE}/sverige/digx/mobile/shoppinglistservice/v1/shoppinglists"`. Delete `SHOPPING_LIST_BASE` and its comment block.
  - `IcaClient.get_lists() -> list[ShoppingList]`: `GET SHOPPING_LISTS_URL`, reads `data["shoppingLists"]` (a missing key means an empty list).
  - `IcaClient.get_list(list_id) -> ShoppingList`: unchanged, filters `get_lists()`.
  - `IcaClient.add_item(list_id: str, text: str, fields: dict[str, Any] | None = None) -> None`: one `createdRows` row `{offlineId, productName: text, isStrikedOver: False, sourceId: -1, recipes: [], latestChange, **fields}`.
  - `IcaClient.update_item(list_id: str, item: ShoppingListItem, *, text=None, is_checked=None) -> None`: `{"changedRows": [item.to_updated_row(...)]}`.
  - `IcaClient.remove_item(list_id: str, item_id: str) -> None`: `{"deletedRows": [item_id]}`.
  - Private `_sync(list_id, payload) -> None`: `POST f"{SHOPPING_LISTS_URL}/{list_id}/sync"`, ignoring the response body.

- [ ] **Step 1: Write the failing tests** (aioresponses, capture the JSON body with a `CallbackResult` callback as existing tests do):
  - `test_get_lists_reads_envelope`: payload `{"shoppingLists": [<list from Task 1>]}` gives one list, `id == "L-1"`.
  - `test_get_lists_missing_envelope_key_is_empty`.
  - `test_add_item_product_syncs_created_row`: `add_item("L-1", "Mjölk", {"productEan": "731", "articleGroupId": 10, "articleGroupIdExtended": 32})` POSTs `…/L-1/sync`. The body has exactly the key `createdRows`, one row with `productName "Mjölk"`, `isStrikedOver False`, `sourceId -1`, `recipes []`, the three fields, and an `offlineId` that is upper-case and 36 characters long.
  - `test_add_item_free_text`: the row has no `productEan`, `articleGroupId` or `articleGroupIdExtended`.
  - `test_update_item_syncs_full_row`: `{"changedRows": [row]}` where the row equals the fixture except `isStrikedOver True` and a new `latestChange`.
  - `test_remove_item_syncs_deleted_row`: body `== {"deletedRows": ["R-1"]}`.
  - `test_sync_empty_body_is_ok`: 200 with no body raises nothing.
  - Replace or delete the web-only tests: `add_item_no_content_raises`, `update_item_puts_*`, `remove_item_deletes`, `remove_item_treats_404`. Keep the 401/refresh, gateway-block, server-error and article-group tests, pointing them at `SHOPPING_LISTS_URL`.
- [ ] **Step 2: Run them.** `uv run pytest tests/api/test_client.py -q`. Expected: the new tests FAIL.
- [ ] **Step 3: Implement** the interfaces above. Update the module and class docstrings.
- [ ] **Step 4: Run them.** `uv run pytest tests/api -q`. Expected: PASS.
- [ ] **Step 5: Commit.** `git commit -m "fix(api): use ICA mobile shoppinglistservice; the web list API is gone"`

### Task 3: Callers (services, to-do entity)

**Files:**
- Modify: `custom_components/ica/services.py`, `custom_components/ica/todo.py`
- Test: `tests/test_services.py`, `tests/test_todo.py`

**Interfaces:**
- Consumes: Task 2 signatures. `update_item` and `remove_item` now take `list_id` first. `add_item`'s third argument is `fields`. `Product.to_row_fields()` replaces `to_row_article()`.

- [ ] **Step 1: Update the tests to the new call shapes** (they fail first):
  - services: a known product calls `add_item(<list id>, "<name>", {"productEan": …, "articleGroupId": …, "articleGroupIdExtended": …})`. A lookup miss calls `add_item(<list id>, "Okänd vara <ean>", None)`.
  - to-do: checking item `R-1` calls `update_item(<coordinator.list_id>, <row R-1>, text=…, is_checked=True)`. Deleting calls `remove_item(<coordinator.list_id>, "R-1")` once per uid.
  - Convert every web-dialect row fixture (`text`, `isStriked`, `article.group`) to the mobile shape from Task 1.
- [ ] **Step 2: Run them.** `uv run pytest tests/test_services.py tests/test_todo.py -q`. Expected: FAIL on the call shapes.
- [ ] **Step 3: Implement.** In `services.py`, pass `product.to_row_fields()` as `fields`. In `todo.py`, pass `self.coordinator.list_id` to `update_item` and `remove_item`. Keep error mapping and refresh-in-`finally` unchanged.
- [ ] **Step 4: Run the gate.** Full pytest, ruff, format and mypy. Expected: all green, apart from `tests/test_init.py` and `tests/test_config_flow.py` fixtures still in web shape (if any). Convert those fixtures here as well.
- [ ] **Step 5: Commit.** `git commit -m "fix: pass the list id to row writes for the sync API"`

### Task 4: Repoint existing entries to the new list id at setup

**Files:**
- Modify: `custom_components/ica/__init__.py`, `custom_components/ica/strings.json`, `custom_components/ica/translations/en.json`, `custom_components/ica/translations/sv.json`
- Test: `tests/test_init.py`

**Interfaces:**
- Consumes: `IcaClient.get_lists()`, `CONF_LIST_ID`, `CONF_LIST_TITLE`.
- Produces: `async def _async_resolve_list_id(hass, entry, client) -> str` in `__init__.py`, called in `async_setup_entry` before the coordinator is built. The coordinator receives its return value.
  - If the stored id is among the fetched list ids, return it unchanged without writing the entry.
  - Otherwise, if exactly one list's title matches `CONF_LIST_TITLE` (case- and whitespace-insensitive), call `async_update_entry(entry, data={…, CONF_LIST_ID: new}, unique_id=new)`, log at INFO `"Repointed ICA list '%s' to its new id"`, and return the new id.
  - Zero or several matches raise `ConfigEntryError` with translation key `list_not_found` (placeholder `title`). EN text: "Shopping list '{title}' was not found on your ICA account. Remove and re-add the ICA integration." Add an equivalent Swedish string.
  - `IcaAuthError` raises `ConfigEntryAuthFailed`. Any other `IcaError` raises `ConfigEntryNotReady`.

- [ ] **Step 1: Write the failing tests** (patch `IcaClient.get_lists`):
  - `test_setup_keeps_known_list_id`: the entry is not updated, `unique_id` is unchanged, and the state is LOADED.
  - `test_setup_repoints_list_by_title`: the entry has `list_id "OLD-GUID"` and title `"Att handla"`, and the lists include `offlineId "L-1"` titled `" att handla "`. After setup, `entry.data[CONF_LIST_ID] == "L-1"`, `entry.unique_id == "L-1"`, and the state is LOADED.
  - `test_setup_repoint_no_match_is_setup_error`: `entry.state is ConfigEntryState.SETUP_ERROR`.
  - `test_setup_repoint_ambiguous_title_is_setup_error`: two lists titled "Att handla".
  - `test_setup_repoint_auth_error_triggers_reauth`: `get_lists` raises `IcaAuthError`, and a reauth flow is in progress (assert as the existing `test_setup_auth_error_triggers_reauth` does).
- [ ] **Step 2: Run them.** `uv run pytest tests/test_init.py -q`. Expected: the new tests FAIL.
- [ ] **Step 3: Implement** `_async_resolve_list_id` and the strings above.
- [ ] **Step 4: Run the gate.** Expected: all green.
- [ ] **Step 5: Docs and commit.** Add a short dated section to the spec, "2026-12-17: web list API removed; moved to mobile shoppinglistservice", naming the evidence above. Then `git commit -m "fix: repoint existing entries to the mobile list id by title"`.

### Task 5: Live verification (user, on real HA)

Not automatable: needs the user's account. Deploy with `./scripts/deploy.sh` on the branch, then check:
- [ ] The existing entry loads and the log shows `Repointed ICA list 'Att handla'` (or, for a new setup, the list picker shows both lists).
- [ ] `ica.scan_barcode` with a known EAN adds the product in the ICA app **in its correct category/aisle**.
- [ ] A lookup-miss EAN adds `Okänd vara <ean>`.
- [ ] Checking the item off in HA shows it struck through in the app and **still in its category**. This is the outstanding check from Phase 2.
- [ ] Renaming an item in HA renames it in the app; deleting removes it.
