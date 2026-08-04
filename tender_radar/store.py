"""SQLite state. Dedupe is on OCID where available, so the same procurement
re-noticed on FTS and Contracts Finder collapses to one row.

Scores are cached against a hash of the notice content, so a re-published
notice with amended text gets rescored while an unchanged one does not."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from .models import Tender

SCHEMA = """
CREATE TABLE IF NOT EXISTS tenders (
    key             TEXT PRIMARY KEY,
    ocid            TEXT,
    source          TEXT NOT NULL,
    source_id       TEXT NOT NULL,
    content_hash    TEXT NOT NULL,
    title           TEXT,
    buyer_name      TEXT,
    buyer_country   TEXT,
    url             TEXT,
    value_amount    REAL,
    value_currency  TEXT,
    published       TEXT,
    deadline        TEXT,
    cpv_codes       TEXT,
    gate_signals    TEXT,
    blockers        TEXT,
    score           INTEGER,
    score_reason    TEXT,
    matched_evidence TEXT,
    first_seen      TEXT NOT NULL,
    last_seen       TEXT NOT NULL,
    digested_at     TEXT,
    drafted_at      TEXT,
    decision        TEXT
);
CREATE INDEX IF NOT EXISTS idx_tenders_score ON tenders(score DESC);
CREATE INDEX IF NOT EXISTS idx_tenders_deadline ON tenders(deadline);

CREATE TABLE IF NOT EXISTS runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at  TEXT NOT NULL,
    finished_at TEXT,
    fetched     INTEGER DEFAULT 0,
    new         INTEGER DEFAULT 0,
    gated       INTEGER DEFAULT 0,
    scored      INTEGER DEFAULT 0,
    shortlisted INTEGER DEFAULT 0
);
"""


def _hash(t: Tender) -> str:
    basis = f"{t.title}|{t.description}|{t.deadline}|{t.value_amount}"
    return hashlib.sha1(basis.encode()).hexdigest()[:16]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class Store:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    # -- ingest -------------------------------------------------------------
    def upsert(self, t: Tender) -> str:
        """Returns 'new' | 'changed' | 'unchanged'."""
        h = _hash(t)
        row = self.conn.execute(
            "SELECT content_hash FROM tenders WHERE key = ?", (t.key,)
        ).fetchone()

        if row is None:
            state = "new"
        elif row["content_hash"] != h:
            state = "changed"
        else:
            self.conn.execute(
                "UPDATE tenders SET last_seen = ? WHERE key = ?", (_now(), t.key)
            )
            self.conn.commit()
            return "unchanged"

        self.conn.execute(
            """
            INSERT INTO tenders (key, ocid, source, source_id, content_hash, title,
                buyer_name, buyer_country, url, value_amount, value_currency,
                published, deadline, cpv_codes, gate_signals, blockers,
                score, score_reason, matched_evidence, first_seen, last_seen)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(key) DO UPDATE SET
                content_hash = excluded.content_hash,
                title = excluded.title,
                deadline = excluded.deadline,
                value_amount = excluded.value_amount,
                gate_signals = excluded.gate_signals,
                blockers = excluded.blockers,
                score = NULL, score_reason = NULL,
                last_seen = excluded.last_seen
            """,
            (
                t.key, t.ocid, t.source, t.source_id, h, t.title,
                t.buyer_name, t.buyer_country, t.url, t.value_amount, t.value_currency,
                t.published.isoformat() if t.published else None,
                t.deadline.isoformat() if t.deadline else None,
                json.dumps(t.cpv_codes), json.dumps(t.gate_signals), json.dumps(t.blockers),
                t.score, t.score_reason, json.dumps(t.matched_evidence), _now(), _now(),
            ),
        )
        self.conn.commit()
        return state

    def cached_score(self, t: Tender) -> tuple[int, str] | None:
        row = self.conn.execute(
            "SELECT score, score_reason, content_hash FROM tenders WHERE key = ?", (t.key,)
        ).fetchone()
        if row and row["score"] is not None and row["content_hash"] == _hash(t):
            return row["score"], row["score_reason"]
        return None

    def save_score(self, t: Tender) -> None:
        self.conn.execute(
            "UPDATE tenders SET score = ?, score_reason = ?, matched_evidence = ? WHERE key = ?",
            (t.score, t.score_reason, json.dumps(t.matched_evidence), t.key),
        )
        self.conn.commit()

    def mark(self, key: str, column: str) -> None:
        assert column in {"digested_at", "drafted_at"}
        self.conn.execute(f"UPDATE tenders SET {column} = ? WHERE key = ?", (_now(), key))
        self.conn.commit()

    def set_decision(self, key: str, decision: str) -> None:
        self.conn.execute("UPDATE tenders SET decision = ? WHERE key = ?", (decision, key))
        self.conn.commit()

    # -- queries ------------------------------------------------------------
    def shortlist(self, threshold: int, undigested_only: bool = True) -> list[sqlite3.Row]:
        sql = "SELECT * FROM tenders WHERE score >= ?"
        if undigested_only:
            sql += " AND digested_at IS NULL"
        sql += " ORDER BY score DESC, deadline ASC"
        return self.conn.execute(sql, (threshold,)).fetchall()

    def get(self, key: str) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM tenders WHERE key = ?", (key,)).fetchone()

    def start_run(self) -> int:
        cur = self.conn.execute("INSERT INTO runs (started_at) VALUES (?)", (_now(),))
        self.conn.commit()
        return cur.lastrowid

    def finish_run(self, run_id: int, **counts: int) -> None:
        cols = ", ".join(f"{k} = ?" for k in counts)
        self.conn.execute(
            f"UPDATE runs SET finished_at = ?, {cols} WHERE id = ?",
            (_now(), *counts.values(), run_id),
        )
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()
