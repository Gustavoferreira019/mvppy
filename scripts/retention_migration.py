"""Preview and explicitly adopt the new retention policy for existing recordings."""

import argparse
from pathlib import Path
import time

import yaml

from recording.retention import DAY, INCIDENT_DAYS, MIGRATION_MARKER, current_case_deadline, uses_current_policy
from recording.review import case_directory, case_expiry_at, case_path, iter_generic_incidents, list_cases


def preview(directory, config, now):
    output = directory.parent
    legacy_days = int((config.get("recording") or {}).get("incident_retention_days", 30))
    legacy_cases = (config.get("pilot") or {}).get("case_retention_days")
    for folder, _, metadata, ended in iter_generic_incidents(output):
        if not uses_current_policy(metadata, output) and legacy_days > INCIDENT_DAYS:
            yield "Clipes comuns", folder, ended + INCIDENT_DAYS * DAY <= now
    for case in list_cases(directory):
        if uses_current_policy(case, output):
            continue
        old = case_expiry_at(case, legacy_cases)
        new = current_case_deadline(case)
        if old is None or new < old:
            yield "Ocorrências", case_path(directory, case["case_id"]).parent, new <= now


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path("config/config.yaml"))
    parser.add_argument("--apply", action="store_true", help="Aplica a política ao acervo depois da confirmação")
    args = parser.parse_args()
    root = args.config.resolve().parent.parent
    config = yaml.safe_load(args.config.read_text(encoding="utf-8")) or {}
    directory = case_directory(config, root)
    if not directory.parent.is_dir():
        parser.error("Diretório de gravações inexistente")
    marker = directory.parent / MIGRATION_MARKER
    if marker.is_file():
        print("O acervo já usa a política atual.")
        return
    totals = {"Clipes comuns": [0, 0, 0], "Ocorrências": [0, 0, 0]}
    for kind, folder, expired in preview(directory, config, time.time()):
        totals[kind][0] += 1
        if expired:
            totals[kind][1] += 1
            totals[kind][2] += sum(file.stat().st_size for file in folder.rglob("*")
                                   if file.is_file() and not file.is_symlink())
    for kind, (shortened, expired, size) in totals.items():
        print(f"{kind} | {shortened} com prazo menor | {expired} já vencidos | {size / 1048576:.2f} MiB em arquivos vencidos")
    if not args.apply:
        return
    print("O novo prazo passa a valer para o acervo inteiro. Exporte antes o que precisar manter.")
    if input("Digite APLICAR para confirmar: ").strip() == "APLICAR":
        marker.touch(exist_ok=False)
        print("Política aplicada. O núcleo removerá os arquivos vencidos na próxima limpeza.")


if __name__ == "__main__":
    main()
