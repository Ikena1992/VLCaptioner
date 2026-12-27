"""SQLite-backed caches shared by the Danbooru processing scripts."""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterable
from contextlib import closing
from itertools import islice
from pathlib import Path

from cache_seed import ensure_runtime_cache


class TagCategoryCache:
    def __init__(self, database_path: str | Path):
        self.database_path = ensure_runtime_cache(database_path)
        self._initialize()

    def _initialize(self) -> None:
        with closing(sqlite3.connect(self.database_path)) as database, database:
            database.execute("PRAGMA journal_mode=WAL")
            database.execute(
                "CREATE TABLE IF NOT EXISTS tag_categories ("
                "tag TEXT PRIMARY KEY, category INTEGER)"
            )

    def get(self, tag: str, default=None):
        return self.get_many((tag,)).get(tag, default)

    def get_many(self, tags: Iterable[str]) -> dict[str, int]:
        """Return confirmed categories keyed by the original input spellings."""
        hits = {}
        source = iter(tags)
        with closing(sqlite3.connect(self.database_path)) as database:
            # Keep both the expanded key set and SQL parameter count bounded.
            limit = 900  # Older SQLite builds allow only 999 variables.
            if hasattr(database, "getlimit"):
                limit = min(limit, database.getlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER))
            while batch := tuple(islice(source, 512)):
                spellings = {tag: self._candidate_keys(tag) for tag in batch}
                keys = iter({key for variants in spellings.values() for key in variants})
                rows = {}
                while params := tuple(islice(keys, limit)):
                    placeholders = ",".join("?" * len(params))
                    rows.update(database.execute(
                        f"SELECT tag, category FROM tag_categories WHERE tag IN ({placeholders}) "
                        "AND category IS NOT NULL", params,
                    ))
                for tag, variants in spellings.items():
                    # Preserve candidate order regardless of SQL row order. A
                    # confirmed character wins over conflicting legacy spellings.
                    matches = [rows[key] for key in variants if key in rows]
                    if matches:
                        hits[tag] = 4 if 4 in matches else matches[0]
        return hits

    @staticmethod
    def _candidate_keys(tag: str) -> tuple[str, ...]:
        """Handle escaped TXT tags and normal cache spelling differences."""
        raw = tag.strip()
        unescaped = raw.replace(r"\(", "(").replace(r"\)", ")")
        canonical = normalize_cache_key(raw)
        canonical_danbooru = canonical.replace(" ", "_")
        candidates = (
            raw, unescaped, raw.lower(), unescaped.lower(),
            canonical, canonical_danbooru,
        )
        return tuple(dict.fromkeys(candidates))

    def __contains__(self, tag: str) -> bool:
        return self.get(tag, None) is not None

    def __getitem__(self, tag: str):
        value = self.get(tag, None)
        if value is None:
            raise KeyError(tag)
        return value

    def __setitem__(self, tag: str, category) -> None:
        with closing(sqlite3.connect(self.database_path)) as database, database:
            database.execute(
                "INSERT OR REPLACE INTO tag_categories(tag, category) VALUES (?, ?)",
                (normalize_cache_key(tag), category),
            )

    def add_missing_categories(self, categories):
        """Learn tag types in one transaction without replacing known categories."""
        with closing(sqlite3.connect(self.database_path)) as database, database:
            database.executemany(
                "INSERT INTO tag_categories(tag, category) VALUES (?, ?) "
                "ON CONFLICT(tag) DO UPDATE SET category=excluded.category "
                "WHERE tag_categories.category IS NULL",
                ((normalize_cache_key(tag), category) for tag, category in categories),
            )

    def pop(self, tag: str, default=None):
        value = self.get(tag, default)
        with closing(sqlite3.connect(self.database_path)) as database, database:
            database.executemany(
                "DELETE FROM tag_categories WHERE tag = ?",
                [(key,) for key in self._candidate_keys(tag)],
            )
        return value

def normalize_cache_key(tag: str) -> str:
    """Return one shared key for equivalent Danbooru/TXT tag spellings."""
    tag = tag.strip().lower()
    tag = tag.replace(r"\(", "(").replace(r"\)", ")")
    tag = tag.replace("_", " ")
    return re.sub(r"\s+", " ", tag)
