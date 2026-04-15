from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
import sqlite3


@dataclass(frozen=True)
class Memo:
    id: int
    session_id: str
    role_id: str
    kind: str
    content: str
    created_at: str


class MemoryStore:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def add(self, session_id: str, role_id: str, kind: str, content: str) -> int:
        content = content.strip()
        if not content:
            raise ValueError("备忘内容不能为空。")
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO memos(session_id, role_id, kind, content, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (session_id, role_id, kind, content, _now()),
            )
            return int(cur.lastrowid)

    def search(self, session_id: str, role_id: str, query: str, limit: int = 8) -> list[Memo]:
        query = query.strip()
        if not query:
            return self.recent(session_id, role_id, limit=limit)
        tokens = [token for token in query.replace("\n", " ").split(" ") if token]
        clauses = ["content LIKE ?"] * len(tokens)
        params = [f"%{token}%" for token in tokens]
        sql = f"""
            SELECT id, session_id, role_id, kind, content, created_at
            FROM memos
            WHERE session_id = ? AND role_id = ? AND ({" OR ".join(clauses)})
            ORDER BY id DESC
            LIMIT ?
        """
        with self._connect() as conn:
            rows = conn.execute(sql, [session_id, role_id, *params, limit]).fetchall()
        return [_memo(row) for row in rows]

    def recent(self, session_id: str, role_id: str, limit: int = 8) -> list[Memo]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, session_id, role_id, kind, content, created_at
                FROM memos
                WHERE session_id = ? AND role_id = ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (session_id, role_id, limit),
            ).fetchall()
        return [_memo(row) for row in rows]

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS memos(
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL,
                    role_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    content TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_memos_lookup ON memos(session_id, role_id, id)"
            )

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        return conn


def _memo(row: sqlite3.Row) -> Memo:
    return Memo(
        id=int(row["id"]),
        session_id=str(row["session_id"]),
        role_id=str(row["role_id"]),
        kind=str(row["kind"]),
        content=str(row["content"]),
        created_at=str(row["created_at"]),
    )


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()
