"""SQLite memory backend using Python's built-in sqlite3 module."""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from openjarvis.core.events import EventType, get_event_bus
from openjarvis.core.registry import MemoryRegistry
from openjarvis.tools.storage._stubs import MemoryBackend, RetrievalResult

_WORD_RE = re.compile(r"[^\W_]+", flags=re.UNICODE)


def _check_fts5(conn: sqlite3.Connection) -> bool:
    """Return whether this SQLite build can create and query FTS5 tables."""
    try:
        conn.execute(
            "CREATE VIRTUAL TABLE temp.__openjarvis_fts5_probe "
            "USING fts5(content, source, tokenize='porter unicode61')"
        )
        conn.execute("DROP TABLE temp.__openjarvis_fts5_probe")
        return True
    except sqlite3.Error:
        return False


@MemoryRegistry.register("sqlite")
class SQLiteMemory(MemoryBackend):
    """Persistent searchable memory using Python's built-in sqlite3 module.

    Uses FTS5 when available and a token-search fallback otherwise. It does
    not require the optional openjarvis_rust extension.
    """

    backend_id: str = "sqlite"

    def __init__(self, db_path: str | Path = "") -> None:
        if not db_path:
            from openjarvis.core.config import DEFAULT_CONFIG_DIR

            db_path = DEFAULT_CONFIG_DIR / "memory.db"

        path = Path(db_path).expanduser() if str(db_path) != ":memory:" else None
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            db_path = path

        self._db_path = str(db_path)
        self._conn = sqlite3.connect(self._db_path, timeout=10, check_same_thread=False)
        self._conn.execute("PRAGMA busy_timeout=10000")
        self._lock = threading.RLock()
        self._closed = False
        self._has_fts5 = _check_fts5(self._conn)
        self._create_tables()

    def _ensure_open(self) -> None:
        if self._closed:
            raise RuntimeError("SQLite memory database is closed")

    def _create_tables(self) -> None:
        """Create the document table and maintain a compatible FTS index."""
        with self._conn:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS documents (
                    id TEXT PRIMARY KEY,
                    content TEXT NOT NULL,
                    source TEXT NOT NULL DEFAULT '',
                    metadata TEXT NOT NULL DEFAULT '{}',
                    created_at REAL NOT NULL
                )
                """
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_documents_source ON documents(source)"
            )

            if self._db_path != ":memory:":
                try:
                    self._conn.execute("PRAGMA journal_mode=WAL")
                except sqlite3.Error:
                    # WAL is an optimization; some filesystems do not support it.
                    pass

            if not self._has_fts5:
                return

            row = self._conn.execute(
                "SELECT sql FROM sqlite_master "
                "WHERE type='table' AND name='documents_fts'"
            ).fetchone()
            sql = (row[0] or "").lower() if row else ""
            columns = [
                item[1]
                for item in self._conn.execute("PRAGMA table_info(documents_fts)")
            ] if row else []
            needs_migration = bool(row) and (
                columns[:2] != ["content", "source"]
                or "unicode61" not in sql
                or "porter" not in sql
            )
            if needs_migration:
                self._conn.execute("DROP TABLE documents_fts")

            self._conn.execute(
                """
                CREATE VIRTUAL TABLE IF NOT EXISTS documents_fts
                USING fts5(content, source, tokenize='porter unicode61')
                """
            )

            document_count = self._conn.execute(
                "SELECT COUNT(*) FROM documents"
            ).fetchone()[0]
            fts_count = self._conn.execute(
                "SELECT COUNT(*) FROM documents_fts"
            ).fetchone()[0]
            if needs_migration or document_count != fts_count:
                self._conn.execute("DELETE FROM documents_fts")
                self._conn.execute(
                    "INSERT INTO documents_fts(rowid, content, source) "
                    "SELECT rowid, content, source FROM documents"
                )

    @staticmethod
    def _metadata_json(metadata: Optional[Dict[str, Any]]) -> str:
        return json.dumps(metadata if metadata is not None else {})

    @staticmethod
    def _words(text: str) -> List[str]:
        return _WORD_RE.findall(text.casefold())

    @staticmethod
    def _to_result(content: str, source: str, metadata: str, score: float) -> RetrievalResult:
        try:
            parsed = json.loads(metadata or "{}")
        except (TypeError, json.JSONDecodeError):
            parsed = {}
        return RetrievalResult(
            content=content,
            score=score,
            source=source or "",
            metadata=parsed if isinstance(parsed, dict) else {},
        )

    def _publish_store(self, doc_ids: List[str], source: str) -> None:
        bus = get_event_bus()
        for doc_id in doc_ids:
            bus.publish(
                EventType.MEMORY_STORE,
                {"backend": self.backend_id, "doc_id": doc_id, "source": source},
            )

    def store(
        self,
        content: str,
        *,
        source: str = "",
        metadata: Optional[Dict[str, Any]] = None,
    ) -> str:
        """Persist content and return its UUID."""
        doc_id = str(uuid.uuid4())
        with self._lock:
            self._ensure_open()
            with self._conn:
                self._conn.execute(
                    "INSERT INTO documents(id, content, source, metadata, created_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (doc_id, content, source, self._metadata_json(metadata), time.time()),
                )
                rowid = self._conn.execute(
                    "SELECT rowid FROM documents WHERE id = ?", (doc_id,)
                ).fetchone()[0]
                if self._has_fts5:
                    self._conn.execute(
                        "INSERT INTO documents_fts(rowid, content, source) VALUES (?, ?, ?)",
                        (rowid, content, source),
                    )
        self._publish_store([doc_id], source)
        return doc_id

    def replace_source(
        self,
        source: str,
        documents: List[tuple[str, Optional[Dict[str, Any]]]],
    ) -> List[str]:
        """Atomically replace every document associated with a source."""
        doc_ids: List[str] = []
        with self._lock:
            self._ensure_open()
            with self._conn:
                if self._has_fts5:
                    self._conn.execute(
                        "DELETE FROM documents_fts WHERE rowid IN "
                        "(SELECT rowid FROM documents WHERE source = ?)",
                        (source,),
                    )
                self._conn.execute("DELETE FROM documents WHERE source = ?", (source,))
                for content, metadata in documents:
                    doc_id = str(uuid.uuid4())
                    cursor = self._conn.execute(
                        "INSERT INTO documents(id, content, source, metadata, created_at) "
                        "VALUES (?, ?, ?, ?, ?)",
                        (
                            doc_id,
                            content,
                            source,
                            self._metadata_json(metadata),
                            time.time(),
                        ),
                    )
                    if self._has_fts5:
                        self._conn.execute(
                            "INSERT INTO documents_fts(rowid, content, source) "
                            "VALUES (?, ?, ?)",
                            (cursor.lastrowid, content, source),
                        )
                    doc_ids.append(doc_id)
        self._publish_store(doc_ids, source)
        return doc_ids

    def retrieve(
        self,
        query: str,
        *,
        top_k: int = 5,
        **kwargs: Any,
    ) -> List[RetrievalResult]:
        """Search using FTS5 BM25, or a built-in token-overlap fallback."""
        del kwargs
        words = self._words(query)
        limit = max(0, int(top_k))
        if not words or limit == 0:
            return []

        with self._lock:
            self._ensure_open()
            if self._has_fts5:
                # Quoting individual tokens prevents punctuation or FTS operators
                # in user queries from changing the MATCH expression.
                fts_query = " OR ".join(f'"{word}"' for word in words)
                rows = self._conn.execute(
                    """
                    SELECT d.content, d.source, d.metadata,
                           bm25(documents_fts, 1.0, 0.5) * -1.0 AS score
                    FROM documents_fts
                    JOIN documents AS d ON d.rowid = documents_fts.rowid
                    WHERE documents_fts MATCH ?
                    ORDER BY bm25(documents_fts, 1.0, 0.5)
                    LIMIT ?
                    """,
                    (fts_query, limit),
                ).fetchall()
                results = [
                    self._to_result(content, source, metadata, float(score or 0.0))
                    for content, source, metadata, score in rows
                ]
            else:
                query_words = set(words)
                rows = self._conn.execute(
                    "SELECT content, source, metadata FROM documents"
                ).fetchall()
                scored = []
                for content, source, metadata in rows:
                    content_words = self._words(f"{content} {source}")
                    score = sum(1 for word in content_words if word in query_words)
                    if score:
                        scored.append((score, content, source, metadata))
                scored.sort(key=lambda item: item[0], reverse=True)
                results = [
                    self._to_result(content, source, metadata, float(score))
                    for score, content, source, metadata in scored[:limit]
                ]

        get_event_bus().publish(
            EventType.MEMORY_RETRIEVE,
            {"backend": self.backend_id, "query": query, "num_results": len(results)},
        )
        return results

    def delete(self, doc_id: str) -> bool:
        """Delete one document by UUID and report whether it existed."""
        with self._lock:
            self._ensure_open()
            with self._conn:
                row = self._conn.execute(
                    "SELECT rowid FROM documents WHERE id = ?", (doc_id,)
                ).fetchone()
                if row is None:
                    return False
                if self._has_fts5:
                    self._conn.execute(
                        "DELETE FROM documents_fts WHERE rowid = ?", (row[0],)
                    )
                self._conn.execute("DELETE FROM documents WHERE id = ?", (doc_id,))
                return True

    def clear(self) -> None:
        """Remove all stored documents and their search index entries."""
        with self._lock:
            self._ensure_open()
            with self._conn:
                if self._has_fts5:
                    self._conn.execute("DELETE FROM documents_fts")
                self._conn.execute("DELETE FROM documents")

    def count(self) -> int:
        """Return the number of stored documents."""
        with self._lock:
            self._ensure_open()
            row = self._conn.execute("SELECT COUNT(*) FROM documents").fetchone()
            return int(row[0])

    def close(self) -> None:
        """Close the database connection; safe to call more than once."""
        with self._lock:
            if not self._closed:
                self._conn.close()
                self._closed = True


__all__ = ["SQLiteMemory"]
