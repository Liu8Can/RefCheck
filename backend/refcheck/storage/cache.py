"""SQLite 本地持久化缓存：查过的条目秒出结果。

缓存键含引擎版本号，评分规则升级后旧缓存自动失效，不会读到缺字段的旧结果。
只缓存 verified / partial；not_found 不缓存，避免把一次网络抖动
误判的「未找到」永久钉死。
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
from pathlib import Path

from .. import __version__
from ..engine.scoring import normalize
from ..models import (
    AuthorPair,
    CheckResult,
    FieldScores,
    ParsedReference,
)


def cache_key(ref: ParsedReference) -> str:
    basis = ref.doi.lower() if ref.doi else normalize(ref.title)
    raw = f"{__version__}|{basis}|{ref.year or ''}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _result_from_dict(data: dict, index: int, raw: str, parsed: ParsedReference):
    return CheckResult(
        index=index,
        raw=raw,
        parsed=parsed,
        status=data["status"],
        confidence=data["confidence"],
        scores=FieldScores(**data["scores"]),
        author_pairs=[AuthorPair(**p) for p in data["author_pairs"]],
        source=data["source"],
        doi=data["doi"],
        found_title=data["found_title"],
        found_authors=data["found_authors"],
        found_year=data["found_year"],
        found_journal=data["found_journal"],
        url=data["url"],
        mismatches=data["mismatches"],
        retracted=data["retracted"],
        corrected_reference=data["corrected_reference"],
        from_cache=True,
    )


class ResultCache:
    def __init__(self, path: str | Path | None = None) -> None:
        if path is None:
            path = Path.home() / ".refcheck" / "cache.sqlite3"
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        with self._lock, self._conn:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS results (
                    cache_key TEXT PRIMARY KEY,
                    payload   TEXT NOT NULL,
                    created_at REAL NOT NULL
                )
                """
            )

    def get(
        self, ref: ParsedReference, index: int
    ) -> CheckResult | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT payload FROM results WHERE cache_key = ?",
                (cache_key(ref),),
            ).fetchone()
        if not row:
            return None
        try:
            return _result_from_dict(json.loads(row[0]), index, ref.raw, ref)
        except (KeyError, TypeError, ValueError):
            return None  # 旧格式缓存损坏时当未命中，不报错

    def put(self, ref: ParsedReference, result: CheckResult) -> None:
        if result.status not in ("verified", "partial"):
            return
        payload = json.dumps(result.to_dict(), ensure_ascii=False)
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT OR REPLACE INTO results VALUES (?, ?, ?)",
                (cache_key(ref), payload, time.time()),
            )

    def clear(self) -> None:
        with self._lock, self._conn:
            self._conn.execute("DELETE FROM results")

    def close(self) -> None:
        with self._lock:
            self._conn.close()
