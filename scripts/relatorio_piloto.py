"""Relatório do piloto: compara o que o VIGIL.AI registrou com as metas da seção 12.

Uso interno da equipe. Lê somente arquivos sem vídeo da pasta de dados (ou de
uma cópia dela) e não altera nada:

    logs/metricas/metricas-*.jsonl     desempenho, quedas, entregas, início/parada
    events/clips/cases/*/caso.json     nível e horário de cada caso
    events/clips/cases/*/revisao.json  classificação e horário da revisão
    state/camera_health.json           quedas ainda em andamento (opcional)

Exemplo:
    python scripts/relatorio_piloto.py --dados D:/piloto-loja1 --de 2027-01-01 --ate 2027-01-30 --horario 07:00-23:00 --saida relatorio.txt

Detalhes em docs/desenvolvimento/PILOTO.md, seção "Relatório do piloto".
"""

import argparse
from datetime import date, datetime, timedelta
import json
from pathlib import Path
import statistics
import sys
import time


PROJECT_ROOT = Path(__file__).resolve().parent.parent

# Metas da seção 12 (e da 9.1 para CPU) da proposta de regras de negócio v0.4.
TARGET_FALSE_ALARMS_PER_DAY = 3.0
TARGET_DELIVERY_SECONDS = 120.0
TARGET_AVAILABILITY = 0.98
TARGET_REVIEWED_48H = 0.80
TARGET_CPU_PERCENT = 70.0
REVIEW_WINDOW_SECONDS = 48 * 3600
# Sem core_stopped, o núcleo é considerado ainda em execução se houve registro
# recente; o resumo de desempenho é gravado a cada 5 minutos.
RUNNING_GRACE_SECONDS = 10 * 60

DECISION_GROUPS = {
    "not_paid": "not_paid", "possible_theft": "not_paid", "confirmed_theft": "not_paid",
    "paid": "paid", "false_alarm": "false_alarm", "uncertain": "uncertain",
}


class ReportError(Exception):
    pass


# ---------------------------------------------------------------- intervalos

def merge(intervals):
    result = []
    for start, end in sorted(interval for interval in intervals if interval[1] > interval[0]):
        if result and start <= result[-1][1]:
            result[-1] = (result[-1][0], max(result[-1][1], end))
        else:
            result.append((start, end))
    return result


def intersect(first, second):
    """Intersection of two lists of merged intervals."""
    result = []
    i = j = 0
    first, second = merge(first), merge(second)
    while i < len(first) and j < len(second):
        start = max(first[i][0], second[j][0])
        end = min(first[i][1], second[j][1])
        if end > start:
            result.append((start, end))
        if first[i][1] < second[j][1]:
            i += 1
        else:
            j += 1
    return result


def total(intervals):
    return sum(end - start for start, end in merge(intervals))


def parse_hours(text):
    """'07:00-23:00' -> (420, 1380) em minutos; início igual ao fim = dia inteiro."""
    try:
        start_text, end_text = text.split("-")
        values = []
        for part in (start_text, end_text):
            hour, minute = part.strip().split(":")
            values.append(int(hour) * 60 + int(minute))
    except ValueError:
        raise ReportError(f"Horário inválido: {text!r}. Use HH:MM-HH:MM, por exemplo 07:00-23:00.") from None
    if not all(0 <= value <= 24 * 60 for value in values):
        raise ReportError(f"Horário inválido: {text!r}.")
    return values[0], values[1]


def business_windows(first_day, last_day, hours, until):
    """Janelas de funcionamento de cada dia, cortadas no instante ``until``."""
    start_minute, end_minute = hours
    windows = []
    day = first_day
    while day <= last_day:
        midnight = datetime.combine(day, datetime.min.time()).timestamp()
        opens = midnight + start_minute * 60
        if start_minute == end_minute:
            closes = opens + 24 * 3600
        elif end_minute > start_minute:
            closes = midnight + end_minute * 60
        else:  # atravessa a meia-noite
            closes = midnight + (24 * 60 + end_minute) * 60
        windows.append((opens, min(closes, until)))
        day += timedelta(days=1)
    return merge(windows)


# ---------------------------------------------------------------- leitura

def load_metrics(directory):
    records = []
    for path in sorted(Path(directory).glob("metricas-*.jsonl")):
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                record = json.loads(line)
                record["ts"] = float(record["ts"])
            except (ValueError, KeyError, TypeError):
                continue
            records.append(record)
    records.sort(key=lambda record: record["ts"])
    return records


def parse_moment(value):
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value)).timestamp()
    except ValueError:
        return None


def load_cases(directory):
    cases = []
    for metadata_path in sorted(Path(directory).glob("*/caso.json")):
        try:
            case = json.loads(metadata_path.read_text(encoding="utf-8"))
            ended_at = float(case["ended_at"])
        except (OSError, ValueError, KeyError, TypeError):
            continue
        review = {}
        review_path = metadata_path.with_name("revisao.json")
        if review_path.exists():
            try:
                review = json.loads(review_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                review = {}
        history = review.get("history") or []
        first_review = parse_moment(history[0].get("at")) if history else parse_moment(review.get("reviewed_at"))
        cases.append({
            "case_id": case.get("case_id", metadata_path.parent.name),
            "ended_at": ended_at,
            "severity": case.get("severity") or "review",
            "decision": DECISION_GROUPS.get(review.get("decision")),
            "first_review_at": first_review,
        })
    return cases


def load_open_outages(path, names):
    try:
        outages = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    result = {}
    for camera_id, outage in (outages if isinstance(outages, dict) else {}).items():
        try:
            result[names.get(camera_id, camera_id)] = float(outage["since"])
        except (KeyError, TypeError, ValueError):
            continue
    return result


# ---------------------------------------------------------------- cálculos

def core_sessions(records, now):
    """Intervalos em que o núcleo estava em execução, pelos registros de métricas."""
    sessions = []
    alive_since = last_seen = None
    for record in records:
        ts, kind = record["ts"], record.get("kind")
        if kind == "core_started":
            if alive_since is not None:  # encerramento abrupto: até o último registro
                sessions.append((alive_since, last_seen))
            alive_since = last_seen = ts
        elif kind == "core_stopped":
            if alive_since is not None:
                sessions.append((alive_since, ts))
            alive_since = last_seen = None
        else:
            if alive_since is None:
                alive_since = ts
            last_seen = ts
    if alive_since is not None:
        sessions.append((alive_since, now if now - last_seen <= RUNNING_GRACE_SECONDS else last_seen))
    return merge(sessions)


def configured_cameras(records, now):
    """Intervalos em que cada câmera esteve cadastrada no núcleo."""
    intervals = {}
    current = {}
    for record in records:
        if record.get("kind") not in ("core_started", "cameras"):
            continue
        names = set(record.get("cameras") or [])
        for name in names - set(current):
            current[name] = record["ts"]
        for name in set(current) - names:
            intervals.setdefault(name, []).append((current.pop(name), record["ts"]))
    for name, since in current.items():
        intervals.setdefault(name, []).append((since, now))
    return intervals


def availability(records, sessions, windows, open_outages, now):
    outages = {}
    for record in records:
        if record.get("kind") != "camera_outage":
            continue
        name = record.get("camera") or record.get("camera_id")
        try:
            outages.setdefault(name, []).append((float(record["since"]), float(record["until"])))
        except (KeyError, TypeError, ValueError):
            continue
    for name, since in open_outages.items():
        outages.setdefault(name, []).append((since, now))

    core_down = intersect(windows, [(start, end) for start, end in _gaps(sessions, windows)])
    cameras = {}
    for name, configured in configured_cameras(records, now).items():
        monitored = intersect(windows, configured)
        expected = total(monitored)
        if expected <= 0:
            continue
        down = total(intersect(monitored, merge(outages.get(name, []) + core_down)))
        cameras[name] = {"expected_seconds": expected, "down_seconds": down,
                         "availability": 1 - down / expected}
    expected = total(windows)
    return {
        "core": {"expected_seconds": expected, "down_seconds": total(core_down),
                 "availability": 1 - total(core_down) / expected if expected else None},
        "cameras": cameras,
    }


def _gaps(sessions, windows):
    if not windows:
        return []
    start, end = windows[0][0], windows[-1][1]
    gaps = []
    cursor = start
    for session_start, session_end in intersect(sessions, [(start, end)]):
        if session_start > cursor:
            gaps.append((cursor, session_start))
        cursor = max(cursor, session_end)
    if cursor < end:
        gaps.append((cursor, end))
    return gaps


def delivery_summary(records, start, end):
    result = {}
    for message in ("alert", "evidence"):
        values = [float(record["seconds"]) for record in records
                  if record.get("kind") == "delivery" and record.get("message") == message
                  and start <= record["ts"] < end and isinstance(record.get("seconds"), (int, float))]
        result[message] = {
            "count": len(values),
            "average": statistics.fmean(values) if values else None,
            "median": statistics.median(values) if values else None,
            "maximum": max(values) if values else None,
            "over_target": sum(value > TARGET_DELIVERY_SECONDS for value in values),
        }
    return result


def cpu_summary(records, start, end):
    samples = [record.get("resources") or {} for record in records
               if record.get("kind") == "performance" and start <= record["ts"] < end]
    system = [sample["system_cpu_percent_avg"] for sample in samples
              if isinstance(sample.get("system_cpu_percent_avg"), (int, float))]
    vigil = [sample["total_cpu_percent_avg"] for sample in samples
             if isinstance(sample.get("total_cpu_percent_avg"), (int, float))]
    return {
        "samples": len(system),
        "system_average": statistics.fmean(system) if system else None,
        "system_highest_5min": max(system) if system else None,
        "windows_over_target": sum(value > TARGET_CPU_PERCENT for value in system),
        "vigil_average": statistics.fmean(vigil) if vigil else None,
    }


def disk_summary(records, start, end):
    """Free space and recordings size from the hourly ``disk`` metrics."""
    samples = sorted((record for record in records
                      if record.get("kind") == "disk" and start <= record["ts"] < end
                      and isinstance(record.get("free_bytes"), (int, float))
                      and isinstance(record.get("total_bytes"), (int, float)) and record["total_bytes"] > 0),
                     key=lambda record: record["ts"])
    if not samples:
        return {"samples": 0}
    lowest = min(samples, key=lambda record: record["free_bytes"] / record["total_bytes"])
    recordings = [record["recordings_bytes"] for record in samples
                  if isinstance(record.get("recordings_bytes"), (int, float))]
    return {
        "samples": len(samples),
        "total_bytes": samples[-1]["total_bytes"],
        "free_bytes_last": samples[-1]["free_bytes"],
        "free_bytes_lowest": lowest["free_bytes"],
        "free_percent_lowest": 100 * lowest["free_bytes"] / lowest["total_bytes"],
        "hours_below_15": sum(record["free_bytes"] / record["total_bytes"] < 0.15 for record in samples),
        "recordings_bytes_last": recordings[-1] if recordings else None,
        "recordings_bytes_max": max(recordings) if recordings else None,
    }


def case_summary(cases, start, end, days, now):
    selected = [case for case in cases if start <= case["ended_at"] < end]
    review = [case for case in selected if case["severity"] != "attention"]
    counts = {key: sum(case["decision"] == key for case in selected)
              for key in ("not_paid", "paid", "false_alarm", "uncertain")}
    counts["pending"] = sum(case["decision"] is None for case in selected)
    false_alarms = sum(case["decision"] in ("paid", "false_alarm") for case in review)
    due = [case for case in review if case["ended_at"] + REVIEW_WINDOW_SECONDS <= now]
    on_time = [case for case in due if case["first_review_at"] is not None
               and case["first_review_at"] <= case["ended_at"] + REVIEW_WINDOW_SECONDS]
    return {
        "total": len(selected),
        "review": len(review),
        "attention": len(selected) - len(review),
        "decisions": counts,
        "review_false_alarms": false_alarms,
        "review_false_alarms_per_day": false_alarms / days if days else None,
        "review_due_48h": len(due),
        "review_on_time_48h": len(on_time),
        "reviewed_48h_rate": len(on_time) / len(due) if due else None,
    }


def build_report(data_dir, first_day, last_day, hours, *, cases_dir=None, now=None):
    data_dir = Path(data_dir)
    now = time.time() if now is None else float(now)
    if last_day < first_day:
        raise ReportError("A data final é anterior à inicial.")
    metrics_dir = data_dir / "logs" / "metricas"
    if not metrics_dir.is_dir():
        raise ReportError(f"Pasta de métricas não encontrada: {metrics_dir}")
    cases_dir = Path(cases_dir) if cases_dir else data_dir / "events" / "clips" / "cases"

    start = datetime.combine(first_day, datetime.min.time()).timestamp()
    end = min(datetime.combine(last_day + timedelta(days=1), datetime.min.time()).timestamp(), now)
    if end <= start:
        raise ReportError("O período começa no futuro.")
    days = (end - start) / 86400

    records = load_metrics(metrics_dir)
    names = {record.get("camera_id"): record.get("camera") for record in records
             if record.get("kind") == "camera_outage" and record.get("camera")}
    open_outages = load_open_outages(data_dir / "state" / "camera_health.json", names)
    windows = business_windows(first_day, last_day, hours, end)
    sessions = core_sessions(records, now)
    return {
        "period": {"from": first_day.isoformat(), "to": last_day.isoformat(),
                   "hours": "%02d:%02d-%02d:%02d" % (hours[0] // 60, hours[0] % 60, hours[1] // 60, hours[1] % 60),
                   "days": round(days, 2), "generated_at": datetime.fromtimestamp(now).isoformat(timespec="seconds")},
        "metrics_found": bool(records),
        "cases_found": cases_dir.is_dir(),
        "cases": case_summary(load_cases(cases_dir), start, end, days, now) if cases_dir.is_dir() else None,
        "delivery": delivery_summary(records, start, end),
        "availability": availability(records, sessions, windows, open_outages, now),
        "cpu": cpu_summary(records, start, end),
        "disk": disk_summary(records, start, end),
    }


# ---------------------------------------------------------------- saída

def _verdict(value, target, higher_is_better):
    if value is None:
        return "sem dados"
    met = value >= target if higher_is_better else value <= target
    return "meta atingida" if met else "META NÃO ATINGIDA"


def _seconds(value):
    if value is None:
        return "-"
    return f"{value / 60:.1f} min" if value >= 120 else f"{value:.0f} s"


def _percent(value):
    return "-" if value is None else f"{100 * value:.1f}%"


def _gigabytes(value):
    return "-" if value is None else f"{value / 1024 ** 3:.1f} GB"


def format_report(report):
    period = report["period"]
    lines = [
        "VIGIL.AI — Relatório do piloto",
        f"Período: {period['from']} a {period['to']} ({period['days']:g} dias) · horário da loja {period['hours']}",
        f"Gerado em {period['generated_at']}",
        "",
    ]
    if not report["metrics_found"]:
        lines += ["Aviso: nenhuma métrica encontrada. Os números de entrega, disponibilidade e CPU ficam vazios.", ""]

    cases = report["cases"]
    lines.append("CASOS")
    if cases is None:
        lines.append("  Pasta de casos não encontrada; use --casos se a gravação usa outra pasta.")
    else:
        decisions = cases["decisions"]
        lines += [
            f"  Casos abertos ........ {cases['total']} (Revisar {cases['review']}, Atenção {cases['attention']})",
            f"  Classificação ........ Não pago {decisions['not_paid']} · Pago {decisions['paid']} · "
            f"Alarme falso {decisions['false_alarm']} · Inconclusivo {decisions['uncertain']} · sem revisão {decisions['pending']}",
            f"  Alarmes falsos de Revisar por dia: "
            f"{'-' if cases['review_false_alarms_per_day'] is None else format(cases['review_false_alarms_per_day'], '.2f')} "
            f"({cases['review_false_alarms']} no período) · meta ≤ {TARGET_FALSE_ALARMS_PER_DAY:g} · "
            f"{_verdict(cases['review_false_alarms_per_day'], TARGET_FALSE_ALARMS_PER_DAY, False)}",
            f"  Revisar concluídos em até 48 h: {_percent(cases['reviewed_48h_rate'])} "
            f"({cases['review_on_time_48h']} de {cases['review_due_48h']} com prazo vencido) · meta ≥ 80% · "
            f"{_verdict(cases['reviewed_48h_rate'], TARGET_REVIEWED_48H, True)}",
        ]
    lines.append("")

    lines.append("TEMPO ENTRE A SAÍDA E O TELEGRAM")
    for message, label in (("evidence", "Clipe"), ("alert", "Aviso")):
        item = report["delivery"][message]
        lines.append(f"  {label}: {item['count']} entregue(s) · média {_seconds(item['average'])} · "
                     f"mediana {_seconds(item['median'])} · pior {_seconds(item['maximum'])}"
                     + (f" · {item['over_target']} acima de 2 min" if message == "evidence" else ""))
    clip = report["delivery"]["evidence"]
    lines.append(f"  Meta: clipe em até 2 min · "
                 f"{_verdict(clip['maximum'], TARGET_DELIVERY_SECONDS, False) if clip['count'] else 'sem dados'}"
                 + (" (considerando o pior caso)" if clip["count"] else ""))
    lines.append("")

    lines.append("DISPONIBILIDADE NO HORÁRIO DA LOJA (meta ≥ 98%)")
    core = report["availability"]["core"]
    lines.append(f"  Núcleo do VIGIL.AI .. {_percent(core['availability'])} · parado {_seconds(core['down_seconds'])}")
    cameras = report["availability"]["cameras"]
    if not cameras:
        lines.append("  Nenhuma câmera registrada nas métricas do período.")
    for name, item in sorted(cameras.items()):
        lines.append(f"  {name} .. {_percent(item['availability'])} · sem imagem {_seconds(item['down_seconds'])} · "
                     f"{_verdict(item['availability'], TARGET_AVAILABILITY, True)}")
    lines.append("")

    cpu = report["cpu"]
    lines.append("USO DE CPU DO COMPUTADOR (meta da seção 9.1: abaixo de 70%)")
    if not cpu["samples"]:
        lines.append("  Sem medições no período.")
    else:
        lines += [
            f"  Média {cpu['system_average']:.1f}% · maior média de 5 min {cpu['system_highest_5min']:.1f}% · "
            f"{cpu['windows_over_target']} de {cpu['samples']} intervalos de 5 min acima de 70% · "
            f"{_verdict(cpu['system_highest_5min'], TARGET_CPU_PERCENT, False)}",
            f"  Parcela média do VIGIL.AI: {cpu['vigil_average']:.1f}%" if cpu["vigil_average"] is not None else "",
        ]
    disk = report.get("disk") or {"samples": 0}
    lines += ["", "ESPAÇO EM DISCO DAS GRAVAÇÕES (medido a cada hora)"]
    if not disk["samples"]:
        lines.append("  Sem medições no período.")
    else:
        lines += [
            f"  Disco de {_gigabytes(disk['total_bytes'])} · livre no fim {_gigabytes(disk['free_bytes_last'])} · "
            f"menor espaço livre {_gigabytes(disk['free_bytes_lowest'])} ({disk['free_percent_lowest']:.1f}%) · "
            f"{disk['hours_below_15']} de {disk['samples']} medições abaixo de 15% livre",
            f"  Gravações do VIGIL.AI: {_gigabytes(disk['recordings_bytes_last'])} no fim · "
            f"maior volume {_gigabytes(disk['recordings_bytes_max'])} (a retenção apaga por prazo, não por espaço)",
        ]
    lines += [
        "",
        "FORA DESTE RELATÓRIO",
        "  Redução de perdas (critério principal): contagem de estoque na loja.",
        "  Detecção em cenas encenadas (meta ≥ 70%): registrar o resultado das cenas à parte.",
        "  Casos excluídos manualmente ou já removidos pela retenção não entram na contagem.",
    ]
    return "\n".join(line for line in lines if line is not None) + "\n"


def parse_day(text):
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"data inválida: {text!r} (use AAAA-MM-DD)") from None


def main(argv=None):
    parser = argparse.ArgumentParser(description="Relatório do piloto do VIGIL.AI (metas da seção 12).")
    parser.add_argument("--dados", type=Path, default=PROJECT_ROOT,
                        help="Pasta de dados ou cópia dela (padrão: raiz do projeto, em desenvolvimento).")
    parser.add_argument("--ate", type=parse_day, default=date.today(), help="Último dia, AAAA-MM-DD (padrão: hoje).")
    parser.add_argument("--de", type=parse_day, help="Primeiro dia, AAAA-MM-DD (padrão: 30 dias até --ate).")
    parser.add_argument("--horario", default="00:00-00:00",
                        help="Horário de funcionamento da loja, HH:MM-HH:MM (padrão: dia inteiro).")
    parser.add_argument("--casos", type=Path, help="Pasta dos casos, se a gravação não usa events/clips.")
    parser.add_argument("--saida", type=Path, help="Também grava o relatório em texto (UTF-8) neste arquivo.")
    parser.add_argument("--json", type=Path, help="Também grava os números em JSON neste arquivo.")
    args = parser.parse_args(argv)
    first_day = args.de or args.ate - timedelta(days=29)
    try:
        report = build_report(args.dados, first_day, args.ate, parse_hours(args.horario), cases_dir=args.casos)
    except ReportError as error:
        print(f"Erro: {error}", file=sys.stderr)
        return 2
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    text = format_report(report)
    sys.stdout.write(text)
    if args.saida:
        args.saida.write_text(text, encoding="utf-8-sig")
        print(f"Relatório gravado em {args.saida}")
    if args.json:
        args.json.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"Números gravados em {args.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
