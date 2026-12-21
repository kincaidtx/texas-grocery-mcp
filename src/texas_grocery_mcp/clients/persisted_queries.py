"""Persisted query hashes, recorded from HEB's own pages.

HEB's site sends GraphQL as Apollo persisted queries: a SHA-256 hash in place
of the query text. The hashes change whenever HEB ships new frontend code, and
the site works them out in the browser at run time, so they cannot be read
from its JavaScript bundles.

The library keeps them current in two ways:

1. Every browser session refresh records the hashes the site's own pages send
   (``record_persisted_queries`` / ``save_recorded_queries``) and caches them.
2. When a hash is unknown or stale, the client sends the query text from
   ``queries.py`` instead. HEB's server accepts plain queries, so a stale hash
   costs one extra request rather than a failure.
"""

from __future__ import annotations

import json
import logging
import re
import time
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

# Default cache file location (next to auth.json)
_DEFAULT_CACHE_PATH = Path.home() / ".texas-grocery-mcp" / "persisted_query_cache.json"

# How long recorded hashes are considered fresh (24 hours)
_CACHE_TTL_SECONDS = 86400

_HASH_RE = re.compile(r"[a-f0-9]{64}")


def _valid_hash(value: Any) -> bool:
    return isinstance(value, str) and _HASH_RE.fullmatch(value) is not None


class PersistedQueryManager:
    """Hash lookup for persisted queries: recorded hashes first, then seeds.

    A hash the server rejected is marked stale and not offered again until a
    different hash is recorded for that operation. The cache file is re-read
    when it changes, so hashes recorded by a session refresh reach a client
    that was created earlier.
    """

    def __init__(
        self,
        seed_hashes: dict[str, str],
        cache_path: Path | None = None,
    ):
        self._seed_hashes = dict(seed_hashes)
        self._cache_path = cache_path or _DEFAULT_CACHE_PATH
        self._discovered: dict[str, str] = {}
        self._stale: set[str] = set()
        self._last_discovery: float = 0.0
        self._cache_mtime: float | None = None
        self._load_cache()

    def get_hash(self, operation_name: str) -> str | None:
        """Best known hash for an operation, or None if none is usable."""
        self._reload_if_changed()
        candidate = self._discovered.get(operation_name) or self._seed_hashes.get(operation_name)
        if candidate is None or candidate in self._stale:
            return None
        return candidate

    def update_hash(self, operation_name: str, hash_value: str) -> None:
        """Record one hash and persist it."""
        self.update_hashes({operation_name: hash_value})

    def update_hashes(self, hashes: dict[str, str]) -> int:
        """Record hashes for known operations and persist them.

        Returns:
            Number of hashes recorded (unknown operations and malformed
            hashes are ignored).
        """
        self._reload_if_changed()
        count = 0
        for name, value in hashes.items():
            if name not in self._seed_hashes or not _valid_hash(value):
                continue
            old = self._discovered.get(name)
            if old != value:
                logger.info(
                    "Persisted query hash for %s: %s... -> %s...",
                    name,
                    (old or "none")[:12],
                    value[:12],
                )
            self._discovered[name] = value
            self._stale.discard(value)
            count += 1
        if count:
            self._last_discovery = time.time()
            self._save_cache()
        return count

    def mark_stale(self, operation_name: str) -> None:
        """Stop offering the operation's current hash (the server rejected it)."""
        self._reload_if_changed()
        current = self._discovered.get(operation_name) or self._seed_hashes.get(operation_name)
        if current and current not in self._stale:
            logger.info("Persisted query hash for %s is stale", operation_name)
            self._stale.add(current)
            self._save_cache()

    @property
    def all_hashes(self) -> dict[str, str]:
        """The merged hash mapping (recorded overrides seed), stale ones included."""
        merged = dict(self._seed_hashes)
        merged.update(self._discovered)
        return merged

    def is_cache_fresh(self, max_age_seconds: int = _CACHE_TTL_SECONDS) -> bool:
        """Whether hashes were recorded within ``max_age_seconds``."""
        if not self._discovered:
            return False
        return (time.time() - self._last_discovery) < max_age_seconds

    def _file_mtime(self) -> float | None:
        try:
            return self._cache_path.stat().st_mtime
        except OSError:
            return None

    def _reload_if_changed(self) -> None:
        if self._file_mtime() != self._cache_mtime:
            self._load_cache()

    def _load_cache(self) -> None:
        self._cache_mtime = self._file_mtime()
        if self._cache_mtime is None:
            return
        try:
            data = json.loads(self._cache_path.read_text())
        except (json.JSONDecodeError, OSError) as e:
            logger.warning("Failed to load hash cache: %s", e)
            return
        if not isinstance(data, dict):
            return
        hashes = data.get("hashes") or {}
        self._discovered = {
            k: v for k, v in hashes.items() if isinstance(k, str) and _valid_hash(v)
        }
        self._stale = {h for h in data.get("stale") or [] if _valid_hash(h)}
        self._last_discovery = float(data.get("last_discovery") or 0.0)

    def _save_cache(self) -> None:
        try:
            self._cache_path.parent.mkdir(parents=True, exist_ok=True)
            self._cache_path.write_text(
                json.dumps(
                    {
                        "hashes": self._discovered,
                        "stale": sorted(self._stale),
                        "last_discovery": self._last_discovery,
                    },
                    indent=2,
                )
            )
            self._cache_mtime = self._file_mtime()
        except OSError as e:
            logger.warning("Failed to save hash cache: %s", e)


# ─── Recording hashes from a browser session ──────────────────────────────────

_recorded: dict[int, dict[str, str]] = {}


def hashes_from_request_body(body: str | None) -> dict[str, str]:
    """Operation name → hash for each persisted query in a GraphQL POST body."""
    if not body:
        return {}
    try:
        data = json.loads(body)
    except (json.JSONDecodeError, TypeError):
        return {}
    found: dict[str, str] = {}
    for item in data if isinstance(data, list) else [data]:
        if not isinstance(item, dict):
            continue
        name = item.get("operationName")
        ext = item.get("extensions")
        pq = ext.get("persistedQuery") if isinstance(ext, dict) else None
        value = pq.get("sha256Hash") if isinstance(pq, dict) else None
        if isinstance(name, str) and _valid_hash(value):
            found[name] = value
    return found


def record_persisted_queries(context: Any) -> None:
    """Record the persisted query hashes a Playwright browser context sends.

    Call ``save_recorded_queries(context)`` once the pages have loaded.
    """
    found = _recorded.setdefault(id(context), {})

    def on_request(request: Any) -> None:
        try:
            if request.method != "POST" or not request.url.split("?")[0].endswith("/graphql"):
                return
            found.update(hashes_from_request_body(request.post_data))
        except Exception:  # never let recording break a session refresh
            logger.debug("Could not read a GraphQL request", exc_info=True)

    context.on("request", on_request)


def save_recorded_queries(context: Any, cache_path: Path | None = None) -> int:
    """Cache the hashes recorded for ``context``; returns how many were saved."""
    found = _recorded.pop(id(context), {})
    if not found:
        return 0
    from texas_grocery_mcp.clients.graphql import PERSISTED_QUERIES

    count = PersistedQueryManager(PERSISTED_QUERIES, cache_path).update_hashes(found)
    logger.info("Recorded %d persisted query hash(es) from the browser session", count)
    return count
