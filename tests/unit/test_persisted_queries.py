"""Tests for persisted query hashes and the query text fallback.

Tests verify:
1. Seed hashes are used by default and recorded hashes override them
2. Cache persistence, reloading and stale marking
3. Recording hashes from a browser session's GraphQL requests
4. Integration: a stale hash falls back to the query text
"""

import json
import time

import pytest
import respx
from httpx import Response

from texas_grocery_mcp.clients.persisted_queries import (
    PersistedQueryManager,
    hashes_from_request_body,
    record_persisted_queries,
    save_recorded_queries,
)

# ─── Fixtures ──────────────────────────────────────────────────────────────────


SEED_HASHES = {
    "cartEstimated": "aaa111111111111111111111111111111111111111111111111111111111aaaa",
    "cartItemV2": "bbb222222222222222222222222222222222222222222222222222222222bbbb",
    "StoreSearch": "ccc333333333333333333333333333333333333333333333333333333333cccc",
}


@pytest.fixture
def cache_file(tmp_path):
    """Temporary cache file path."""
    return tmp_path / "pq_cache.json"


@pytest.fixture
def manager(cache_file):
    """Fresh manager with seed hashes and a temp cache file."""
    return PersistedQueryManager(seed_hashes=SEED_HASHES, cache_path=cache_file)


# ─── Hash Lookup Tests ─────────────────────────────────────────────────────────


def test_get_hash_returns_seed_when_no_discovered(manager):
    """get_hash should return the seed hash when nothing is discovered."""
    assert manager.get_hash("cartEstimated") == SEED_HASHES["cartEstimated"]
    assert manager.get_hash("cartItemV2") == SEED_HASHES["cartItemV2"]


def test_get_hash_returns_none_for_unknown_operation(manager):
    """get_hash should return None for operations not in seed."""
    assert manager.get_hash("nonExistentOp") is None


def test_get_hash_prefers_discovered_over_seed(manager):
    """Discovered hashes should override seed hashes."""
    fresh_hash = "ddd444444444444444444444444444444444444444444444444444444444dddd"
    manager.update_hash("cartEstimated", fresh_hash)

    assert manager.get_hash("cartEstimated") == fresh_hash
    assert manager.get_hash("cartEstimated") != SEED_HASHES["cartEstimated"]


def test_all_hashes_merges_discovered_and_seed(manager):
    """all_hashes should merge discovered over seed."""
    fresh = "eee555555555555555555555555555555555555555555555555555555555eeee"
    manager.update_hash("cartEstimated", fresh)

    merged = manager.all_hashes
    assert merged["cartEstimated"] == fresh
    assert merged["cartItemV2"] == SEED_HASHES["cartItemV2"]  # seed still there
    assert merged["StoreSearch"] == SEED_HASHES["StoreSearch"]


# ─── Hash Update Tests ─────────────────────────────────────────────────────────


def test_update_hash_persists_to_disk(manager, cache_file):
    """update_hash should save to the cache file."""
    fresh = "fff666666666666666666666666666666666666666666666666666666666ffff"
    manager.update_hash("cartItemV2", fresh)

    assert cache_file.exists()
    data = json.loads(cache_file.read_text())
    assert "cartItemV2" in data["hashes"]
    assert data["hashes"]["cartItemV2"] == fresh


def test_update_hash_ignores_unknown_operations(manager):
    """update_hash should ignore operations not in the seed."""
    manager.update_hash("randomOp", "a" * 64)
    assert "randomOp" not in manager.all_hashes


def test_update_hashes_bulk_update(manager):
    """update_hashes should update multiple hashes at once."""
    fresh1 = "1" * 64
    fresh2 = "2" * 64

    count = manager.update_hashes({
        "cartEstimated": fresh1,
        "cartItemV2": fresh2,
        "unknownOp": "3" * 64,  # Should be ignored
    })

    assert count == 2  # Only 2 known operations updated
    assert manager.get_hash("cartEstimated") == fresh1
    assert manager.get_hash("cartItemV2") == fresh2


# ─── Cache Persistence Tests ───────────────────────────────────────────────────


def test_cache_loads_from_disk(cache_file):
    """Manager should load discovered hashes from cache on init."""
    # Write a cache file
    cache_data = {
        "hashes": {"cartEstimated": "9" * 64},
        "last_discovery": time.time(),
    }
    cache_file.parent.mkdir(parents=True, exist_ok=True)
    cache_file.write_text(json.dumps(cache_data))

    # Create a new manager that should load the cache
    mgr = PersistedQueryManager(seed_hashes=SEED_HASHES, cache_path=cache_file)

    assert mgr.get_hash("cartEstimated") == "9" * 64
    assert mgr.is_cache_fresh()


def test_cache_freshness_check(manager):
    """is_cache_fresh should return False for empty cache."""
    assert not manager.is_cache_fresh()

    manager.update_hash("cartEstimated", "7" * 64)
    manager._last_discovery = time.time()
    assert manager.is_cache_fresh()


def test_cache_corrupt_file_is_handled(cache_file):
    """Corrupt cache file should not crash."""
    cache_file.parent.mkdir(parents=True, exist_ok=True)
    cache_file.write_text("NOT VALID JSON {{{")

    mgr = PersistedQueryManager(seed_hashes=SEED_HASHES, cache_path=cache_file)
    # Should fall back to seed hashes
    assert mgr.get_hash("cartEstimated") == SEED_HASHES["cartEstimated"]


# ─── JS Bundle Scanning Tests ──────────────────────────────────────────────────


def test_cache_ignores_malformed_hashes(cache_file):
    """A malformed cached hash must not be sent; the seed is used instead."""
    cache_file.write_text(json.dumps({"hashes": {"cartEstimated": "coffee" + "0" * 58}}))
    mgr = PersistedQueryManager(seed_hashes=SEED_HASHES, cache_path=cache_file)
    assert mgr.get_hash("cartEstimated") == SEED_HASHES["cartEstimated"]


def test_update_hashes_ignores_malformed_hashes(manager):
    assert manager.update_hashes({"cartEstimated": "not-a-hash"}) == 0
    assert manager.get_hash("cartEstimated") == SEED_HASHES["cartEstimated"]


# ─── Stale Hashes ──────────────────────────────────────────────────────────────


def test_mark_stale_hides_hash_until_a_new_one_is_recorded(manager, cache_file):
    manager.mark_stale("cartEstimated")
    assert manager.get_hash("cartEstimated") is None
    assert manager.get_hash("cartItemV2") == SEED_HASHES["cartItemV2"]

    # Persisted: a new manager also skips it
    again = PersistedQueryManager(seed_hashes=SEED_HASHES, cache_path=cache_file)
    assert again.get_hash("cartEstimated") is None

    manager.update_hash("cartEstimated", "4" * 64)
    assert manager.get_hash("cartEstimated") == "4" * 64


def test_manager_reloads_when_cache_file_changes(manager, cache_file):
    """Hashes saved by a session refresh reach a manager created earlier."""
    assert manager.get_hash("cartEstimated") == SEED_HASHES["cartEstimated"]

    other = PersistedQueryManager(seed_hashes=SEED_HASHES, cache_path=cache_file)
    other.update_hash("cartEstimated", "5" * 64)

    assert manager.get_hash("cartEstimated") == "5" * 64


# ─── Recording From a Browser Session ──────────────────────────────────────────


def _pq_body(op, hash_value):
    return {
        "operationName": op,
        "variables": {},
        "extensions": {"persistedQuery": {"version": 1, "sha256Hash": hash_value}},
    }


def test_hashes_from_request_body_single_and_batched():
    assert hashes_from_request_body(json.dumps(_pq_body("cartEstimated", "6" * 64))) == {
        "cartEstimated": "6" * 64
    }
    batch = [_pq_body("ShopNavigation", "7" * 64), _pq_body("alertEntryPoint", "8" * 64)]
    assert hashes_from_request_body(json.dumps(batch)) == {
        "ShopNavigation": "7" * 64,
        "alertEntryPoint": "8" * 64,
    }


@pytest.mark.parametrize(
    "body",
    [
        None,
        "",
        "not json",
        json.dumps({"operationName": "q", "query": "query q { a }"}),
        json.dumps(_pq_body("cartEstimated", "short")),
        json.dumps([1, "x"]),
    ],
)
def test_hashes_from_request_body_ignores_other_requests(body):
    assert hashes_from_request_body(body) == {}


class _FakeRequest:
    def __init__(self, url, body, method="POST"):
        self.url = url
        self.post_data = body
        self.method = method


class _FakeContext:
    def __init__(self):
        self.handlers = []

    def on(self, event, handler):
        assert event == "request"
        self.handlers.append(handler)

    def send(self, request):
        for handler in self.handlers:
            handler(request)


def test_record_and_save_hashes_from_a_browser_context(cache_file):
    from texas_grocery_mcp.clients.graphql import PERSISTED_QUERIES

    context = _FakeContext()
    record_persisted_queries(context)
    context.send(_FakeRequest("https://www.heb.com/graphql", json.dumps(
        _pq_body("cartEstimated", "9" * 64))))
    context.send(_FakeRequest("https://www.heb.com/graphql?x=1", json.dumps(
        _pq_body("notALibraryOp", "a" * 64))))
    context.send(_FakeRequest("https://www.heb.com/other", json.dumps(
        _pq_body("cartItemV2", "b" * 64))))
    context.send(_FakeRequest("https://www.heb.com/graphql", None, method="GET"))

    assert save_recorded_queries(context, cache_path=cache_file) == 1
    mgr = PersistedQueryManager(PERSISTED_QUERIES, cache_path=cache_file)
    assert mgr.get_hash("cartEstimated") == "9" * 64
    assert mgr.get_hash("cartItemV2") == PERSISTED_QUERIES["cartItemV2"]

    # Saving again has nothing left to save
    assert save_recorded_queries(context, cache_path=cache_file) == 0


def test_recording_survives_a_bad_request_object(cache_file):
    class Broken:
        method = "POST"
        url = "https://www.heb.com/graphql"

        @property
        def post_data(self):
            raise RuntimeError("body unavailable")

    context = _FakeContext()
    record_persisted_queries(context)
    context.send(Broken())
    assert save_recorded_queries(context, cache_path=cache_file) == 0


# ─── GraphQL Client Integration Tests ──────────────────────────────────────────


NOT_FOUND = {
    "data": None,
    "errors": [{"message": "PersistedQueryNotFound",
                "extensions": {"code": "PERSISTED_QUERY_NOT_FOUND"}}],
}


def _client_with_cache(cache_file):
    from texas_grocery_mcp.clients.graphql import PERSISTED_QUERIES, HEBGraphQLClient

    client = HEBGraphQLClient()
    client._pq_manager = PersistedQueryManager(PERSISTED_QUERIES, cache_path=cache_file)
    return client


@pytest.mark.asyncio
@respx.mock
async def test_stale_hash_falls_back_to_query_text(cache_file):
    """A stale hash is marked stale and the query text is sent instead."""
    from texas_grocery_mcp.clients.queries import QUERY_TEXT

    client = _client_with_cache(cache_file)
    sent = []

    def responder(request):
        body = json.loads(request.content)
        sent.append(body)
        if "query" in body:
            return Response(200, json={"data": {"cartV2": {"id": "c1"}}})
        return Response(200, json=NOT_FOUND)

    respx.post(host="www.heb.com", path="/graphql").mock(side_effect=responder)

    result = await client._execute_persisted_query("cartEstimated", {"userIsLoggedIn": True})

    assert result == {"cartV2": {"id": "c1"}}
    assert "extensions" in sent[0]
    assert sent[1]["query"] == QUERY_TEXT["cartEstimated"]
    assert sent[1]["operationName"] == "cartEstimated"
    assert "extensions" not in sent[1]

    # The stale hash is not tried again
    sent.clear()
    await client._execute_persisted_query("cartEstimated", {"userIsLoggedIn": True})
    assert len(sent) == 1 and "query" in sent[0]


@pytest.mark.asyncio
@respx.mock
async def test_query_text_uses_the_document_operation_name(cache_file):
    """StoreSearch is sent as HEB's StorePickerSearch document."""
    client = _client_with_cache(cache_file)
    client._pq_manager.mark_stale("StoreSearch")
    sent = []

    def responder(request):
        sent.append(json.loads(request.content))
        return Response(200, json={"data": {"searchStoresByAddress": {"stores": []}}})

    respx.post(host="www.heb.com", path="/graphql").mock(side_effect=responder)
    await client._execute_persisted_query("StoreSearch", {"address": "78132", "radius": 25})

    assert len(sent) == 1
    assert sent[0]["operationName"] == "StorePickerSearch"


@pytest.mark.asyncio
@respx.mock
async def test_malformed_hash_400_falls_back_to_query_text(cache_file):
    """HEB answers an unreadable hash with HTTP 400 MISSING_QUERY_STRING."""
    client = _client_with_cache(cache_file)
    calls = []

    def responder(request):
        body = json.loads(request.content)
        calls.append(body)
        if "query" in body:
            return Response(200, json={"data": {"cartV2": {"id": "c1"}}})
        return Response(400, json={"errors": [{"message": "Must provide query string.",
                                               "extensions": {"code": "MISSING_QUERY_STRING"}}]})

    respx.post(host="www.heb.com", path="/graphql").mock(side_effect=responder)
    result = await client._execute_persisted_query("cartEstimated", {"userIsLoggedIn": True})

    assert result == {"cartV2": {"id": "c1"}}
    assert len(calls) == 2


@pytest.mark.asyncio
@respx.mock
async def test_query_validation_error_is_a_graphql_error(cache_file):
    """A 400 for a rejected query raises GraphQLError, not an HTTP error."""
    from texas_grocery_mcp.clients.graphql import GraphQLError

    client = _client_with_cache(cache_file)
    client._pq_manager.mark_stale("cartItemV2")
    respx.post(host="www.heb.com", path="/graphql").mock(
        return_value=Response(400, json={"errors": [{"message": "missing variable `$skuId`"}]})
    )
    with pytest.raises(GraphQLError, match="skuId"):
        await client._execute_persisted_query("cartItemV2", {"productId": "1"})


@pytest.mark.asyncio
@respx.mock
async def test_stale_hash_without_query_text_raises_clear_error(cache_file):
    from texas_grocery_mcp.clients.graphql import PersistedQueryNotFoundError

    client = _client_with_cache(cache_file)
    respx.post(host="www.heb.com", path="/graphql").mock(
        return_value=Response(200, json=NOT_FOUND)
    )
    with pytest.raises(PersistedQueryNotFoundError):
        await client._execute_persisted_query("alertEntryPoint", {})


def test_query_text_covers_the_cart_coupon_and_store_operations():
    from texas_grocery_mcp.clients.graphql import _document_name
    from texas_grocery_mcp.clients.queries import QUERY_TEXT

    expected = {
        "cartEstimated": "cartEstimated",
        "cartItemV2": "cartItemV2",
        "CouponClip": "CouponClip",
        "StoreSearch": "StorePickerSearch",
    }
    for op, document in expected.items():
        assert _document_name(QUERY_TEXT[op]) == document
