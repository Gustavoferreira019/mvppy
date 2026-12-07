"""Send a synthetic clip and authenticate the reviewer's commissioning response."""

from contextlib import contextmanager
import json
from pathlib import Path
import secrets
import sqlite3
from time import time
from uuid import uuid4


PREFIX = "activation:"
TTL_SECONDS = 1800


@contextmanager
def local_database(root):
    path = Path(root) / "state" / "activation-probe.sqlite3"
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    try:
        with db:
            yield db
    finally:
        db.close()


def prepare(db):
    db.execute("""CREATE TABLE IF NOT EXISTS activation_probes (
        scope TEXT PRIMARY KEY, destination TEXT NOT NULL, nonce TEXT NOT NULL UNIQUE,
        chat TEXT NOT NULL, reviewer TEXT NOT NULL, message TEXT NOT NULL,
        sent REAL NOT NULL, confirmed INTEGER NOT NULL
    )""")


def proof(db, scope, destination):
    if not destination:
        return "unlinked"
    prepare(db)
    row = db.execute("SELECT sent, confirmed FROM activation_probes WHERE scope=? AND destination=?",
                     (scope, destination)).fetchone()
    if row and row[1]:
        return "confirmed"
    return "pending" if row and time() - row[0] < TTL_SECONDS else "untested"


def forget(db, scope):
    prepare(db)
    db.execute("DELETE FROM activation_probes WHERE scope=?", (scope,))


def test_document(root):
    import cv2
    import numpy as np
    from recording.video_writer import H264Writer

    directory = Path(root)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"activation-{uuid4().hex}.mp4"
    try:
        frame = np.full((240, 480, 3), (56, 36, 20), dtype=np.uint8)
        cv2.putText(frame, "VIGIL.AI", (35, 100), cv2.FONT_HERSHEY_SIMPLEX, 1.4, (255, 255, 255), 2)
        cv2.putText(frame, "Teste de entrega e revisao", (35, 155), cv2.FONT_HERSHEY_SIMPLEX,
                    .85, (255, 210, 150), 2)
        writer = H264Writer(path, 12, (480, 240))
        try:
            for _ in range(24):
                writer.write(frame)
        finally:
            writer.release()
        return path.read_bytes()
    finally:
        path.unlink(missing_ok=True)
        path.with_suffix(".mp4.encoder.log").unlink(missing_ok=True)


def send_probe(db, scope, destination, chat, reviewer, request, document):
    prepare(db)
    nonce = secrets.token_urlsafe(18)
    result = request("sendDocument", {
        "chat_id": chat,
        "caption": "VIGIL.AI · Teste de ativação\nAbra o clipe e confirme a revisão abaixo.",
        "reply_markup": json.dumps({"inline_keyboard": [[{
            "text": "Confirmar revisão do teste", "callback_data": PREFIX + nonce,
        }]]}),
    }, {"document": ("teste-vigilai.mp4", document, "video/mp4")})
    message = str((result or {}).get("message_id") or "")
    if not message:
        raise ValueError("O Telegram não confirmou a entrega do clipe de teste.")
    db.execute("INSERT OR REPLACE INTO activation_probes VALUES (?,?,?,?,?,?,?,0)",
               (scope, destination, nonce, chat, reviewer, message, time()))


def confirm_probe(db, scope, destination, callback):
    prepare(db)
    message = callback.get("message") or {}
    nonce = str(callback.get("data") or "").removeprefix(PREFIX)
    chat = str((message.get("chat") or {}).get("id") or "")
    reviewer = str((callback.get("from") or {}).get("id") or "")
    message_id = str(message.get("message_id") or "")
    cursor = db.execute(
        "UPDATE activation_probes SET confirmed=1 WHERE scope=? AND destination=? AND nonce=? "
        "AND chat=? AND reviewer=? AND message=? AND sent>?",
        (scope, destination, nonce, chat, reviewer, message_id, time() - TTL_SECONDS),
    )
    if cursor.rowcount:
        return "Teste confirmado. Volte ao VIGIL.AI para ativar a loja."
    return "Teste vencido ou confirmação fora do grupo ou da conta responsável."
