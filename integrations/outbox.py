"""Durable, deduplicated delivery queue for case notifications."""

import json
from contextlib import closing
from pathlib import Path
import sqlite3
from threading import RLock
import time


def case_has_pending_delivery(path, case_id):
    path = Path(path)
    if not path.is_file():
        return False
    with closing(sqlite3.connect(path, timeout=10)) as connection:
        return connection.execute(
            "SELECT 1 FROM deliveries WHERE case_id=? AND state IN ('pending', 'sending') LIMIT 1",
            (case_id,),
        ).fetchone() is not None


def cancel_case_deliveries(path, case_id):
    path = Path(path)
    if not path.is_file():
        return 0
    with closing(sqlite3.connect(path, timeout=10)) as connection:
        with connection:
            cursor = connection.execute(
                "UPDATE deliveries SET state='cancelled', updated_at=? "
                "WHERE case_id=? AND state IN ('pending', 'sending')",
                (time.time(), case_id),
            )
        return cursor.rowcount


class NotificationOutbox:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(self.path, check_same_thread=False, timeout=10)
        self.lock = RLock()
        self.connection.execute("PRAGMA journal_mode=WAL")
        self.connection.execute("PRAGMA busy_timeout=10000")
        self.connection.execute(
            """CREATE TABLE IF NOT EXISTS deliveries (
                delivery_key TEXT PRIMARY KEY,
                case_id TEXT NOT NULL,
                kind TEXT NOT NULL,
                payload TEXT NOT NULL,
                file_path TEXT,
                state TEXT NOT NULL DEFAULT 'pending',
                attempts INTEGER NOT NULL DEFAULT 0,
                next_attempt_at REAL NOT NULL DEFAULT 0,
                last_error TEXT,
                telegram_message_id INTEGER,
                updated_at REAL NOT NULL
            )"""
        )
        # A process may have stopped after starting a request. Retrying it can
        # duplicate a Telegram message, but prevents silent loss of evidence.
        self.connection.execute("UPDATE deliveries SET state='pending' WHERE state='sending'")
        self.connection.commit()

    def enqueue(self, case_id, kind, payload, file_path=None):
        key = f"{case_id}:{kind}"
        with self.lock, self.connection:
            cursor = self.connection.execute(
                """INSERT OR IGNORE INTO deliveries
                   (delivery_key, case_id, kind, payload, file_path, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (key, case_id, kind, json.dumps(payload, ensure_ascii=False),
                 str(file_path) if file_path else None, time.time()),
            )
        return cursor.rowcount == 1

    def next_due(self):
        now = time.time()
        with self.lock:
            # Lock before SELECT so two processes cannot claim the same job.
            self.connection.execute("BEGIN IMMEDIATE")
            try:
                row = self.connection.execute(
                    """SELECT delivery_key, case_id, kind, payload, file_path, attempts
                       FROM deliveries AS job
                       WHERE state='pending' AND next_attempt_at <= ?
                         AND (kind NOT IN ('evidence', 'camera_recovered') OR NOT EXISTS (
                             SELECT 1 FROM deliveries AS alert
                             WHERE alert.case_id=job.case_id AND alert.kind=(
                                 CASE job.kind WHEN 'evidence' THEN 'alert'
                                               ELSE 'camera_offline' END)
                               AND alert.state IN ('pending', 'sending')))
                       ORDER BY updated_at, delivery_key LIMIT 1""",
                    (now,),
                ).fetchone()
                if row is not None:
                    self.connection.execute(
                        "UPDATE deliveries SET state='sending', updated_at=? WHERE delivery_key=?",
                        (now, row[0]),
                    )
                self.connection.commit()
            except Exception:
                self.connection.rollback()
                raise
            if row is None:
                return None
        return dict(zip(("key", "case_id", "kind", "payload", "file_path", "attempts"), row))

    def delivered(self, key, message_id=None):
        with self.lock, self.connection:
            self.connection.execute(
                """UPDATE deliveries SET state='sent', telegram_message_id=?,
                   last_error=NULL, updated_at=? WHERE delivery_key=? AND state='sending'""",
                (message_id, time.time(), key),
            )

    def failed(self, key, error, retryable):
        with self.lock, self.connection:
            row = self.connection.execute(
                "SELECT attempts FROM deliveries WHERE delivery_key=?", (key,)
            ).fetchone()
            attempts = (row[0] if row else 0) + 1
            delay = min(300, 2 ** min(attempts, 8)) if retryable else 0
            self.connection.execute(
                """UPDATE deliveries SET state=?, attempts=?, next_attempt_at=?,
                   last_error=?, updated_at=? WHERE delivery_key=? AND state='sending'""",
                ("pending" if retryable else "failed", attempts, time.time() + delay,
                 str(error)[:500], time.time(), key),
            )

    def counts(self):
        with self.lock:
            return dict(self.connection.execute(
                "SELECT state, COUNT(*) FROM deliveries GROUP BY state"
            ).fetchall())

    def is_cancelled(self, key):
        with self.lock:
            row = self.connection.execute("SELECT state FROM deliveries WHERE delivery_key=?", (key,)).fetchone()
            return row is None or row[0] == "cancelled"

    def close(self):
        with self.lock:
            self.connection.close()
