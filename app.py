import sys

if __name__ == "__main__" and sys.argv[1:2] == ["--capture-worker"]:
    from capture.worker import main as capture_worker_main

    raise SystemExit(capture_worker_main())

import time
import json
import logging
import os
import shutil
from pathlib import Path

import cv2
import numpy as np

from capture.capture import Capture
from capture.health import CameraHealthMonitor
from capture.redaction import install_log_redaction, redact_text
from config import load_config
from detector.detector import Detector
from detector.pose import PoseEstimator
from detector.scheduling import AnalysisScheduler
from events import EventEngine
from events.exit_watcher import ExitWatcher
from events.hand_in_bag import BAG_LABELS, HandInBagDetector
from events.interactions import InteractionExtractor
from events.visit_rules import VisitCaseEngine
from integrations.telegram import TelegramNotifier
from integrations.outbox import prune_cancelled_deliveries
from integrations.telegram_hub_client import HubTelegramNotifier
from integrations.activation_probe import local_database, proof
from monitoring_activation import StoreActivation, direct_destination, hub_destination, scene_outcome
from recording import EventRecorder
from recording.cases import CaseManager, parse_quiet_hours
from recording.continuous import ContinuousRecorder
from recording.review import case_directory, cleanup_deleted_cases, prune_cases, prune_generic_incidents
from tracking import PersonEmbedder, VisitRegistry
from ui.renderer import Renderer
from observability.logging_setup import configure_logging
from observability.metrics import MetricsLog, PerformanceTracker, ResourceMonitor, disk_snapshot
from licensing import camera_limit
from runtime_paths import live_frame_path, load_environment_file, resolve_data_dir


LOGGER = logging.getLogger("vigilai.core")
if not logging.getLogger().handlers:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )
install_log_redaction()


BASE_DIR = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
# BASE_DIR holds the program and its models; DATA_DIR holds configuration,
# recordings, queues and logs. They differ only in an installed package.
DATA_DIR = resolve_data_dir(BASE_DIR, install_root=BASE_DIR.parent if getattr(sys, "frozen", False) else None)
load_environment_file(DATA_DIR)
configure_logging(DATA_DIR, "core", persist=getattr(sys, "frozen", False))
CONFIG_FILE = DATA_DIR / "config" / "config.yaml"
RUNTIME_STATUS_FILE = DATA_DIR / "runtime_status.json"
DISPLAY_CONTROL_FILE = DATA_DIR / "runtime_display.json"
RUNTIME_PREVIEW_DIR = DATA_DIR / "runtime_previews"
METRICS = MetricsLog(DATA_DIR / "logs" / "metricas")
PERFORMANCE = PerformanceTracker()
RESOURCES = ResourceMonitor()
# Both notifiers (direct bot and hub) record delivery time in the metrics.
TelegramNotifier.metrics = METRICS
PERFORMANCE_LIVE_SECONDS = 5.0
PERFORMANCE_SUMMARY_SECONDS = 300.0
config = load_config(str(CONFIG_FILE))
detector_config = config["detector"]
model_path = Path(detector_config["model_path"])
if not model_path.is_absolute():
    model_path = BASE_DIR / model_path
detector = Detector(
    str(model_path),
    detector_config["confidence"],
    detector_config.get("imgsz", 640),
    detector_config.get("classes"),
)
renderer = Renderer()
RUNTIME_PREVIEW_DIR.mkdir(parents=True, exist_ok=True)
captures = {}
engines = {}
recorders = {}
last_inference = {}
last_people = {}
latest = {}
last_seen = {}
last_connection_generations = {}
last_associations = {}
visit_registry = None
tracking_signature = None
tracking_error = None
interaction_extractor = None
visit_case_engine = None
exit_watcher = None
# Regra de mão na mochila/bolsa: o pose fornece as pessoas com os pontos do
# corpo e o detector de objetos roda com menos frequência (object_interval).
pose_estimator = None
pose_signature = None
hand_in_bag_detector = None
hand_in_bag_signature = None
object_interval = 0.4
last_object_run = {}
scheduler = AnalysisScheduler()
continuous_recorders = {}
case_manager = None
pilot_signature = None
store_activation = StoreActivation(DATA_DIR)
production_active = False
# Activation scene test: the rules run and each exit's outcome is recorded for
# the configurator, but no case is queued and no alert is sent.
scene_testing = False
last_heartbeat = 0.0
last_case_flush = 0.0
last_case_maintenance = float("-inf")
last_preview_write = {}
last_failed_config_mtime = -1
performance_status = {}
performance_samples = []
last_performance_live = time.monotonic()
last_performance_summary = time.monotonic()


def record_camera_outage(camera_id, since, until):
    """Availability history: every outage, alerted or not, with its duration."""
    # The name matches the camera list of core_started, so reports need no config.
    name = next((camera["name"] for camera in camera_configs_from(config)
                 if str(camera.get("id") or camera["name"]) == str(camera_id)), str(camera_id))
    METRICS.record("camera_outage", camera_id=str(camera_id), camera=name, since=round(since, 1),
                   until=round(until, 1), seconds=round(max(0.0, until - since), 1))


camera_health = CameraHealthMonitor(
    DATA_DIR / "state" / "camera_health.json",
    offline_after_seconds=(config.get("pilot", {}) or {}).get("camera_offline_alert_seconds", 30),
    on_outage_end=record_camera_outage,
)
# A visualização é aberta somente quando o usuário solicita pelo painel.
# O processamento das câmeras continua ativo mesmo sem janela aberta.
display_enabled = False
display_camera = None


def publish_live_frames(camera_name, frame, annotated):
    for markings, image in ((False, frame), (True, annotated)):
        path = live_frame_path(RUNTIME_PREVIEW_DIR, camera_name, markings=markings)
        temporary = path.with_suffix(".tmp.jpg")
        try:
            if cv2.imwrite(str(temporary), image, [cv2.IMWRITE_JPEG_QUALITY, 82]):
                temporary.replace(path)
        except (OSError, cv2.error) as error:
            LOGGER.debug("Não foi possível publicar o quadro ao vivo de %s: %s", camera_name, error)


def draw_zone(image, zone):
    height, width = image.shape[:2]
    x1, y1, x2, y2 = [float(value) for value in zone]
    left, right = sorted((int(x1 * width), int(x2 * width)))
    top, bottom = sorted((int(y1 * height), int(y2 * height)))
    cv2.rectangle(image, (left, top), (right, bottom), (0, 122, 255), 3)


def draw_zones(image, zones):
    """Desenha áreas nomeadas sobre o quadro de análise."""
    colors = {
        "products": (255, 170, 0),
        "checkout": (0, 200, 80),
        "entrance": (255, 190, 0),
        "exit": (0, 80, 255),
        "interest": (0, 122, 255),
    }
    height, width = image.shape[:2]
    for configured_zone in zones or []:
        if configured_zone.get("type") == "door":
            for direction, gate in (configured_zone.get("directions") or {}).items():
                if direction not in ("entrance", "exit"):
                    continue
                color = colors[direction]
                draw_zone(image, gate["coordinates"])
                ax, ay, bx, by = gate["arrow"]
                shift = 7
                dx, dy = (bx - ax) * width, (by - ay) * height
                length = max(1.0, (dx * dx + dy * dy) ** .5)
                offset_x, offset_y = -dy * shift / length, dx * shift / length
                start = (int(ax * width + offset_x), int(ay * height + offset_y))
                end = (int(bx * width + offset_x), int(by * height + offset_y))
                cv2.arrowedLine(image, start, end, color, 2, tipLength=.22)
                label = "Entrada" if direction == "entrance" else "Saida"
                cv2.putText(image, label, (end[0], max(17, end[1] - 8)), cv2.FONT_HERSHEY_SIMPLEX, .55, color, 2)
            continue
        coordinates = configured_zone.get("coordinates", [0, 0, 1, 1])
        x1, y1, x2, y2 = [float(value) for value in coordinates]
        left, right = sorted((int(x1 * width), int(x2 * width)))
        top, bottom = sorted((int(y1 * height), int(y2 * height)))
        color = colors.get(str(configured_zone.get("type", "interest")), (0, 122, 255))
        cv2.rectangle(image, (left, top), (right, bottom), color, 3)
        label = str(configured_zone.get("name", "Área monitorada"))
        cv2.putText(image, label, (left + 6, max(top - 8, 18)), cv2.FONT_HERSHEY_SIMPLEX, 0.55, color, 2)


def write_runtime_status(running):
    capture_errors = {}
    capture_states = {}
    for name, capture in captures.items():
        health = capture.status()
        capture_states[name] = health
        error = getattr(capture, "last_error", None)
        if error is not None:
            capture_errors[name] = {
                "code": getattr(error, "code", type(error).__name__),
                "message": redact_text(error),
                "detail": redact_text(getattr(error, "detail", "")),
            }
    payload = {
        "running": running,
        "timestamp": time.time(),
        "cameras": list(captures),
        "camera_limit": CAMERA_LIMIT,
        "errors": capture_errors,
        "capture_states": capture_states,
        "camera_outages": camera_health.outages,
        "performance": performance_status,
        "display_open": display_enabled,
        "display_camera": display_camera,
        "cross_camera_tracking": {
            "available": visit_registry is not None,
            "active_visits": len(visit_registry.visits) if visit_registry else 0,
            "error": tracking_error,
        },
        "pilot_cases": {
            "available": visit_case_engine is not None,
            "store_active": running and production_active,
            "scene_testing": running and scene_testing,
            "continuous_cameras": list(continuous_recorders),
            "telegram_deliveries": telegram_delivery_status(),
            "disk_free_bytes": recording_disk_free(),
        },
    }
    try:
        RUNTIME_STATUS_FILE.write_text(json.dumps(payload), encoding="utf-8")
    except OSError:
        pass


def telegram_delivery_status():
    try:
        if case_manager is not None and case_manager.notifier is not None:
            return case_manager.notifier.status()
    except Exception:
        LOGGER.exception("Falha ao consultar fila de notificações")
        return {"error": "unavailable"}
    return {}


def recording_disk_free():
    try:
        output = Path(config.get("recording", {}).get("output_dir", "events/clips"))
        if not output.is_absolute():
            output = DATA_DIR / output
        output.mkdir(parents=True, exist_ok=True)
        return shutil.disk_usage(output).free
    except OSError:
        return None


def poll_camera_health():
    # Outages are tracked even without Telegram, for the logs and availability.
    notifier = case_manager.notifier if case_manager is not None else None
    now = time.time()
    for camera in camera_configs_from(config):
        name = camera["name"]
        capture = captures.get(name)
        if capture is None:
            continue
        camera_id = camera.get("id") or name
        health = capture.status()
        transition = camera_health.observe(camera_id, health["state"] == "connected", now)
        if transition is None:
            continue
        kind, outage_id, elapsed = transition
        try:
            if kind == "offline":
                if notifier is not None and production_active:
                    notifier.camera_offline(outage_id, name, elapsed)
                LOGGER.warning("Câmera %s sem imagem há %.0f segundos", name, elapsed)
            else:
                if notifier is not None and production_active:
                    notifier.camera_recovered(outage_id, name, elapsed)
                LOGGER.info("Câmera %s recuperada após %.0f segundos", name, elapsed)
            camera_health.acknowledge(camera_id, kind, outage_id)
        except Exception:
            LOGGER.exception("Falha ao registrar transição de saúde da câmera %s", name)


def program_version():
    """Version recorded by the build in VERSION.json; "desenvolvimento" otherwise."""
    if not getattr(sys, "frozen", False):
        return "desenvolvimento"
    try:
        return str(json.loads((BASE_DIR.parent / "VERSION.json").read_text(encoding="utf-8")).get("version"))
    except (OSError, ValueError, AttributeError):
        return "desconhecida"


def _average(values):
    values = [value for value in values if isinstance(value, (int, float))]
    return round(sum(values) / len(values), 1) if values else None


def update_performance():
    """Refresh the live performance status and log a summary every 5 minutes."""
    global performance_status, last_performance_live, last_performance_summary
    now = time.monotonic()
    if now - last_performance_live >= PERFORMANCE_LIVE_SECONDS:
        window, cameras = PERFORMANCE.live.take()
        for name, capture in captures.items():
            camera = cameras.setdefault(name, {
                "frames_per_second": 0.0, "analyses_per_second": 0.0,
                "analysis_ms_avg": None, "analysis_ms_max": None,
            })
            camera["recording_frames_dropped"] = capture.status()["recording_frames_dropped"]
        resources = RESOURCES.snapshot()
        performance_status = {"window_seconds": window, "resources": resources, "cameras": cameras}
        if resources.get("available"):
            performance_samples.append(resources)
        last_performance_live = now
    if now - last_performance_summary < PERFORMANCE_SUMMARY_SECONDS:
        return
    window, cameras = PERFORMANCE.summary.take()
    samples = performance_samples[:]
    performance_samples.clear()
    last_performance_summary = now
    resources = {}
    if samples:
        resources = {
            "total_cpu_percent_avg": _average(sample["total_cpu_percent"] for sample in samples),
            "total_cpu_percent_max": max(sample["total_cpu_percent"] for sample in samples),
            "system_cpu_percent_avg": _average(sample["system_cpu_percent"] for sample in samples),
            "system_cpu_percent_max": max(sample["system_cpu_percent"] for sample in samples),
            "total_memory_bytes_max": max(sample["total_memory_bytes"] for sample in samples),
            "system_memory_percent_max": max(sample["system_memory_percent"] for sample in samples),
            "cpu_count": samples[-1]["cpu_count"],
        }
    for name, capture in captures.items():
        cameras.setdefault(name, {"frames_per_second": 0.0, "analyses_per_second": 0.0,
                                  "analysis_ms_avg": None, "analysis_ms_max": None})
        cameras[name]["recording_frames_dropped"] = capture.status()["recording_frames_dropped"]
    METRICS.record("performance", window_seconds=window, resources=resources, cameras=cameras)
    if resources:
        LOGGER.info("Desempenho em %.0f s: CPU do VIGIL.AI média %.1f%% (máx. %.1f%%), "
                    "CPU do computador média %.1f%% (máx. %.1f%%), memória do VIGIL.AI até %.0f MB",
                    window, resources["total_cpu_percent_avg"], resources["total_cpu_percent_max"],
                    resources["system_cpu_percent_avg"], resources["system_cpu_percent_max"],
                    resources["total_memory_bytes_max"] / 1024 / 1024)
    for name, camera in sorted(cameras.items()):
        average = camera["analysis_ms_avg"]
        LOGGER.info("Desempenho da câmera %s: %.1f quadros/s, %.1f análises/s, análise média %s, "
                    "quadros descartados na gravação %d",
                    name, camera["frames_per_second"], camera["analyses_per_second"],
                    f"{average:.0f} ms" if average is not None else "sem análises",
                    camera.get("recording_frames_dropped", 0))


def poll_display_control():
    global display_enabled, display_camera
    try:
        command = json.loads(DISPLAY_CONTROL_FILE.read_text(encoding="utf-8"))
        DISPLAY_CONTROL_FILE.unlink(missing_ok=True)
        if command.get("action") == "open":
            display_enabled = True
            display_camera = command.get("camera") or None
    except (OSError, ValueError, TypeError):
        pass


def is_enabled(camera):
    return camera.get("enabled", True) not in (False, 0, "false", "0")


CAMERA_LIMIT = camera_limit()


def camera_configs_from(current_config, *, warn=False):
    """Active cameras, at most CAMERA_LIMIT (the plan), in registration order."""
    capture_config = current_config["capture"]
    # O núcleo só pode iniciar fontes explicitamente cadastradas. O campo
    # legado ``capture.source`` não cria uma câmera automaticamente.
    configured = capture_config.get("cameras") or []
    supported = ("rtsp://", "rtsps://", "rtmp://", "rtmps://")
    cameras = []
    for camera in configured:
        if not isinstance(camera, dict) or not is_enabled(camera):
            continue
        source = camera.get("source")
        if not isinstance(source, str) or not source.lower().startswith(supported):
            LOGGER.warning("Cadastro %r ignorado: apenas fontes RTSP e RTMP são aceitas", camera.get("name"))
            continue
        cameras.append(camera)
    if len(cameras) > CAMERA_LIMIT:
        if warn:
            LOGGER.warning("O plano permite %d câmeras ativas; ignorando %s", CAMERA_LIMIT,
                           ", ".join(str(camera.get("name")) for camera in cameras[CAMERA_LIMIT:]))
        cameras = cameras[:CAMERA_LIMIT]
    return cameras


def camera_detection_classes(camera, fallback):
    configured = camera.get("detection", {}) or {}
    classes = configured.get("classes")
    return list(classes) if isinstance(classes, list) and classes else list(fallback or [])


def reload_runtime(new_config):
    global config, inference_interval, display_interval, display_size, camera_timeout
    global visit_registry, tracking_signature, tracking_error
    global interaction_extractor, visit_case_engine, exit_watcher
    global continuous_recorders, case_manager, pilot_signature
    global pose_estimator, pose_signature, hand_in_bag_detector, hand_in_bag_signature, object_interval

    new_detector_config = new_config.get("detector", {})
    detector.confidence = float(new_detector_config.get("confidence", detector.confidence))
    fallback_classes = new_detector_config.get("classes") or ["person"]
    capture_config = new_config.get("capture", {}) or {}
    connection_config = capture_config.get("connection", {}) or {}
    camera_list = camera_configs_from(new_config, warn=True)
    tracking_config = new_config.get("tracking", {}) or {}
    tracking_path = Path(tracking_config.get("model_path", "models/person-reidentification-retail-0287.xml"))
    if not tracking_path.is_absolute():
        tracking_path = BASE_DIR / tracking_path
    tracking_enabled = bool(camera_list) and tracking_config.get("enabled", True)
    signature = (
        tracking_enabled,
        str(tracking_path),
        float(tracking_config.get("min_similarity", 0.75)),
        float(tracking_config.get("min_margin", 0.12)),
        float(tracking_config.get("max_gap_seconds", 90)),
    )
    if signature != tracking_signature:
        visit_registry = None
        tracking_error = None
        if tracking_enabled:
            try:
                visit_registry = VisitRegistry(
                    PersonEmbedder(tracking_path),
                    min_similarity=signature[2],
                    min_margin=signature[3],
                    max_gap_seconds=signature[4],
                )
                LOGGER.info("Reidentificação entre câmeras disponível")
            except Exception as error:
                tracking_error = str(error)
                LOGGER.exception("Reidentificação entre câmeras indisponível")
        tracking_signature = signature
    # O detector executa uma inferência única com a união das classes usadas
    # pelas câmeras; cada EventEngine filtra o próprio perfil depois.
    configured_union = []
    for camera in camera_list:
        for class_name in camera_detection_classes(camera, fallback_classes):
            if class_name not in configured_union:
                configured_union.append(class_name)
    pilot_requested = bool(camera_list) and tracking_enabled and (new_config.get("pilot", {}) or {}).get("enabled", True)
    if pilot_requested:
        # The pilot's person/item rules need these detections independently of
        # the classes selected for legacy zone-entry notifications.
        required = ["person", "backpack", "handbag", "suitcase"]
        required.extend((new_config.get("pilot", {}) or {}).get("product_classes", ["bottle", "cup", "laptop", "cell phone"]))
        for class_name in required:
            if class_name not in configured_union:
                configured_union.append(class_name)
    detector.configure_classes(configured_union)

    previous_sources = {name: capture.source for name, capture in captures.items()}
    desired = {camera["name"]: camera for camera in camera_list}
    for name in list(captures):
        source_changed = name in desired and str(captures[name].source) != str(desired[name]["source"])
        if name not in desired or source_changed:
            captures[name].release()
            detector.reset_camera(name)
            if visit_registry is not None:
                visit_registry.reset_camera(name)
            if interaction_extractor is not None:
                interaction_extractor.reset_camera(name)
            if exit_watcher is not None:
                exit_watcher.reset_camera(name)
            scheduler.reset(name)
            last_object_run.pop(name, None)
            continuous = continuous_recorders.pop(name, None)
            if continuous is not None:
                continuous.close()
            captures.pop(name, None)
            engines.pop(name, None)
            recorder = recorders.pop(name, None)
            if recorder is not None:
                recorder.close()
            last_inference.pop(name, None)
            last_people.pop(name, None)
            latest.pop(name, None)
            last_seen.pop(name, None)
            last_connection_generations.pop(name, None)
            last_associations.pop(name, None)

    events_config = new_config.get("events", {})
    recording_config = new_config["recording"]
    pilot_config = new_config.get("pilot", {}) or {}
    camera_health.offline_after_seconds = max(
        1.0, float(pilot_config.get("camera_offline_alert_seconds", 30))
    )
    camera_health.update_active(camera.get("id") or camera["name"] for camera in camera_list)
    pilot_enabled = bool(camera_list) and visit_registry is not None and pilot_config.get("enabled", True)
    recording_root = Path(recording_config["output_dir"])
    if not recording_root.is_absolute():
        recording_root = DATA_DIR / recording_root
    product_classes = tuple(pilot_config.get("product_classes", ["bottle", "cup", "laptop", "cell phone"]))
    telegram_config = pilot_config.get("telegram", {}) or {}
    new_pilot_signature = (
        pilot_enabled,
        str(recording_root),
        product_classes,
        float(pilot_config.get("minimum_checkout_seconds", 15)),
        float(pilot_config.get("segment_seconds", 10)),
        float(pilot_config.get("retention_seconds", 900)),
        bool(telegram_config.get("enabled", False) or os.environ.get("VIGILAI_HUB_URL")),
        str(telegram_config.get("chat_id", "")),
        str(telegram_config.get("token_env", "VIGILAI_TELEGRAM_BOT_TOKEN")),
        int(pilot_config.get("evidence_clip_seconds", 30)),
        str(telegram_config.get("reviewer_id", "")),
        os.environ.get("VIGILAI_HUB_URL", ""),
        os.environ.get("VIGILAI_HUB_INSTALLATION_ID", ""),
        bool(telegram_config.get("notify_attention", False)),
        str(telegram_config.get("quiet_hours_start", "")),
        str(telegram_config.get("quiet_hours_end", "")),
        float(pilot_config.get("exit_absence_seconds", 3)),
    )
    if new_pilot_signature != pilot_signature:
        for continuous in continuous_recorders.values():
            continuous.close()
        continuous_recorders = {}
        if case_manager is not None:
            case_manager.close()
        interaction_extractor = None
        visit_case_engine = None
        exit_watcher = None
        hand_in_bag_detector = None
        case_manager = None
        notifier = None
        if new_pilot_signature[6]:
            try:
                if new_pilot_signature[11]:
                    notifier = HubTelegramNotifier(
                        outbox_path=DATA_DIR / "state" / "telegram-hub-outbox.sqlite3",
                        config_path=CONFIG_FILE,
                        store_name=str((new_config.get("store") or {}).get("name", "")).strip(),
                        review_directory=recording_root / "cases",
                        delivery_allowed=lambda: production_active,
                    )
                else:
                    notifier = TelegramNotifier(
                        new_pilot_signature[7], new_pilot_signature[8],
                        outbox_path=DATA_DIR / "state" / "telegram-outbox.sqlite3",
                        config_path=CONFIG_FILE,
                        store_name=str((new_config.get("store") or {}).get("name", "")).strip(),
                        reviewer_id=new_pilot_signature[10],
                        review_directory=recording_root / "cases",
                        delivery_allowed=lambda: production_active,
                    )
            except ValueError as error:
                LOGGER.error("Notificações Telegram desativadas: %s", error)
        if pilot_enabled:
            interaction_extractor = InteractionExtractor(product_classes=product_classes)
            visit_case_engine = VisitCaseEngine(minimum_checkout_seconds=new_pilot_signature[3])
            exit_watcher = ExitWatcher(absence_seconds=new_pilot_signature[16])
        if pilot_enabled or notifier is not None:
            case_manager = CaseManager(
                recording_root, review_fps=30.0, notifier=notifier,
                clip_seconds=new_pilot_signature[9],
                notify_attention=new_pilot_signature[13],
                quiet_hours=parse_quiet_hours(new_pilot_signature[14], new_pilot_signature[15]),
            )
        pilot_signature = new_pilot_signature
    if case_manager is not None and case_manager.notifier is not None:
        case_manager.notifier.store_name = str((new_config.get("store") or {}).get("name", "")).strip()[:80]
    configure_hand_in_bag(pilot_config.get("hand_in_bag", {}) or {}, pilot_enabled,
                          int(new_detector_config.get("imgsz", 640)))
    for name, camera in desired.items():
        if name not in captures:
            captures[name] = Capture(camera["source"], connection=connection_config,
                                     camera_name=name)
            last_inference[name] = 0.0
            last_people[name] = []
            last_associations[name] = {}
            last_connection_generations[name] = 0
            recorders[name] = EventRecorder(
                output_dir=str(recording_root / name),
                fps=recording_config["fps"],
                before_seconds=recording_config["before_seconds"],
                after_seconds=recording_config["after_seconds"],
                max_event_seconds=recording_config.get("max_event_seconds", 60),
            )
        else:
            captures[name].configure_connection(connection_config)
        if pilot_enabled and name not in continuous_recorders:
            continuous_recorders[name] = ContinuousRecorder(
                recording_root, camera.get("id") or name,
                fps=30.0,
                segment_seconds=new_pilot_signature[4],
                retention_seconds=new_pilot_signature[5],
            )
        zone = camera.get("zone", events_config.get("restricted_zone", [0, 0, 1, 1]))
        zones = camera.get("zones") or [{
            "id": "main",
            "name": camera.get("zone_name", "Área monitorada"),
            "type": camera.get("zone_type", "interest"),
            "coordinates": zone,
        }]
        if exit_watcher is not None and name in engines and engines[name].zones != zones:
            exit_watcher.reset_camera(name)
        recorders[name].register_areas(zones)
        engines[name] = EventEngine(
            zone,
            events_config.get("cooldown_seconds", 10),
            classes=camera_detection_classes(camera, fallback_classes),
            zones=zones,
            camera_id=camera.get("id") or name,
        )

    performance = new_config.get("performance", {})
    inference_interval = 1.0 / max(float(performance.get("inference_fps", 5)), 1.0)
    scheduler.configure(
        float(performance.get("inference_fps", 5)),
        float(performance.get("idle_inference_fps", 1)),
        float(performance.get("idle_after_seconds", 5)),
        bool(performance.get("motion_wakeup", True)),
    )
    display_interval = 1.0 / max(float(performance.get("display_fps", 20)), 1.0)
    display_size = tuple(performance.get("display_size", [640, 360]))
    camera_timeout = float(performance.get("camera_timeout_seconds", 5))
    config = new_config
    refresh_store_activation()
    for name in sorted(set(desired) - set(previous_sources)):
        LOGGER.info("Câmera ativada no núcleo: %s", name)
    for name in sorted(set(previous_sources) - set(desired)):
        LOGGER.info("Câmera removida do núcleo: %s", name)
    for name in sorted(set(desired) & set(previous_sources)):
        if str(previous_sources[name]) != str(desired[name]["source"]):
            LOGGER.info("Fonte da câmera atualizada no núcleo: %s", name)
    LOGGER.info("Configuração aplicada: %d câmera(s) ativa(s)", len(desired))
    if set(desired) != set(previous_sources):
        # Availability counts each camera only while it is configured.
        METRICS.record("cameras", cameras=sorted(desired))
    if case_manager is not None and continuous_recorders:
        case_manager.flush_due(visit_registry.visits if visit_registry is not None else {},
                               continuous_recorders)


def configure_hand_in_bag(hand_config, pilot_enabled, imgsz):
    """Load the pose model and the hand-in-bag rule when the pilot uses them."""
    global pose_estimator, pose_signature, hand_in_bag_detector, hand_in_bag_signature, object_interval

    enabled = bool(pilot_enabled and hand_config.get("enabled", True))
    pose_path = Path(hand_config.get("pose_model_path", "models/yolov8n-pose.pt"))
    if not pose_path.is_absolute():
        pose_path = BASE_DIR / pose_path
    signature = (enabled, str(pose_path), imgsz)
    if signature != pose_signature:
        pose_estimator = None
        if enabled:
            try:
                pose_estimator = PoseEstimator(str(pose_path), detector.confidence, imgsz)
            except Exception:
                LOGGER.exception("Regra de mão na mochila/bolsa indisponível: o modelo de pose não carregou")
        # The person source changes (pose or detector): restart the tracks.
        for name in captures:
            detector.reset_camera(name)
        pose_signature = signature
    if pose_estimator is not None:
        pose_estimator.confidence = detector.confidence
    object_interval = 1.0 / max(float(hand_config.get("object_detection_fps", 2.5)), 0.5)
    rule = (
        float(hand_config.get("bag_confidence", 0.35)),
        int(hand_config.get("min_observations", 2)),
        float(hand_config.get("window_seconds", 10)),
        float(hand_config.get("products_zone_seconds", 60)),
        bool(hand_config.get("require_products_zone", True)),
    )
    if pose_estimator is None or interaction_extractor is None:
        hand_in_bag_detector = None
    elif hand_in_bag_detector is None or rule != hand_in_bag_signature:
        hand_in_bag_detector = HandInBagDetector(
            bag_confidence=rule[0], min_observations=rule[1], window_seconds=rule[2],
            products_zone_seconds=rule[3], require_products_zone=rule[4],
        )
        LOGGER.info("Regra de mão na mochila/bolsa ativa (pose + objetos a %.1f/s)", 1.0 / object_interval)
    hand_in_bag_signature = rule
    detector.configure_class_confidence(
        {label: rule[0] for label in BAG_LABELS} if hand_in_bag_detector is not None else {})


def refresh_store_activation():
    global production_active, scene_testing, interaction_extractor, visit_case_engine, exit_watcher

    notifier = case_manager.notifier if case_manager is not None else None
    destination, test = "", "unlinked"
    try:
        if isinstance(notifier, HubTelegramNotifier):
            status = notifier.activation_status
            destination = hub_destination(notifier.client, status)
            test = status.get("activation_test")
        elif notifier is not None:
            destination, _, _, _ = direct_destination(config)
            if destination:
                with local_database(DATA_DIR) as db:
                    test = proof(db, "local", destination)
        active = interaction_extractor is not None and store_activation.status(config, destination, test)["active"]
        scenes = (not active and interaction_extractor is not None
                  and store_activation.scene_test_running(config))
    except Exception:
        LOGGER.exception("Falha ao verificar a ativação da loja")
        active = scenes = False
    if (active, scenes) != (production_active, scene_testing):
        if interaction_extractor is not None:
            interaction_extractor = InteractionExtractor(product_classes=pilot_signature[2])
            visit_case_engine = VisitCaseEngine(minimum_checkout_seconds=pilot_signature[3])
            exit_watcher = ExitWatcher(absence_seconds=pilot_signature[16])
            if hand_in_bag_detector is not None:
                hand_in_bag_detector.reset()
        production_active = active
        scene_testing = scenes
        LOGGER.info("Loja %s", "ativa para ocorrências e alertas" if active else
                    "em teste de cenas (sem alertas)" if scenes else "em configuração")


def record_scene_exit(exit_fact):
    """Evaluate an exit during the activation scene test and record the outcome only."""
    outcome = scene_outcome(visit_case_engine, exit_fact)
    store_activation.record_scene_outcome(outcome)
    LOGGER.info("Teste de cenas: saída %s, %d item(ns), %s", outcome["visit_id"], outcome["items"],
                f"caso {outcome['severity']} ({', '.join(outcome['reasons'])})" if outcome["case"] else "sem caso")


reload_runtime(config)
config_mtime = CONFIG_FILE.stat().st_mtime
write_runtime_status(True)
LOGGER.info("Núcleo iniciado: %d câmera(s) configurada(s)", len(captures))
METRICS.record("core_started", version=program_version(), cameras=sorted(captures))

try:
    while True:
        loop_started = time.monotonic()
        poll_display_control()
        current_mtime = None
        try:
            current_mtime = CONFIG_FILE.stat().st_mtime
            if current_mtime != config_mtime:
                time.sleep(0.05)
                updated_config = load_config(str(CONFIG_FILE))
                reload_runtime(updated_config)
                config_mtime = current_mtime
                last_failed_config_mtime = None
        except Exception:
            if current_mtime != last_failed_config_mtime:
                LOGGER.exception("Configuração alterada não pôde ser aplicada")
                last_failed_config_mtime = current_mtime
        if time.monotonic() - last_heartbeat >= 1.0:
            refresh_store_activation()
            poll_camera_health()
            update_performance()
            write_runtime_status(True)
            last_heartbeat = time.monotonic()

        now = time.monotonic()
        panels = []
        for name, capture in list(captures.items()):
            packets = capture.drain_recording_frames()
            for packet_index, (frame_id, frame, wall_now, generation) in enumerate(packets):
                if generation != last_connection_generations[name]:
                    recorders[name].reset_source()
                    if name in continuous_recorders:
                        continuous_recorders[name].close()
                    detector.reset_camera(name)
                    if visit_registry is not None:
                        visit_registry.reset_camera(name)
                    if interaction_extractor is not None:
                        interaction_extractor.reset_camera(name)
                    if exit_watcher is not None:
                        exit_watcher.reset_camera(name)
                    engines[name].reset_tracks()
                    scheduler.reset(name)
                    last_object_run.pop(name, None)
                    last_people[name] = []
                    last_associations[name] = {}
                    last_connection_generations[name] = generation
                packet_now = time.monotonic()
                last_seen[name] = packet_now
                PERFORMANCE.frame(name)
                if name in continuous_recorders:
                    try:
                        continuous_recorders[name].append(frame, wall_now)
                    except Exception:
                        LOGGER.exception("Falha na gravação contínua da câmera %s", name)
                events = []
                newest_packet = packet_index == len(packets) - 1
                try:
                    if newest_packet and scheduler.due(name, packet_now, frame):
                        analysis_started = time.perf_counter()
                        if pose_estimator is not None:
                            run_objects = packet_now - last_object_run.get(name, float("-inf")) >= 0.9 * object_interval
                            detections = detector.detect(frame, camera_id=name,
                                                         people=pose_estimator.estimate(frame),
                                                         run_objects=run_objects)
                            if run_objects:
                                last_object_run[name] = packet_now
                        else:
                            detections = detector.detect(frame, camera_id=name)
                        # Low-confidence bags only feed the hand-in-bag rule.
                        last_people[name] = detector.visible(detections)
                        last_associations[name] = (
                            visit_registry.observe(name, last_people[name], frame, observed_at=wall_now)
                            if visit_registry is not None else {}
                        )
                        events = engines[name].process(last_people[name], frame.shape)
                        if interaction_extractor is not None:
                            if production_active or scene_testing:
                                for fact in interaction_extractor.process(
                                    name, last_people[name], last_associations[name],
                                    engines[name].zones, frame.shape, wall_now,
                                ):
                                    visit_case_engine.observe(fact)
                                if hand_in_bag_detector is not None:
                                    for fact in hand_in_bag_detector.process(
                                        name, detections, last_associations[name],
                                        engines[name].zones, frame.shape, wall_now,
                                        bags=detector.last_raw_objects(name),
                                    ):
                                        visit_case_engine.observe(fact)
                            crossings = exit_watcher.observe(
                                name, last_people[name], last_associations[name],
                                engines[name].zones, frame.shape, wall_now,
                            )
                            events.extend({
                                **fact,
                                "type": "person_entered_door" if fact["type"] == "entrance" else "person_exited_door",
                                "zone_type": "door",
                                "label": "person",
                            } for fact in crossings)
                        for event in events:
                            if event["label"].casefold() == "person":
                                association = last_associations[name].get(event["track_id"])
                                if association is not None:
                                    event["visit_id"] = association.visit_id
                                    event["association_status"] = association.status
                        PERFORMANCE.analysis(name, time.perf_counter() - analysis_started)
                        scheduler.analyzed(name, packet_now, frame,
                                           any(item.label == "person" for item in last_people[name]))
                        last_inference[name] = packet_now
                    annotated = renderer.draw(frame, last_people[name], last_associations[name])
                    draw_zones(annotated, engines[name].zones)
                    cv2.putText(annotated, name, (15, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (255, 255, 255), 2)
                except cv2.error:
                    LOGGER.exception("OpenCV falhou ao processar a câmera %s", name)
                    continue
                except Exception:
                    LOGGER.exception("Erro inesperado ao processar a câmera %s", name)
                    continue
                if newest_packet:
                    latest[name] = annotated
                    if packet_now - last_preview_write.get(name, 0.0) >= 0.2:
                        publish_live_frames(name, frame, annotated)
                        last_preview_write[name] = packet_now
                try:
                    recorders[name].process(frame, events, annotated, timestamp=wall_now)
                except Exception:
                    LOGGER.exception("Falha ao gravar evento da câmera %s", name)
            if display_camera and name != display_camera:
                continue
            if name in latest and now - last_seen.get(name, 0) <= camera_timeout:
                panels.append(cv2.resize(latest[name], display_size))

        now = time.monotonic()
        if exit_watcher is not None and visit_registry is not None:
            connected_cameras = {
                name for name, capture in captures.items()
                if capture.status()["state"] == "connected" and now - last_seen.get(name, 0) <= camera_timeout
            }
            for exit_fact in exit_watcher.poll(time.time(), visit_registry.visits, connected_cameras):
                if scene_testing and not production_active:
                    try:
                        record_scene_exit(exit_fact)
                    except Exception:
                        LOGGER.exception("Falha ao registrar a saída do teste de cenas")
                    continue
                if not production_active:
                    continue
                case = visit_case_engine.observe(exit_fact)
                if case is not None:
                    try:
                        exit_camera = next(
                            (camera for camera in camera_configs_from(config)
                             if camera["name"] == exit_fact["camera_id"]), None
                        )
                        clip_seconds = exit_camera.get("evidence_clip_seconds") if exit_camera else None
                        case_manager.queue(case, clip_seconds=clip_seconds)
                    except Exception:
                        LOGGER.exception("Falha ao enfileirar caso %s", case["case_id"])

        if case_manager is not None and continuous_recorders and now - last_case_flush >= 1.0:
            case_manager.flush_due(visit_registry.visits if visit_registry is not None else {},
                                   continuous_recorders)
            last_case_flush = now

        if now - last_case_maintenance >= 3600:
            try:
                output_dir = case_directory(config, DATA_DIR).parent
                output_dir.mkdir(parents=True, exist_ok=True)
                disk = disk_snapshot(output_dir)
                METRICS.record("disk", **disk)
                if disk["total_bytes"] and disk["free_bytes"] / disk["total_bytes"] < 0.15:
                    LOGGER.warning("Espaço livre para gravações baixo: %.1f%% (%d bytes)",
                                   100 * disk["free_bytes"] / disk["total_bytes"], disk["free_bytes"])
                if case_manager is not None:
                    cleanup_deleted_cases(case_manager.directory)
                    queues = (DATA_DIR / "state" / "telegram-outbox.sqlite3",
                              DATA_DIR / "state" / "telegram-hub-outbox.sqlite3")
                    expired = prune_cases(case_manager.directory,
                                          outbox_path=queues,
                                          retention_days=(config.get("pilot") or {}).get("case_retention_days"))
                    for queue_path in queues:
                        prune_cancelled_deliveries(queue_path)
                    if expired:
                        LOGGER.info("Retenção de ocorrências: %d caso(s) expirado(s)", len(expired))
                generic_expired = prune_generic_incidents(
                    output_dir, days=int((config.get("recording") or {}).get("incident_retention_days", 30)))
                if generic_expired:
                    LOGGER.info("Retenção de incidentes comuns: %d expirado(s)", generic_expired)
            except Exception:
                LOGGER.exception("Falha na manutenção das ocorrências")
            last_case_maintenance = now

        if display_enabled and panels:
            try:
                columns = 1 if len(panels) == 1 else 2 if len(panels) <= 4 else 3
                rows = (len(panels) + columns - 1) // columns
                blank = np.zeros_like(panels[0])
                panels.extend([blank] * (rows * columns - len(panels)))
                grid_rows = [cv2.hconcat(panels[row * columns:(row + 1) * columns]) for row in range(rows)]
                cv2.imshow("VIGIL.AI", cv2.vconcat(grid_rows))
                try:
                    key = cv2.waitKey(1) & 0xFF
                except cv2.error:
                    LOGGER.exception("OpenCV falhou ao atualizar a janela de monitoramento")
                    key = -1
                if key == ord("q"):
                    display_enabled = False
                    try:
                        cv2.destroyWindow("VIGIL.AI")
                    except cv2.error:
                        LOGGER.exception("Falha ao fechar a janela de monitoramento")
                else:
                    try:
                        if cv2.getWindowProperty("VIGIL.AI", cv2.WND_PROP_VISIBLE) < 1:
                            display_enabled = False
                    except cv2.error:
                        LOGGER.exception("Falha ao consultar a janela de monitoramento")
                        display_enabled = False
            except cv2.error:
                LOGGER.exception("OpenCV falhou ao exibir os quadros")
                display_enabled = False
            except Exception:
                LOGGER.exception("Erro inesperado ao exibir os quadros")
                display_enabled = False
        elif display_enabled:
            # Mantém a fila de eventos do HighGUI processada mesmo sem quadro.
            try:
                cv2.waitKey(1)
            except cv2.error:
                pass
        time.sleep(max(0.001, display_interval - (time.monotonic() - loop_started)))
except Exception:
    LOGGER.exception("Núcleo encerrado após falha não tratada")
    raise
finally:
    write_runtime_status(False)
    for capture in captures.values():
        capture.release()
    for recorder in recorders.values():
        recorder.close()
    for recorder in continuous_recorders.values():
        recorder.close()
    if case_manager is not None:
        case_manager.close()
    try:
        cv2.destroyAllWindows()
    except cv2.error:
        LOGGER.exception("Falha ao fechar as janelas do OpenCV")
    METRICS.record("core_stopped")
    LOGGER.info("Núcleo finalizado")
