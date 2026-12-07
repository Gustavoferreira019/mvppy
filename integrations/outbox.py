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
                "UPDATE deliveries SET state='cancelled', updated_at=?, payload='{}', file_path=NULL, "
                "last_error=NULL, telegram_message_id=NULL WHERE case_id=?",
                (time.time(), case_id),
            )
        return cursor.rowcount


def prune_cancelled_deliveries(path, *, now=None):
    if not Path(path).is_file():
        return
    cutoff = (time.time() if now is None else now) - 7 * 86400
    with closing(sqlite3.connect(path, timeout=10)) as connection, connection:
        connection.execute("DELETE FROM deliveries WHERE state='cancelled' AND updated_at<=?", (cutoff,))
        connection.execute("UPDATE deliveries SET payload='{}', file_path=NULL, last_error=NULL "
                           "WHERE kind IN ('overflow','clips_response','camera_offline','camera_recovered') "
                           "AND state IN ('sent','failed') AND updated_at<=?", (cutoff,))
        if connection.execute("SELECT 1 FROM sqlite_master WHERE name='case_alerts'").fetchone():
            connection.execute("DELETE FROM case_alerts WHERE hour<? AND NOT EXISTS "
                               "(SELECT 1 FROM deliveries d WHERE d.case_id=case_alerts.case_id)",
                               (int(cutoff // 3600),))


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
        self.connection.execute(
            "CREATE TABLE IF NOT EXISTS telegram_state (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
        )
        self.connection.execute("""CREATE TABLE IF NOT EXISTS case_alerts (
            destination TEXT, case_id TEXT, hour INTEGER, overflow INTEGER,
            released INTEGER DEFAULT 0, PRIMARY KEY(destination, case_id))""")
        # A process may have stopped after starting a request. Retrying it can
        # duplicate a Telegram message, but prevents silent loss of evidence.
        self.connection.execute("UPDATE deliveries SET state='pending' WHERE state='sending'")
        self.connection.commit()

    def enqueue(self, case_id, kind, payload, file_path=None):
        key = f"{case_id}:{kind}"
        with self.lock, self.connection:
            state = "pending"
            if kind in {"alert", "evidence", "unavailable", "pickup_photo"}:
                destination = str(payload["chat_id"])
                hour = int(time.time() // 3600)
                count = self.connection.execute(
                    "SELECT count(*) FROM case_alerts WHERE destination=? AND hour=? AND overflow=0",
                    (destination, hour),
                ).fetchone()[0]
                self.connection.execute(
                    "INSERT OR IGNORE INTO case_alerts VALUES (?,?,?,?,0)",
                    (destination, case_id, hour, int(count >= 10)),
                )
                overflow, released = self.connection.execute(
                    "SELECT overflow,released FROM case_alerts WHERE destination=? AND case_id=?",
                    (destination, case_id),
                ).fetchone()
                if overflow and (kind == "alert" or not released):
                    state = "held" if kind != "alert" else "suppressed"
            cursor = self.connection.execute(
                """INSERT OR IGNORE INTO deliveries
                   (delivery_key, case_id, kind, payload, file_path, updated_at,state)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (key, case_id, kind, json.dumps(payload, ensure_ascii=False),
                 str(file_path) if file_path else None, time.time(), state),
            )
        return cursor.rowcount == 1

    def summarize_overflow(self, destination):
        hour = int(time.time() // 3600)
        with self.lock, self.connection:
            rows = self.connection.execute(
                """SELECT hour,count(*) FROM case_alerts
                   WHERE destination=? AND overflow=1 AND released=0 AND hour<?
                   AND EXISTS (SELECT 1 FROM deliveries d WHERE d.case_id=case_alerts.case_id
                               AND d.state IN ('suppressed','held'))
                   GROUP BY hour""", (destination, hour),
            ).fetchall()
            for window, count in rows:
                self.enqueue(f"overflow-{destination}-{window}", "overflow", {
                    "chat_id": destination,
                    "text": f"VIGIL.AI · {count} ocorrência(s) ficaram sem alerta imediato nesta hora. "
                            "Responda a esta mensagem com /clipes para solicitar até cinco evidências disponíveis.",
                })

    def case_destination(self, case_id):
        with self.lock:
            row = self.connection.execute(
                "SELECT destination FROM case_alerts WHERE case_id=? LIMIT 1", (case_id,),
            ).fetchone()
            return row[0] if row else ""

    def release_overflow(self, destination, request_id, *, is_available=None):
        with self.lock, self.connection:
            key = f"clips:{destination}:{request_id}"
            previous = self.state_value(key)
            if previous:
                return int(previous)
            rows = self.connection.execute(
                """SELECT a.case_id FROM case_alerts a
                   WHERE a.destination=? AND a.overflow=1 AND a.released=0
                   AND EXISTS (SELECT 1 FROM deliveries d WHERE d.case_id=a.case_id
                               AND d.state='held' AND d.kind IN ('evidence','unavailable'))
                   ORDER BY a.hour,a.rowid""",
                (destination,),
            ).fetchall()
            count = 0
            for (case_id,) in rows:
                if is_available is not None and not is_available(case_id):
                    continue
                self.connection.execute("UPDATE case_alerts SET released=1 WHERE destination=? AND case_id=?",
                                        (destination, case_id))
                self.connection.execute("UPDATE deliveries SET state='pending' WHERE case_id=? AND state='held'",
                                        (case_id,))
                count += 1
                if count == 5:
                    break
            self.set_state_value(key, count)
            return count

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

    def sent_message_id(self, case_id, kind):
        with self.lock:
            row = self.connection.execute(
                "SELECT telegram_message_id FROM deliveries WHERE delivery_key=? AND state='sent'",
                (f"{case_id}:{kind}",),
            ).fetchone()
            return row[0] if row else None

    def state_value(self, key, default=""):
        with self.lock:
            row = self.connection.execute(
                "SELECT value FROM telegram_state WHERE key=?", (key,)
            ).fetchone()
            return row[0] if row else default

    def set_state_value(self, key, value):
        with self.lock, self.connection:
            self.connection.execute(
                "INSERT INTO telegram_state (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, str(value)),
            )

    def is_cancelled(self, key):
        with self.lock:
            row = self.connection.execute("SELECT state FROM deliveries WHERE delivery_key=?", (key,)).fetchone()
            return row is None or row[0] == "cancelled"

    def close(self):
        with self.lock:
            self.connection.close()
