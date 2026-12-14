"""SQLite persistence layer for classified and seeded incidents."""
from __future__ import annotations

import json
import sqlite3
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from backend.models.schemas import EnsembleOutput, IncidentInput

_SCHEMA = """
CREATE TABLE IF NOT EXISTS incidents (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    description TEXT NOT NULL,
    category TEXT NOT NULL,
    severity TEXT NOT NULL,
    source TEXT,
    confidence REAL,
    llm_status TEXT,
    agreement INTEGER,
    severity_override INTEGER DEFAULT 0,
    created_at TEXT NOT NULL
);
"""


class IncidentStore:
    """Lightweight SQLite store with optional JSON dataset seeding."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(_SCHEMA)

    def count(self) -> int:
        with self._connect() as conn:
            row = conn.execute("SELECT COUNT(*) AS n FROM incidents").fetchone()
            return int(row["n"]) if row else 0

    def seed_from_json(self, json_path: Path) -> int:
        """Seed the database from a JSON file if the table is currently empty."""
        if not json_path.exists() or self.count() > 0:
            return 0

        with open(json_path, encoding="utf-8") as f:
            records: list[dict[str, Any]] = json.load(f)

        now = datetime.now(UTC).isoformat()
        rows = [
            (
                r["id"],
                r["title"],
                r["description"],
                r["category"],
                r["severity"],
                r.get("source"),
                r.get("confidence"),
                r.get("llm_status"),
                None if r.get("agreement") is None else int(bool(r["agreement"])),
                int(bool(r.get("severity_override", False))),
                r.get("created_at", now),
            )
            for r in records
        ]
        with self._connect() as conn:
            conn.executemany(
                """
                INSERT OR IGNORE INTO incidents
                (id, title, description, category, severity, source,
                 confidence, llm_status, agreement, severity_override, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )
        return len(rows)

    def save_classification(self, incident: IncidentInput, result: EnsembleOutput) -> None:
        """Persist a newly classified incident."""
        final = result.final_decision
        incident_id = result.incident_id or ""
        title = incident.alert_text[:120]
        created_at = incident.timestamp or datetime.now(UTC).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO incidents
                (id, title, description, category, severity, source,
                 confidence, llm_status, agreement, severity_override, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    incident_id,
                    title,
                    incident.alert_text,
                    final.category.value,
                    final.severity.value,
                    incident.source,
                    round(final.confidence, 4),
                    result.llm_status,
                    int(result.agreement),
                    int(final.severity_override),
                    created_at,
                ),
            )

    def list_incidents(self, limit: int = 50, offset: int = 0) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, title, description, category, severity, source,
                       confidence, llm_status, agreement, severity_override, created_at
                FROM incidents
                ORDER BY rowid DESC
                LIMIT ? OFFSET ?
                """,
                (limit, offset),
            ).fetchall()
        return [self._row_to_dict(r) for r in rows]

    def get_incident(self, incident_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT id, title, description, category, severity, source,
                       confidence, llm_status, agreement, severity_override, created_at
                FROM incidents
                WHERE id = ?
                """,
                (incident_id,),
            ).fetchone()
        return self._row_to_dict(row) if row else None

    def get_stats(self) -> dict[str, Any]:
        with self._connect() as conn:
            rows = conn.execute("SELECT category, severity, source FROM incidents").fetchall()

        if not rows:
            return {
                "total_incidents": 0,
                "by_category": {},
                "by_severity": {},
                "by_source": {},
            }

        by_category = dict(Counter(r["category"] for r in rows))
        by_severity = dict(Counter(r["severity"] for r in rows))
        by_source = dict(Counter(r["source"] or "unknown" for r in rows))
        return {
            "total_incidents": len(rows),
            "by_category": dict(sorted(by_category.items(), key=lambda x: x[1], reverse=True)),
            "by_severity": dict(sorted(by_severity.items())),
            "by_source": dict(sorted(by_source.items(), key=lambda x: x[1], reverse=True)),
        }

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "title": row["title"],
            "description": row["description"],
            "category": row["category"],
            "severity": row["severity"],
            "source": row["source"],
            "confidence": row["confidence"],
            "llm_status": row["llm_status"],
            "agreement": None if row["agreement"] is None else bool(row["agreement"]),
            "severity_override": bool(row["severity_override"]),
            "created_at": row["created_at"],
        }
