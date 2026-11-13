"""Local case index and explicit human review decisions."""

from datetime import datetime
import json
from pathlib import Path
import re


CASE_ID = re.compile(r"C-[A-F0-9]{12}\Z")
DECISIONS = {"possible_theft", "false_alarm", "uncertain"}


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
    review = {
        "case_id": case_id,
        "decision": decision,
        "note": str(note).strip()[:1000],
        "reviewed_at": datetime.now().astimezone().isoformat(timespec="seconds"),
    }
    review_path = path.with_name("revisao.json")
    temporary = review_path.with_suffix(".tmp")
    temporary.write_text(json.dumps(review, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(review_path)
    return review
