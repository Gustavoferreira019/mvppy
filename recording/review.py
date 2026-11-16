"""Local case index and explicit human review decisions."""

from datetime import datetime, timezone
import hashlib
import json
import logging
from pathlib import Path
import re
import shutil
import time
import zipfile


CASE_ID = re.compile(r"C-[A-F0-9]{12}\Z")
DECISIONS = {"possible_theft", "confirmed_theft", "false_alarm", "uncertain"}
LOGGER = logging.getLogger("vigilai.cases")
DAY = 24 * 60 * 60


def case_directory(config, root):
    output = Path(config.get("recording", {}).get("output_dir", "events/clips"))
    if not output.is_absolute():
        output = Path(root) / output
    return output / "cases"


def case_path(directory, case_id):
    if not CASE_ID.fullmatch(case_id):
        raise ValueError("Identificador de caso inválido")
    from .continuous import safe_name

    return Path(directory) / safe_name(case_id) / "caso.json"


def list_cases(directory):
    cases = []
    for path in Path(directory).glob("*/caso.json"):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            if CASE_ID.fullmatch(str(payload.get("case_id", ""))):
                from .continuous import safe_name
                tombstone = Path(directory).parent / "pending_cases" / f"{safe_name(payload['case_id'])}.deleted"
                if tombstone.exists():
                    continue
                review_path = path.with_name("revisao.json")
                if review_path.is_file():
                    try:
                        payload["review"] = json.loads(review_path.read_text(encoding="utf-8"))
                    except (OSError, ValueError, TypeError):
                        payload["review_error"] = "Não foi possível ler a classificação humana"
                cases.append(payload)
        except (OSError, ValueError, TypeError):
            continue
    return sorted(cases, key=lambda item: float(item.get("ended_at", 0)), reverse=True)


def review_case(directory, case_id, decision, note):
    if decision not in DECISIONS:
        raise ValueError("Classificação de revisão inválida")
    path = case_path(directory, case_id)
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("case_id") != case_id:
        raise ValueError("Metadados do caso inconsistentes")
    previous = load_review(path)
    review = {
        "case_id": case_id,
        "decision": decision,
        "note": str(note).strip()[:1000],
        "reviewed_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "preserved": bool(previous.get("preserved", False)),
    }
    review_path = path.with_name("revisao.json")
    temporary = review_path.with_suffix(".tmp")
    temporary.write_text(json.dumps(review, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(review_path)
    return review


def load_review(metadata_path):
    path = Path(metadata_path).with_name("revisao.json")
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def preserve_case(directory, case_id, preserved):
    path = case_path(directory, case_id)
    if json.loads(path.read_text(encoding="utf-8")).get("case_id") != case_id:
        raise ValueError("Metadados do caso inconsistentes")
    review = load_review(path)
    review.update({"case_id": case_id, "preserved": bool(preserved),
                   "preservation_updated_at": datetime.now(timezone.utc).isoformat()})
    temporary = path.with_name("revisao.tmp")
    temporary.write_text(json.dumps(review, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path.with_name("revisao.json"))
    return review


def export_case(directory, case_id, output):
    """Package the evidence and its source segments without a permanent ZIP."""
    path = case_path(directory, case_id)
    metadata = json.loads(path.read_text(encoding="utf-8"))
    if metadata.get("case_id") != case_id or metadata.get("video_status") != "ready":
        raise ValueError("O clipe do caso ainda não está pronto")
    files = [item for item in path.parent.rglob("*") if item.is_file() and
             item.suffix not in {".tmp", ".log"} and ".partial." not in item.name]
    if not (path.parent / "evidencia.mp4").is_file():
        raise FileNotFoundError("Vídeo da evidência indisponível")
    manifest = {"case_id": case_id, "exported_at": datetime.now(timezone.utc).isoformat(),
                "files": {}}
    review = load_review(path)
    lines = [
        "VIGIL.AI - EXPORTAÇÃO DE OCORRÊNCIA",
        f"Caso: {case_id}",
        f"Evento (UTC): {datetime.fromtimestamp(float(metadata.get('ended_at', 0)), timezone.utc).isoformat()}",
        f"Classificação humana: {review.get('decision') or 'não revisado'}",
        f"Observação: {review.get('note') or 'sem observação'}",
        f"Intervalo do clipe (UTC): {metadata.get('evidence_start_at')} a {metadata.get('evidence_end_at')}",
        f"Lacunas registradas: {len(metadata.get('evidence_gaps') or [])}",
        "A classificação humana e as hipóteses do sistema não comprovam, por si só, um furto.",
        "Os hashes SHA-256 do manifesto permitem verificar alterações após esta exportação; não certificam a origem da câmera.",
    ]
    summary = ("\n".join(lines) + "\n").encode("utf-8")
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_STORED, allowZip64=True) as archive:
        for file in files:
            if file.is_symlink():
                continue
            name = file.relative_to(path.parent).as_posix()
            digest = hashlib.sha256()
            with file.open("rb") as source, archive.open(name, "w", force_zip64=True) as target:
                while chunk := source.read(1024 * 1024):
                    target.write(chunk)
                    digest.update(chunk)
            manifest["files"][name] = {"sha256": digest.hexdigest(), "bytes": file.stat().st_size}
        archive.writestr("RESUMO.txt", summary)
        manifest["files"]["RESUMO.txt"] = {"sha256": hashlib.sha256(summary).hexdigest(),
                                              "bytes": len(summary)}
        archive.writestr("manifesto.json", json.dumps(manifest, ensure_ascii=False, indent=2))
    return manifest


def delete_case(directory, case_id, *, outbox_path=None, reason="manual"):
    """Tombstone first so the recorder cannot recreate a deleted case."""
    path = case_path(directory, case_id)
    if not path.is_file() or json.loads(path.read_text(encoding="utf-8")).get("case_id") != case_id:
        raise FileNotFoundError(case_id)
    from .continuous import safe_name
    pending = Path(directory).parent / "pending_cases"
    pending.mkdir(parents=True, exist_ok=True)
    (pending / f"{safe_name(case_id)}.deleted").write_text(str(time.time()), encoding="ascii")
    (pending / f"{safe_name(case_id)}.json").unlink(missing_ok=True)
    if outbox_path:
        from integrations.outbox import cancel_case_deliveries
        cancel_case_deliveries(outbox_path, case_id)
    try:
        shutil.rmtree(path.parent)
    except OSError:
        LOGGER.warning("Caso %s marcado para exclusão; arquivos em uso serão removidos depois", case_id)
    LOGGER.info("Caso %s excluído: motivo=%s arquivos_locais=%s", case_id, reason, path.parent)


def case_expiry_at(case, retention_days=None):
    """Return deletion deadline, or None for a manually preserved case."""
    if (case.get("review") or {}).get("preserved"):
        return None
    policy = {"false_alarm": 7, "confirmed_theft": 90, "default": 30}
    if retention_days:
        for key in policy:
            if key in retention_days:
                policy[key] = min(max(int(retention_days[key]), 1), 3650)
    review = case.get("review") or {}
    decision = review.get("decision")
    days = policy[decision] if decision in {"false_alarm", "confirmed_theft"} else policy["default"]
    started = float(case.get("ended_at") or 0)
    if started <= 0:
        return None
    if decision in {"false_alarm", "confirmed_theft"} and review.get("reviewed_at"):
        try:
            started = datetime.fromisoformat(review["reviewed_at"]).timestamp()
        except ValueError:
            return None
    return started + days * DAY


def prune_cases(directory, *, now=None, outbox_path=None, retention_days=None):
    """Apply the retention policy to finished cases only."""
    now = time.time() if now is None else float(now)
    deleted = []
    for case in list_cases(directory):
        case_id = case["case_id"]
        if case.get("video_status") in {"recording", "processing"}:
            continue
        deadline = case_expiry_at(case, retention_days)
        if deadline is None or now < deadline:
            continue
        if outbox_path:
            from integrations.outbox import case_has_pending_delivery
            if case_has_pending_delivery(outbox_path, case_id):
                continue
        try:
            current = dict(case)
            current["review"] = load_review(case_path(directory, case_id))
            if (fresh_deadline := case_expiry_at(current, retention_days)) is None or now < fresh_deadline:
                continue
            delete_case(directory, case_id, outbox_path=outbox_path, reason="retention")
            deleted.append(case_id)
        except (OSError, ValueError, json.JSONDecodeError):
            LOGGER.exception("Falha ao expirar caso %s", case_id)
    return deleted


def cleanup_deleted_cases(directory):
    pending = Path(directory).parent / "pending_cases"
    removed = 0
    for tombstone in pending.glob("*.deleted"):
        # The name is generated by safe_name(case_id), never user input.
        folder = Path(directory) / tombstone.stem
        if folder.is_dir():
            try:
                shutil.rmtree(folder)
            except OSError:
                continue
        (pending / f"{tombstone.stem}.json").unlink(missing_ok=True)
        removed += 1
    return removed


def prune_generic_incidents(output_dir, *, now=None, days=30):
    """Expire ordinary area events and their lightweight area references."""
    now = time.time() if now is None else float(now)
    removed = 0
    for camera_dir in Path(output_dir).iterdir() if Path(output_dir).is_dir() else ():
        incidents = camera_dir / "incidents"
        if not incidents.is_dir():
            continue
        for metadata_path in incidents.glob("event_*/evento.json"):
            try:
                metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
                incident_id = metadata_path.parent.name
                if metadata.get("incident_id") != incident_id or not re.fullmatch(r"event_\d{8}_\d{6}_\d{6}", incident_id):
                    continue
                if now - float(metadata["video_ended_at"]) < days * DAY:
                    continue
                shutil.rmtree(metadata_path.parent)
                for area in camera_dir.iterdir():
                    if area.is_dir() and area.name != "incidents":
                        (area / f"{incident_id}.json").unlink(missing_ok=True)
                removed += 1
            except (OSError, ValueError, KeyError, TypeError):
                LOGGER.exception("Falha ao expirar incidente comum %s", metadata_path.parent.name)
    return removed
