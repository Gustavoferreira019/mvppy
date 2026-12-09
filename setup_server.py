"""Painel local de configuração do MVP.

Execute com `python setup_server.py` e abra http://127.0.0.1:8765.
"""

from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from datetime import datetime
import json
import logging
import os
from pathlib import Path
import secrets
import shutil
import sys
import tempfile
import time
from urllib.parse import parse_qs, quote, urlsplit

import cv2
import numpy as np
import yaml
from config import load_config as load_yaml_config
from capture.source import SourceFailure, is_network_source, open_source, probe_source as safe_probe_source, safe_release
from events.door_crossing import normalize_door
from capture.redaction import install_log_redaction, redact_text
from recording.review import (case_directory, case_expiry_at, case_path, delete_case, export_case,
                              list_cases, preserve_case, read_available_case, review_case)
from recording.cases import parse_quiet_hours
from recording.retention import uses_current_policy
from integrations.rtmp_ingest import RtmpIngestManager, read_url, suggested_lan_ip, valid_key
from integrations.telegram_pairing import TelegramPairing, TelegramPairingError, TOKEN_ENV
from integrations.telegram_hub_client import HubClient
from integrations.telegram import DeliveryError
from integrations.activation_probe import local_database, proof, send_probe, test_document
from monitoring_activation import LOCK as ACTIVATION_LOCK, StoreActivation, direct_destination, hub_destination
from observability.logging_setup import configure_logging
from licensing import camera_limit
from runtime_paths import live_frame_path, load_environment_file, resolve_data_dir

# APP_ROOT serve os arquivos do programa em desenvolvimento (ui/, MediaMTX);
# ROOT é a pasta de dados: configuração, gravações, filas e logs.
APP_ROOT = Path(__file__).resolve().parent
if getattr(sys, "frozen", False):
    EXECUTABLE_DIR = Path(sys.executable).resolve().parent
    # Na versão instalada, data-dir.txt (na pasta do programa) aponta para a
    # pasta de dados fora de Arquivos de Programas, compartilhada com o núcleo.
    ROOT = resolve_data_dir(EXECUTABLE_DIR, install_root=EXECUTABLE_DIR.parent)
else:
    ROOT = resolve_data_dir(APP_ROOT)
load_environment_file(ROOT)
configure_logging(ROOT, "configurator", persist=getattr(sys, "frozen", False))
CONFIG_PATH = ROOT / "config" / "config.yaml"
RUNTIME_STATUS_PATH = ROOT / "runtime_status.json"
DISPLAY_CONTROL_PATH = ROOT / "runtime_display.json"
RUNTIME_PREVIEW_DIR = ROOT / "runtime_previews"
PREVIEW_AUTHORIZATIONS = {}
PREVIEW_AUTHORIZATION_TTL_SECONDS = 120

LOGGER = logging.getLogger("vigilai.setup")
if not logging.getLogger().handlers:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s [%(name)s] %(message)s")
install_log_redaction()


def load_config():
    return load_yaml_config(str(CONFIG_PATH))


def saved_rtmp_keys():
    cameras = load_config().get("capture", {}).get("cameras", []) or []
    return {
        key for camera in cameras
        if camera.get("source_type") == "rtmp_push"
        for key in [camera.get("rtmp_key", "")]
        if valid_key(key) and camera.get("source") == read_url(key)
    }


RTMP_BINARY = (EXECUTABLE_DIR / "mediamtx.exe") if getattr(sys, "frozen", False) else (APP_ROOT / "state" / "mediamtx" / "mediamtx.exe")
RTMP_MANAGER = RtmpIngestManager(ROOT, RTMP_BINARY, saved_rtmp_keys)
RTMP_UI_SCRIPT = Path(getattr(sys, "_MEIPASS", APP_ROOT)) / "ui" / "rtmp_setup.js"
FAVICON_PATH = Path(getattr(sys, "_MEIPASS", APP_ROOT)) / "ui" / "favicon.svg"
CONFIGURATOR_UI_CSS = Path(getattr(sys, "_MEIPASS", APP_ROOT)) / "ui" / "configurator_ui.css"
CONFIGURATOR_UI_SCRIPT = Path(getattr(sys, "_MEIPASS", APP_ROOT)) / "ui" / "configurator_ui.js"
TELEGRAM_PAIRING = TelegramPairing()


def save_config(config):
    """Persist configuration atomically so a close cannot leave partial YAML."""
    with ACTIVATION_LOCK:
        temporary = CONFIG_PATH.with_name(f"{CONFIG_PATH.name}.tmp")
        temporary.write_text(
            yaml.safe_dump(config, allow_unicode=True, sort_keys=False),
            encoding="utf-8",
        )
        StoreActivation(ROOT).invalidate_coverage(config)
        temporary.replace(CONFIG_PATH)


def activation_telegram(config, *, send=False):
    if os.environ.get("VIGILAI_HUB_URL"):
        client = HubClient()
        status = client.request("POST", "/v1/activation-test", {}, timeout=25) if send else (
            client.request("GET", "/v1/status", timeout=5)
        )
        return hub_destination(client, status), status.get("activation_test", "untested")
    destination, chat, reviewer, token_env = direct_destination(config)
    if not destination:
        if send:
            raise ValueError("Vincule o grupo e indique o responsável pela revisão.")
        return "", "unlinked"
    with local_database(ROOT) as db:
        status = proof(db, "local", destination)
        if send and status != "confirmed":
            def request(method, data, files):
                return TELEGRAM_PAIRING.request(method, data, files, token_env=token_env)

            send_probe(db, "local", destination, chat, reviewer, request, test_document(ROOT / "state"))
            status = "pending"
    return destination, status


def issue_preview_authorization(source):
    """Authorize a temporary preview only after its source passed a test."""
    token = secrets.token_urlsafe(24)
    now = time.monotonic()
    PREVIEW_AUTHORIZATIONS[token] = (str(source), now + PREVIEW_AUTHORIZATION_TTL_SECONDS)
    expired = [key for key, (_source, expires_at) in PREVIEW_AUTHORIZATIONS.items() if expires_at <= now]
    for key in expired:
        PREVIEW_AUTHORIZATIONS.pop(key, None)
    return token


def preview_is_authorized(source, token):
    if not token:
        return False
    authorization = PREVIEW_AUTHORIZATIONS.get(token)
    if not authorization:
        return False
    authorized_source, expires_at = authorization
    if expires_at <= time.monotonic():
        PREVIEW_AUTHORIZATIONS.pop(token, None)
        return False
    return authorized_source == str(source)


def runtime_status():
    try:
        with RUNTIME_STATUS_PATH.open("r", encoding="utf-8") as file:
            status = json.load(file)
        return status if status.get("running") and time.time() - float(status.get("timestamp", 0)) < 5 else {}
    except (OSError, ValueError, TypeError):
        return {}


def runtime_preview_path(camera_name):
    return live_frame_path(RUNTIME_PREVIEW_DIR, camera_name)


def probe_source(source):
    opened, width, height, _failure = safe_probe_source(source)
    return opened, width, height


def valid_rtmp_url(source):
    try:
        parsed = urlsplit(source)
        port = parsed.port
        return (
            parsed.scheme.lower() in {"rtmp", "rtmps"}
            and bool(parsed.hostname and parsed.path.strip("/"))
            and (port is None or port > 0)
            and not any(character.isspace() for character in source)
        )
    except ValueError:
        return False


class SetupHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        route = urlsplit(self.path).path
        if route == "/activation/status":
            return self._activation(route)
        if route in {"/monitor", "/monitor/frame"}:
            return self._live_monitor(route, urlsplit(self.path).query)
        if route == "/telegram/hub-status":
            if not os.environ.get("VIGILAI_HUB_URL"):
                return self._json({"error": "Serviço central não configurado."}, 404)
            try:
                return self._json(HubClient().request("GET", "/v1/status", timeout=5))
            except (ValueError, DeliveryError) as error:
                return self._json({"error": str(error)}, 503)
        if route == "/favicon.svg":
            try:
                data = FAVICON_PATH.read_bytes()
            except OSError:
                LOGGER.exception("Falha ao carregar o favicon")
                return self._respond("Ícone indisponível.", 500, "text/plain; charset=utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "image/svg+xml")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            return self.wfile.write(data)
        if route == "/test" and not hasattr(self, "_post_values"):
            return self._respond("Use POST para enviar dados da fonte.", 405, "text/plain; charset=utf-8")
        if route == "/snapshot":
            return self._respond("Use a prévia autorizada da câmera.", 410, "text/plain; charset=utf-8")
        if route == "/cases":
            return self._show_cases()
        if route == "/cases/download":
            return self._download_case()
        if route == "/cases/export":
            return self._export_case()
        if urlsplit(self.path).path == "/test":
            query = self._post_values
            source = query.get("source", [""])[0]
            source_type = query.get("type", [""])[0]
            camera_name = query.get("name", [""])[0].strip()
            try:
                current_config = load_config()
            except Exception:
                LOGGER.exception("Falha ao carregar a configuração durante o teste da fonte")
                return self._respond("[CONFIG_LOAD_ERROR] Não foi possível carregar config/config.yaml. Consulte o log do configurador.", 500, "text/plain; charset=utf-8")
            linked_sources = {str(camera.get("source")): str(camera.get("name", "Câmera"))
                              for camera in current_config.get("capture", {}).get("cameras", [])}
            if not camera_name:
                return self._respond("Informe o nome da câmera antes de testar.", 400, "text/plain; charset=utf-8")
            if source_type not in {"ip", "rtmp"} or source.isdigit():
                return self._respond("Selecione uma fonte RTSP ou RTMP válida.", 400, "text/plain; charset=utf-8")
            if source_type == "ip" and not source.lower().startswith(("rtsp://", "rtsps://")):
                return self._respond("Preencha protocolo, endereço IP, porta e caminho RTSP.", 400, "text/plain; charset=utf-8")
            if source_type == "rtmp" and not valid_rtmp_url(source):
                return self._respond("Informe uma URL de leitura RTMP ou RTMPS válida.", 400, "text/plain; charset=utf-8")
            if source in linked_sources:
                return self._respond(f"Esta fonte já está vinculada à câmera {escape(linked_sources[source])}. Edite esse cadastro para alterar a fonte.", 409, "text/plain; charset=utf-8")
            if not source:
                return self._respond("Preencha os campos obrigatórios antes de testar.", 400, "text/plain; charset=utf-8")
            opened, width, height, failure = safe_probe_source(source, log_failure=False)
            is_network = is_network_source(source)
            if opened:
                message = f"Conexão funcionando: {width}x{height}."
                LOGGER.info("Teste de fonte aprovado: câmera=%s tipo=%s resolução=%dx%d",
                            camera_name, source_type, width, height)
            elif is_network:
                message = "Falha na conexão com o stream. Verifique endereço, porta, credenciais e se há vídeo publicado."
            else:
                message = "Não foi possível abrir a fonte de vídeo."
            if failure is not None:
                LOGGER.warning("camera=%s operacao=testar_fonte tipo=%s codigo=%s resultado=sem_imagem",
                               camera_name, source_type, failure.code)
                message = f"{message} {failure.public_message()} Consulte o log do processo para detalhes."
            headers = {"X-Vigil-Preview-Token": issue_preview_authorization(source)} if opened else None
            return self._respond(message, 200 if opened else 502, "text/plain; charset=utf-8", headers)
        if urlsplit(self.path).path == "/stream":
            return self._stream(urlsplit(self.path).query)
        if urlsplit(self.path).path == "/snapshot":
            query = parse_qs(urlsplit(self.path).query)
            source = query.get("source", [""])[0]
            if not source:
                return self._respond("Fonte não informada.", 400, "text/plain; charset=utf-8")
            cap = None
            frame = None
            error_message = "[SNAPSHOT_FRAME_FAILED] Nao foi possivel capturar um quadro da fonte."
            try:
                cap, frame, _backend = open_source(source)
                opened = True
            except SourceFailure as error:
                LOGGER.warning("Snapshot rejeitado: codigo=%s", error.code)
                opened = False
                error_message = f"{error.public_message()} Consulte o log do processo para detalhes."
            except Exception:
                LOGGER.exception("Erro inesperado ao obter snapshot da fonte")
                opened = False
                error_message = "[SNAPSHOT_ERROR] O snapshot falhou. Consulte o log do processo para detalhes."
            finally:
                safe_release(cap, source, "snapshot")
            if not opened or frame is None:
                return self._respond(
                    error_message,
                    502,
                    "text/plain; charset=utf-8",
                )
            ok, encoded = cv2.imencode(".jpg", frame)
            if not ok:
                return self._respond("Falha ao codificar o quadro.", 500, "text/plain; charset=utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            try:
                self.wfile.write(encoded.tobytes())
            except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
                pass
            return
        if self.path != "/":
            self.send_error(404)
            return
        config = load_config()
        zone = config.get("events", {}).get("restricted_zone", [0, 0, 1, 1])
        recording = config.get("recording", {})
        default_evidence_clip = max(2, min(60, int(config.get("pilot", {}).get("evidence_clip_seconds", 30))))
        source = ""
        cameras = config.get("capture", {}).get("cameras", [])
        default_detection_classes = ["person", "backpack", "handbag", "suitcase"]
        detection_catalog = [
            ("Pessoas", "person", "Pessoa"),
            ("Volumes pessoais", "backpack", "Mochila"),
            ("Volumes pessoais", "handbag", "Bolsa"),
            ("Volumes pessoais", "suitcase", "Mala"),
            ("Objetos comuns", "bottle", "Garrafa"),
            ("Objetos comuns", "cup", "Copo"),
            ("Objetos comuns", "laptop", "Notebook"),
            ("Objetos comuns", "cell phone", "Celular"),
        ]
        detection_groups = {}
        for group, class_name, label in detection_catalog:
            detection_groups.setdefault(group, []).append((class_name, label))
        detection_options = "".join(
            f"<section class='detection-group' style='display:block;padding:14px;border:1px solid #dbe4f0;border-radius:11px;background:#fff'><h4 style='margin:0 0 10px;font-size:13px;color:#475467'>{escape(group)}</h4><div class='detection-options' style='display:grid;gap:7px'>"
            + "".join(
                f"<label class='detection-option' style='display:flex;align-items:center;justify-content:flex-start;gap:9px;width:100%;margin:0;padding:9px 10px;border-radius:8px;background:#f8fafc;font-weight:600;cursor:pointer'><input style='width:16px;height:16px;min-width:16px;margin:0;padding:0;accent-color:#4169e1;flex:0 0 16px' type='checkbox' name='detect_class' value='{escape(class_name)}'{' checked' if class_name in default_detection_classes else ''}><span>{escape(label)}</span></label>"
                for class_name, label in options
            )
            + "</div></section>"
            for group, options in detection_groups.items()
        )
        default_detection_data = json.dumps(default_detection_classes, ensure_ascii=False)
        runtime = runtime_status()
        def device_icon(camera):
            device_type = str(camera.get("device_type", camera.get("type", ""))).lower()
            name = str(camera.get("name", "")).lower()
            if any(value in f"{device_type} {name}" for value in ("nvr", "gravador")):
                return "▣"
            return "<span style='display:inline-block;position:relative;width:22px;height:15px;border-radius:3px;background:#667085'><span style='position:absolute;right:-5px;top:4px;width:6px;height:7px;border-radius:1px;background:#667085'></span><span style='position:absolute;left:6px;top:3px;width:9px;height:9px;border:2px solid #fff;border-radius:50%'></span></span>"

        def camera_runtime_state(camera):
            if str(camera.get("source", "")).isdigit():
                return "Fonte não suportada", "#b42318", "inactive"
            configured = camera.get("enabled", True) not in (False, 0, "false", "0")
            if not configured:
                return "Desativada", "#98a2b3", "inactive"
            health = (runtime.get("capture_states") or {}).get(camera.get("name"), {})
            state = health.get("state")
            if state == "connected":
                return "Ativa", "#12b76a", "active"
            if state == "connecting":
                return "Conectando", "#2e90fa", "active"
            if state == "reconnecting":
                retry = health.get("retry_in_seconds")
                suffix = f" em {retry:g}s" if isinstance(retry, (int, float)) else ""
                return f"Reconectando{suffix}", "#f79009", "inactive"
            if state == "stalled":
                return "Sem quadros", "#f04438", "inactive"
            return "Desativada", "#98a2b3", "inactive"

        green_dot = "iVBORw0KGgoAAAANSUhEUgAAAAgAAAAICAIAAABLbSncAAAAEUlEQVR42mMQ2p6FFTEMLQkA53tMwTO14RIAAAAASUVORK5CYII="
        gray_dot = "iVBORw0KGgoAAAANSUhEUgAAAAgAAAAICAIAAABLbSncAAAAEUlEQVR42mOYsWgzVsQwtCQAIdh7QTlgorsAAAAASUVORK5CYII="
        def camera_row(camera, index):
            label, color, state_class = camera_runtime_state(camera)
            return f"<button type='button' class='camera-card' style='display:flex;flex-direction:row;align-items:center;gap:12px;background:#f8fafc;color:#172033;border:1px solid #e4e9f2' onclick='openCamera({index})'><span class='camera-icon' aria-hidden='true' style='display:inline-flex;align-items:center;flex:0 0 28px;font-size:20px'>{device_icon(camera)}</span><span class='camera-card-content' style='display:flex;flex-direction:row;align-items:center;gap:12px'><strong>{escape(str(camera.get('name', 'Câmera')))}</strong><small class='camera-status {state_class}' style='display:inline-flex;align-items:center;gap:5px'><span aria-hidden='true' style='display:inline-block;width:8px;height:8px;flex:0 0 8px;border-radius:50%;background:{color}'></span>{escape(label)}</small></span></button>"

        camera_rows = "".join(camera_row(camera, index) for index, camera in enumerate(cameras))
        camera_data = json.dumps(cameras, ensure_ascii=False).replace("</", "<\\/")
        overview_cards = "".join(f"<div style='padding:14px;border:1px solid #e4e9f2;border-radius:10px;background:#f8fafc'><strong>{escape(str(camera.get('name', 'Câmera')))}</strong><br><span class='hint'>Fonte cadastrada · aguardando runtime</span></div>" for camera in cameras)
        page = f"""<!doctype html><html lang='pt-BR'><meta charset='utf-8'><title>VIGIL.AI</title><link rel='icon' type='image/svg+xml' href='/favicon.svg'>
<style>*{{box-sizing:border-box}}body{{margin:0;min-height:100vh;font:15px/1.5 -apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;color:#172033;background:linear-gradient(135deg,#eef4ff,#f8fafc)}}main{{max-width:860px;margin:38px auto;padding:34px;background:#fff;border:1px solid #e4e9f2;border-radius:18px;box-shadow:0 18px 45px rgba(37,55,88,.12)}}h1{{margin:5px 0 4px;font-size:30px}}.eyebrow{{margin:0;color:#4169e1;text-transform:uppercase;letter-spacing:.12em;font-size:12px;font-weight:800}}.intro{{margin:0 0 26px;color:#667085}}form{{display:grid;gap:13px}}label{{display:block;margin-top:4px;font-weight:700;color:#344054}}input,select{{width:100%;padding:11px 12px;margin-top:5px;border:1px solid #d0d5dd;border-radius:9px;background:#fff;color:#172033;font:inherit}}input:focus,select:focus{{outline:3px solid #dbe5ff;border-color:#4169e1}}.actions{{display:flex;gap:10px;flex-wrap:wrap;margin-top:5px}}button{{padding:11px 16px;border:0;border-radius:9px;background:#4169e1;color:white;font:600 14px inherit;cursor:pointer}}button:hover{{background:#3154bd;transform:translateY(-1px)}}button.secondary{{background:#e9efff;color:#3154bd}}.status{{display:none;margin-top:8px;padding:9px 11px;border-radius:8px;font-size:13px;font-weight:600}}.status.success{{display:block;color:#16794b;background:#e8f7ef;border:1px solid #a8e0c2}}.status.error{{display:block;color:#b42318;background:#fef0ef;border:1px solid #f5b8b3}}hr{{border:0;border-top:1px solid #e7ebf2;margin:30px 0 24px}}h2{{margin:0 0 12px;font-size:20px}}.preview-shell{{position:relative;margin-top:14px;min-height:80px;border-radius:12px;overflow:hidden;background:#f1f4f8}}.preview-shell img{{display:none;max-width:100%;width:640px}}.preview-shell canvas{{display:none;position:absolute;left:0;top:0;cursor:crosshair}}.hint{{color:#667085;font-size:13px;margin:6px 0 0}}@media(max-width:650px){{main{{margin:0;border-radius:0;padding:22px}}h1{{font-size:25px}}}}</style>
<main><p class='eyebrow'>VIGIL.AI · VIGILÂNCIA INTELIGENTE</p><h1>Monitoramento</h1><p class='intro'>Acompanhe suas câmeras e gerencie as fontes do sistema.</p><label>Seção</label><select id='sectionSelect' onchange='switchSection()'><option value='overview'>Monitoramento</option><option value='register'>Cadastrar câmera</option><option value='registered'>Câmeras cadastradas</option></select><div id='overviewSection'><h2>Visão geral</h2><p class='hint'>{len(cameras)} câmera(s) cadastrada(s). O processamento é iniciado pelo programa principal.</p><div style='display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:12px'>{overview_cards or '<div class="hint">Nenhuma câmera cadastrada ainda. Use o menu acima para começar.</div>'}</div></div><form id='cameraForm' method='post' onsubmit='return validateSave()'><h2 id='formTitle'>Cadastrar câmera</h2>
<label>Tipo de fonte</label><select id='sourceType' onchange='updateSourceMode()'><option value='ip'>Câmera de rede (RTSP)</option><option value='rtmp_push'>Câmera que envia RTMP</option><option value='rtmp'>Stream RTMP/RTMPS (URL de leitura)</option></select>
 <div id='ipControls' style='display:none'><label>Usuário</label><input id='rtspUser' placeholder='usuário da câmera'><label>Senha</label><input id='rtspPassword' type='password' placeholder='senha da câmera'><label>Endereço IP ou host *</label><input id='rtspHost' placeholder='192.168.1.50'><label>Fabricante</label><select id='vendor' onchange='buildPresetPath()'><option value='intelbras'>Intelbras / Dahua</option><option value='hikvision'>Hikvision</option><option value='custom'>Outro (caminho personalizado)</option></select><label>Canal</label><input id='channel' type='number' min='1' value='1' onchange='buildPresetPath()'><label>Stream</label><select id='stream' onchange='buildPresetPath()'><option value='main'>Principal</option><option value='sub'>Secundário</option></select><label>Protocolo *</label><select id='protocol'><option value='rtsp'>RTSP</option><option value='rtsps'>RTSPS</option></select><label>Porta *</label><input id='rtspPort' value='554' placeholder='554'><label>Caminho RTSP *</label><input id='rtspPath' placeholder='/caminho/da/camera' readonly></div>
<div id='rtmpControls' class='source-panel' style='display:none'><label>URL de leitura RTMP/RTMPS *</label><input id='rtmpUrl' type='text' inputmode='url' spellcheck='false' autocomplete='off' placeholder='rtmp://servidor:1935/live/camera'><p class='hint'>Use esta opção se outro servidor já disponibiliza uma URL de leitura. Para uma câmera que envia RTMP, escolha a opção acima.</p></div>
<section id='rtmpPushControls' class='source-panel' style='display:none;gap:10px;padding:16px;border:1px solid #dbe4f0;border-radius:11px;background:#f8fafc'><p class='hint' style='margin:0'>O VIGIL.AI gera o endereço de envio. Cole esse endereço no aplicativo da câmera e ative a transmissão RTMP.</p><label>Endereço deste computador na rede<input id='rtmpPublishHost' value='{escape(suggested_lan_ip())}' placeholder='Ex.: 192.168.1.10'></label><p class='hint'>Confirme que esse endereço é alcançável pela câmera. Este fluxo está pronto para rede local; pela internet, configure antes o acesso e a proteção da transmissão.</p><button id='createRtmpChannelButton' class='secondary' type='button' onclick='createRtmpChannel()'>Gerar endereço para câmera</button><div id='rtmpPublishDetails' style='display:none'><label>Endereço para configurar na câmera<input id='rtmpPublishUrl' readonly autocomplete='off'></label><button type='button' class='secondary' onclick='copyRtmpAddress()'>Copiar endereço</button><p id='rtmpPublishStatus' class='status' aria-live='polite'></p></div><input id='rtmpKey' name='rtmp_key' type='hidden'></section>
<section id='linkedRtmpAddress' style='display:none'><label>Endereço de envio vinculado<input id='linkedRtmpValue' readonly></label><p class='hint'>Use este endereço no aplicativo da câmera. A chave permanece a mesma após reiniciar.</p></section>
<div id='sourceInput' style='display:none'><input id='source' name='source' value='{escape(source)}' type='hidden'></div><p id='status' class='status'></p>
<input id='cameraId' name='camera_id' type='hidden'><label>Nome da câmera *</label><input name='camera_name' placeholder='Ex.: Entrada, Totem ou Estoque'>
<p id='nameStatus' class='status'></p><button class='secondary' type='button' onclick='testConnection()'>Testar conexão</button>
<section id='analysisSettings' class='analysis-settings' style='display:none;gap:14px;padding:20px;border:1px solid #dfe6f2;border-radius:14px;background:#fbfcff'>
<h3>Detecções monitoradas</h3><p class='hint'>Marque apenas as classes que importam para esta câmera. O VIGIL.AI registra um evento quando uma classe selecionada entra em uma área monitorada.</p><div class='info-callout' style='padding:11px 12px;border:1px solid #c9d7fb;border-radius:9px;background:#f2f6ff;color:#344054;font-size:13px;line-height:1.45'><strong>Como escolher:</strong> pessoa, mochila, bolsa e mala são úteis para cenários de acesso e prevenção de furtos. Objetos comuns devem ser ativados somente se forem relevantes para esse ponto, reduzindo alertas desnecessários.</div>
<div class='detection-grid'>{detection_options}</div><input id='detectionClasses' name='detection_classes' type='hidden'>
<h3>Áreas monitoradas</h3><p class='hint'>Desenhe os locais em que uma detecção deve gerar evento. Cada área salva seu nome, seus limites e o tipo escolhido.</p><div class='info-callout' style='padding:11px 12px;border:1px solid #c9d7fb;border-radius:9px;background:#f2f6ff;color:#344054;font-size:13px;line-height:1.45'><strong>Tipos de área:</strong> <b>Interesse</b> para uma região geral; <b>Produtos</b> para prateleiras ou expositores; <b>Totem</b> para o ponto de autoatendimento; <b>Entrada</b> e <b>Saída</b> para acessos. No Alpha, o tipo identifica a área na prévia e no evento; todas as áreas monitoram as classes selecionadas.</div>
<label>Nome da área</label><input id='zoneName' name='zone_name' value='Área monitorada' placeholder='Ex.: Área de produtos'>
<label>Tipo da área</label><select id='zoneType' name='zone_type'><option value='interest'>Área de interesse</option><option value='products'>Produtos</option><option value='checkout'>Totem</option><option value='door'>Porta</option><option value='entrance'>Entrada (área)</option><option value='exit'>Saída (área)</option></select>
<div id='zoneList' class='zone-list' aria-label='Áreas configuradas' style='display:flex;flex-wrap:wrap;gap:8px;margin:2px 0 4px'></div><p class='hint' style='margin:0'>Selecione uma área acima para editar seus dados ou excluí-la.</p><div class='zone-actions' style='display:flex;align-items:center;gap:12px;flex-wrap:wrap;margin-top:6px'><button id='addZoneButton' class='secondary' style='margin:0' type='button' onclick='addZone()'>Adicionar outra área</button><button id='removeZoneButton' class='danger-outline' style='margin:0;background:#fff;color:#b42318;border:1px solid #f5b8b3' type='button' onclick='removeSelectedZone()'>Excluir área selecionada</button></div>
<input id='zonesJson' name='zones_json' type='hidden'>
</section>
<section id='coordinatesPanel' class='form-panel' style='display:none;gap:14px;padding:20px;border:1px solid #dfe6f2;border-radius:14px;background:#fbfcff'><div class='panel-heading' style='display:flex;align-items:flex-start;justify-content:space-between;gap:16px'><div><h3 style='margin:0;color:#172b4d;font-size:17px'>Zona monitorada</h3><p class='hint'>Use a prévia para desenhar a área ou ajuste os limites abaixo.</p></div><span class='coordinate-scale' style='padding:4px 8px;border-radius:999px;background:#e9efff;color:#3154bd;font-size:12px;font-weight:700'>0 a 1</span></div><div class='coordinate-grid' style='display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px'><label style='display:block;margin:0;font-size:13px'>Esquerda<input name='x1' type='number' step='0.0001' min='0' max='1' value='{zone[0]}'></label><label style='display:block;margin:0;font-size:13px'>Topo<input name='y1' type='number' step='0.0001' min='0' max='1' value='{zone[1]}'></label><label style='display:block;margin:0;font-size:13px'>Direita<input name='x2' type='number' step='0.0001' min='0' max='1' value='{zone[2]}'></label><label style='display:block;margin:0;font-size:13px'>Base<input name='y2' type='number' step='0.0001' min='0' max='1' value='{zone[3]}'></label></div></section>
<section id='recordingSettings' class='form-panel' style='display:none;gap:14px;padding:20px;border:1px solid #dfe6f2;border-radius:14px;background:#fbfcff'><div class='panel-heading'><div><h3 style='margin:0;color:#172b4d;font-size:17px'>Clipe da possível ocorrência</h3><p class='hint'>Quando esta câmera registrar a saída que gera um caso, o clipe mostra metade do tempo antes e metade depois. Padrão: 30 segundos (15 + 15). O vídeo é enviado ao Telegram somente se tiver até 8 MB.</p></div></div><label style='display:block;margin:0;font-size:13px'>Duração total do clipe (segundos)<input id='evidenceClipSeconds' name='evidence_clip_seconds' type='number' step='1' min='2' max='60' required value='{default_evidence_clip}'></label><p id='clipSplitHint' class='hint' style='margin:0' aria-live='polite'></p><div class='panel-heading'><div><h3 style='margin:0;color:#172b4d;font-size:16px'>Clipes de passagem por área</h3><p class='hint'>Estes tempos controlam gravações comuns de entrada em áreas, separadas do clipe de possível ocorrência.</p></div></div><div class='recording-grid' style='display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px'><label style='display:block;margin:0;font-size:13px'>Segundos antes<input name='before' type='number' step='1' min='0' value='{int(float(recording.get("before_seconds", 10)))}'></label><label style='display:block;margin:0;font-size:13px'>Segundos depois<input name='after' type='number' step='1' min='0' value='{int(float(recording.get("after_seconds", 5)))}'></label></div></section>
<div class='actions'><button id='openCurrent' class='secondary' type='button' style='display:none' onclick='openCurrentCamera()'>Abrir monitoramento</button><button id='saveButton' class='primary' name='action' value='save'>Salvar configuração</button><button id='deleteCurrent' class='delete-current' type='button' style='display:none' onclick='deleteCurrentCamera()'>Excluir câmera</button></div></form><div id='registeredList'><hr><h2>Câmeras cadastradas <span class='section-count'>{len(cameras)}</span></h2><div class='camera-list'>{camera_rows or '<p class="hint">Nenhuma câmera cadastrada.</p>'}</div></div></main></html>"""
        page = page.replace("Vigilai", "VIGIL.AI")
        page = page.replace("font:15px/1.5 -apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif", "font:15px/1.5 Inter,ui-sans-serif,system-ui,-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif")
        page = page.replace("<option value='registered'>", "<option value='edit' style='display:none'>Editar câmera</option><option value='registered'>")
        page = page.replace("<label>Tipo de fonte</label>", "<label id='sourceTypeLabel'>Tipo de fonte</label>")
        page = page.replace("source.value=savedSource;", "source.value=savedSource; if(document.getElementById('linkedSourceValue')) document.getElementById('linkedSourceValue').value=savedSource;")
        page = page.replace("<div id='sourceInput'", "<div id='linkedSource' style='display:none'><label>Fonte vinculada</label><input id='linkedSourceValue' readonly></div><div id='sourceInput'")
        page = page.replace("<input id='cameraId' name='camera_id' type='hidden'>", "<input id='cameraId' name='camera_id' type='hidden'><input id='cameraNameValue' name='camera_name_value' type='hidden'>")
        page = page.replace("<input name='camera_name' placeholder=", "<input id='cameraName' name='camera_name' oninput=\"document.getElementById('cameraNameValue').value=this.value\" placeholder=")
        page = page.replace("<button class='secondary' type='button' onclick='testConnection()'>", "<button id='testConnectionButton' class='secondary' type='button' onclick='testConnection()'>")
        page = page.replace("<button class='primary' name='action' value='save'>", "<button id='saveButton' class='primary' name='action' value='save' style='display:none'>")
        page = page.replace("<button id='deleteCurrent' class='delete-current' type='button' style='display:none'", "<button id='deleteCurrent' class='delete-current' type='button' style='display:none;background:#c62828!important;color:#fff!important'")
        page = page.replace(f"value='{escape(source)}' type='hidden'", "value='' type='hidden'")
        page = page.replace("<h2 id='formTitle'>", "<h2 id='formTitle' style='margin-top:28px!important'>")
        page = page.replace("<div class='preview-shell'>", "<div class='preview-shell' style='display:inline-block;width:fit-content;max-width:100%'>")
        page = page.replace("img.onerror=()=>{{ img.style.display='none'; canvas.style.display='none'; retryButton.style.display='inline-block'; }}", "img.onerror=()=>{{ img.style.display='none'; canvas.style.display='none'; retryButton.style.display='none'; const message=document.getElementById('previewMessage'); if(message){{ message.textContent='A fonte já está sendo utilizada pelo monitoramento.'; message.style.display='block'; }} }}")
        page = page.replace("<div class='preview-shell'><img id='preview' alt=''><canvas id='zone'></canvas></div>", "<div class='preview-shell'><img id='preview' alt=''><canvas id='zone'></canvas></div><p id='previewMessage' class='hint' style='display:none'>A fonte já está sendo utilizada pelo monitoramento.</p>")
        page = page.replace("source.value=savedSource;", "source.value=savedSource; if(document.getElementById('linkedSourceValue')) document.getElementById('linkedSourceValue').value=savedSource;")
        # Posiciona o aviso de conexão imediatamente após o nome da câmera.
        page = page.replace("<p id='status' class='status'></p>\n<input id='cameraId'", "<input id='cameraId'")
        page = page.replace("<p id='nameStatus' class='status'></p>", "<p id='status' class='status'></p><p id='nameStatus' class='status'></p>")
        page = page.replace(f"<h2>Câmeras cadastradas <span class='section-count'>{len(cameras)}</span></h2>", f"<div style='display:flex;align-items:center;justify-content:space-between;gap:16px'><h2 style='margin:0'>Câmeras cadastradas</h2><span class='section-count' style='font-size:11px;color:#667085;margin-left:auto'>{len(cameras)} de {camera_limit()} do plano</span></div>")
        page = page.replace("</style>", ".camera-card-content{display:flex;align-items:center;gap:12px}.delete-current{background:#c62828!important;color:#fff!important}.delete-current:hover{background:#9f1d1d!important;color:#fff!important;transform:none}.section-count{display:inline;font-size:11px;font-weight:600;color:#667085;background:none;min-width:0;height:auto;margin-left:4px;padding:0;vertical-align:middle}#formTitle{margin-top:28px!important}.analysis-settings{display:grid;gap:10px;padding:16px;border:1px solid #e4e9f2;border-radius:12px;background:#f8fafc}.analysis-settings h3{margin:8px 0 0;font-size:16px}.detection-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:10px}.detection-group{display:flex;flex-wrap:wrap;gap:8px;margin:0;padding:10px;border:1px solid #dfe5ef;border-radius:9px;background:#fff}.detection-group legend{width:100%;font-weight:700;font-size:13px;color:#344054;padding:0 4px}.detection-option{display:flex;align-items:center;gap:7px;margin:0;font-weight:500;color:#172033}.detection-option input{width:auto;margin:0}.zone-list{display:flex;flex-wrap:wrap;gap:7px}.zone-chip{border:1px solid #d0d5dd;background:#fff;color:#344054;padding:7px 10px;border-radius:8px;font-size:12px}.zone-chip.selected{border-color:#4169e1;background:#e9efff;color:#3154bd}</style>")
        page = page.replace("</style>", ".preview-shell{display:inline-block;width:fit-content;max-width:100%;vertical-align:top}.preview-shell img{display:block}</style>")
        page = page.replace("</style>", "#registeredList>h2{display:flex;align-items:center;justify-content:space-between}#registeredList>h2 .section-count{margin-left:auto}.section-header{display:flex;align-items:center;justify-content:space-between;gap:16px}.section-header h2{margin:0}.section-header .section-count{margin-left:auto}.camera-status:before{display:none}</style>")
        page = page.replace("</main>", """
<div id='previewSection' style='display:none'><hr><h2>Prévia e zona monitorada</h2><button id='retryButton' class='secondary' style='display:none' type='button' onclick='loadPreview()'>Tentar novamente</button>
<div class='preview-shell'><img id='preview' alt=''><canvas id='zone'></canvas><div id='previewOverlay' style='display:none;position:absolute;inset:0;align-items:center;justify-content:center;color:#f2f4f7;font-size:24px;font-weight:700;background:#000'>OFFLINE</div></div>
<script>
const source=document.getElementById('source'), sourceType=document.getElementById('sourceType'), ipControls=document.getElementById('ipControls'), rtmpControls=document.getElementById('rtmpControls'), img=document.getElementById('preview'), canvas=document.getElementById('zone'), retryButton=document.getElementById('retryButton'), ctx=canvas.getContext('2d'), status=document.getElementById('status'), nameStatus=document.getElementById('nameStatus');
const registeredCameras={camera_data};
const defaultDetectionClasses={default_detection_data};
const defaultEvidenceClip={default_evidence_clip};
let configuredZones=[];
let selectedZoneIndex=0;
let selectedZoneId='';
function setDetectionClasses(classes){{ const selected=new Set((classes||[]).map(value=>String(value).toLowerCase())); document.querySelectorAll('[name=detect_class]').forEach(input=>input.checked=selected.has(input.value.toLowerCase())); syncDetection(); }}
function syncDetection(){{ const classes=Array.from(document.querySelectorAll('[name=detect_class]:checked')).map(input=>input.value); document.getElementById('detectionClasses').value=JSON.stringify(classes); }}
function escapeHtml(value){{ return String(value).replace(/[&<>"']/g,character=>({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[character])); }}
function currentZoneIndex(){{ const byId=configuredZones.findIndex(zone=>String(zone.id)===selectedZoneId); if(byId>=0)return byId; return Math.min(Math.max(selectedZoneIndex,0),Math.max(configuredZones.length-1,0)); }}
function renderZoneList(){{ const list=document.getElementById('zoneList'); list.style.cssText='display:flex;flex-wrap:wrap;gap:8px;margin:2px 0 4px'; list.innerHTML=configuredZones.map((zone,index)=>{{ const selected=String(zone.id)===selectedZoneId; const style=selected?'margin:0;background:#4169e1;color:#fff;border:1px solid #4169e1':'margin:0;background:#fff;color:#3154bd;border:1px solid #c9d7fb'; const label=zone.name||'Nova área'; return '<button type="button" class="zone-chip '+(selected?'selected':'')+'" style="'+style+'" onclick="selectZone('+index+')">Área '+(index+1)+': '+escapeHtml(label)+'</button>'; }}).join(''); const removeButton=document.getElementById('removeZoneButton'); if(removeButton){{ const canRemove=configuredZones.length>1; removeButton.disabled=!canRemove; removeButton.title=canRemove?'Excluir a área selecionada':'Mantenha pelo menos uma área monitorada'; }} }}
function selectZone(index,syncCurrent=true){{ if(syncCurrent)syncZones(); if(!configuredZones.length)return; const safeIndex=Math.min(Math.max(Number(index)||0,0),configuredZones.length-1); selectedZoneIndex=safeIndex; const zone=configuredZones[safeIndex]; selectedZoneId=String(zone.id); document.getElementById('zoneName').value=zone.name; document.getElementById('zoneType').value=zone.type; ['x1','y1','x2','y2'].forEach((key,i)=>document.querySelector('[name='+key+']').value=zone.coordinates[i]); renderZoneList(); drawZone(); }}
function setZones(zones){{ configuredZones=(zones&&zones.length?zones:[{{id:'main',name:'Área monitorada',type:'interest',coordinates:[0,0,1,1]}}]).map((zone,index)=>({{id:zone.id||('zone_'+index),name:zone.name||'Área monitorada',type:zone.type||'interest',coordinates:zone.coordinates||[0,0,1,1],directions:zone.directions}})); selectedZoneIndex=0; selectedZoneId=String(configuredZones[0].id); selectZone(0,false); }}
function syncZones(){{ if(!configuredZones.length)return; const index=currentZoneIndex(); selectedZoneIndex=index; const current=configuredZones[index]; selectedZoneId=String(current.id); current.name=document.getElementById('zoneName').value.trim(); current.type=document.getElementById('zoneType').value||'interest'; current.coordinates=['x1','y1','x2','y2'].map(key=>Number(document.querySelector('[name='+key+']').value)||0); configuredZones[index]=current; document.getElementById('zonesJson').value=JSON.stringify(configuredZones); renderZoneList(); }}
function addZone(){{ syncZones(); configuredZones.push({{id:'zone_'+Date.now(),name:'',type:'interest',coordinates:[0,0,1,1]}}); const index=configuredZones.length-1; selectedZoneIndex=index; selectedZoneId=String(configuredZones[index].id); selectZone(index,false); }}
function removeSelectedZone(){{ syncZones(); if(configuredZones.length<=1){{ status.className='status error'; status.style.display='block'; status.textContent='Mantenha pelo menos uma área monitorada.'; return; }} const index=currentZoneIndex(); const removed=configuredZones[index]; configuredZones.splice(index,1); const nextIndex=Math.min(index,configuredZones.length-1); selectedZoneIndex=nextIndex; selectedZoneId=String(configuredZones[nextIndex].id); status.className='status success'; status.style.display='block'; status.textContent='Área "'+removed.name+'" excluída.'; selectZone(nextIndex,false); }}
function setEditMode(editing){{ document.getElementById('formTitle').textContent=editing?'Editar câmera':'Cadastrar câmera'; document.getElementById('deleteCurrent').style.display=editing?'inline-block':'none'; document.getElementById('recordingSettings').style.display=editing?'none':'block'; }}
function openCamera(index){{ const camera=registeredCameras[index]; if(!camera)return; document.getElementById('sectionSelect').value='register'; switchSection(); document.getElementById('cameraId').value=camera.id||''; document.getElementById('deleteCurrent').style.display='inline-block'; document.querySelector('[name=camera_name]').value=camera.name||''; const savedSource=String(camera.source??''); const lowerSource=savedSource.toLowerCase(); sourceType.value=(lowerSource.startsWith('rtmp://')||lowerSource.startsWith('rtmps://'))?'rtmp':'ip'; updateSourceMode(); source.value=savedSource; if(sourceType.value==='rtmp') document.getElementById('rtmpUrl').value=savedSource; else {{ try {{ const url=new URL(savedSource); document.getElementById('protocol').value=url.protocol.replace(':',''); document.getElementById('rtspUser').value=decodeURIComponent(url.username||''); document.getElementById('rtspPassword').value=decodeURIComponent(url.password||''); document.getElementById('rtspHost').value=url.hostname||''; document.getElementById('rtspPort').value=url.port||'554'; document.getElementById('rtspPath').value=(url.pathname||'')+(url.search||''); }} catch(error) {{ }} }} ['x1','y1','x2','y2'].forEach((key,i)=>document.querySelector('[name='+key+']').value=(camera.zone||[0,0,1,1])[i]); setDetectionClasses((camera.detection||{}).classes&&camera.detection.classes.length?camera.detection.classes:defaultDetectionClasses); setZones(camera.zones||[{id:'main',name:camera.zone_name||'Área monitorada',type:camera.zone_type||'interest',coordinates:camera.zone||[0,0,1,1]}]); status.className='status success'; status.style.display='block'; status.textContent='Câmera carregada para edição.'; setTimeout(loadPreview,0); }}
function openCurrentCamera(){{ const id=document.getElementById('cameraId').value; if(id)window.open('/monitor?camera_id='+encodeURIComponent(id),'_blank','noopener'); }}
function deleteCurrentCamera(){{ const cameraId=document.getElementById('cameraId').value, name=document.querySelector('[name=camera_name]').value; if(!cameraId||!confirm('Excluir a câmera '+name+'?')) return; const data=new URLSearchParams({action:'delete',camera_id:cameraId}); fetch('/',{{method:'POST',headers:{{'Content-Type':'application/x-www-form-urlencoded'}},body:data}}).then(response=>{{ if(response.ok) location.reload(); else alert('Não foi possível excluir a câmera.'); }}).catch(()=>alert('Não foi possível excluir a câmera.')); }}
 function simplifyMenu(){{ const menu=document.getElementById('sectionSelect'); const overviewOption=menu.querySelector("option[value='overview']"); if(overviewOption) overviewOption.remove(); const overview=document.getElementById('overviewSection'); if(overview) overview.remove(); menu.querySelector("option[value='register']").textContent='Adicionar câmera'; menu.querySelector("option[value='registered']").textContent='Câmeras cadastradas'; document.querySelector('h1').textContent='Configuração do VIGIL.AI'; document.querySelector('.intro').textContent='Cadastre câmeras, defina zonas e ajuste as fontes do sistema.'; }}
function switchSection(){{ const section=document.getElementById('sectionSelect').value, form=document.getElementById('cameraForm'), list=document.getElementById('registeredList'), preview=document.getElementById('previewSection'); form.style.display=section==='register'?'grid':'none'; list.style.display=section==='registered'?'block':'none'; preview.style.display=section==='register'?'block':'none'; if(section==='register' && !document.getElementById('cameraId').value) setEditMode(false); }}
let lastSourceType='ip';
function buildRtsp(){{ const user=document.getElementById('rtspUser').value, pass=document.getElementById('rtspPassword').value, host=document.getElementById('rtspHost').value.trim(), port=document.getElementById('rtspPort').value.trim()||'554', path=document.getElementById('rtspPath').value.trim(); if(!host) return ''; const auth=user ? encodeURIComponent(user)+(pass?':'+encodeURIComponent(pass):'')+'@' : ''; return document.getElementById('protocol').value+'://'+auth+host+':'+port+(path?(path.startsWith('/')?path:'/'+path):''); }}
function buildPresetPath(){{ const vendor=document.getElementById('vendor').value, channel=document.getElementById('channel').value||'1', stream=document.getElementById('stream').value, path=document.getElementById('rtspPath'); if(vendor==='intelbras') path.value='/cam/realmonitor?channel='+channel+'&subtype='+(stream==='main'?'0':'1'); else if(vendor==='hikvision') path.value='/Streaming/Channels/'+channel+(stream==='main'?'01':'02'); else {{ path.readOnly=false; path.value=''; return; }} path.readOnly=true; }}
function syncSource(){{ if(sourceType.value==='ip') source.value=buildRtsp(); else if(sourceType.value==='rtmp') source.value=document.getElementById('rtmpUrl').value.trim(); }}
function validateSave(){{ syncSource(); syncDetection(); syncZones(); const name=document.querySelector('[name=camera_name]').value.trim(); nameStatus.className='status'; nameStatus.style.display='none'; if(!name){{ nameStatus.className='status error'; nameStatus.style.display='block'; nameStatus.textContent='Informe um nome para a câmera antes de salvar.'; return false; }} return true; }}
function updateSourceMode(){{ const type=sourceType.value; if(type!==lastSourceType){{ source.value=''; ['rtspUser','rtspPassword','rtspHost','rtspPath','rtmpUrl'].forEach(id=>document.getElementById(id).value=''); img.src=''; img.style.display='none'; canvas.style.display='none'; retryButton.style.display='none'; status.className='status'; status.textContent=''; status.style.display='none'; }} lastSourceType=type; ipControls.style.display=type==='ip'?'grid':'none'; rtmpControls.style.display=type==='rtmp'?'grid':'none'; if(type==='ip') buildPresetPath(); }}
function testConnection(){{
  syncSource(); status.className='status'; status.style.display='block'; const type=sourceType.value;
  if(type==='ip' && (!document.getElementById('rtspHost').value.trim() || !document.getElementById('rtspPort').value.trim() || !document.getElementById('rtspPath').value.trim())){{ status.className='status error'; status.textContent='Preencha endereço IP, porta e caminho RTSP antes de testar.'; return; }}
  if(type==='rtmp' && !(source.value.toLowerCase().startsWith('rtmp://')||source.value.toLowerCase().startsWith('rtmps://'))){{ status.className='status error'; status.textContent='Informe uma URL RTMP ou RTMPS de leitura.'; return; }}
  status.textContent='Testando conexão...';
  fetch('/test?type='+encodeURIComponent(type)+'&source='+encodeURIComponent(source.value)+'&name='+encodeURIComponent(document.querySelector('[name=camera_name]').value)).then(async response=>{{ const message=await response.text(); status.className='status '+(response.ok?'success':'error'); status.textContent=message; if(response.ok) loadPreview(); }}).catch(error=>{{ status.className='status error'; status.textContent='Não foi possível testar a fonte: '+(error.message||'falha de comunicação com o painel. Consulte o log do configurador.'); }});
}}
function loadPreview(){ if(!source.value){{ return; }} const overlay=document.getElementById('previewOverlay'); retryButton.style.display='none'; if(overlay) overlay.style.display='none'; img.style.display='none'; canvas.style.display='none'; img.onload=()=>{{ if(overlay) overlay.style.display='none'; img.style.display='block'; canvas.style.display='block'; retryButton.style.display='none'; canvas.width=img.clientWidth; canvas.height=img.clientHeight; drawZone(); }}; img.onerror=()=>{{ img.style.display='none'; canvas.style.display='none'; if(overlay){{ overlay.textContent='OFFLINE'; overlay.style.display='flex'; }} retryButton.style.display='inline-block'; clearTimeout(window.previewRetryTimer); window.previewRetryTimer=setTimeout(loadPreview,5000); }}; img.src='/stream?source='+encodeURIComponent(source.value)+'&t='+Date.now(); clearInterval(window.previewPollTimer); window.previewPollTimer=setInterval(()=>{{ if(source.value && previewSection.style.display!=='none') img.src='/stream?source='+encodeURIComponent(source.value)+'&t='+Date.now(); }},1500); }
function drawZone(){ ctx.clearRect(0,0,canvas.width,canvas.height); const colors={{products:'#f79009',checkout:'#12b76a',entrance:'#2e90fa',exit:'#f04438',interest:'#ff7a00'}}; configuredZones.forEach((zone,index)=>{{ if(zone.type==='door')return; const [x1,y1,x2,y2]=zone.coordinates.map((value,i)=>value*(i%2?canvas.height:canvas.width)); ctx.strokeStyle=colors[zone.type]||'#ff7a00'; ctx.lineWidth=index===selectedZoneIndex?4:2; ctx.strokeRect(x1,y1,x2-x1,y2-y1); ctx.font='bold 13px sans-serif'; ctx.fillStyle=ctx.strokeStyle; ctx.fillText(zone.name,x1+5,Math.max(15,y1-6)); }}); }
let start=null; canvas.addEventListener('mousedown',e=>{const r=canvas.getBoundingClientRect();start=[e.clientX-r.left,e.clientY-r.top];}); canvas.addEventListener('mouseup',e=>{if(!start)return;const r=canvas.getBoundingClientRect(),end=[e.clientX-r.left,e.clientY-r.top],x1=Math.min(start[0],end[0])/canvas.width,y1=Math.min(start[1],end[1])/canvas.height,x2=Math.max(start[0],end[0])/canvas.width,y2=Math.max(start[1],end[1])/canvas.height; [['x1',x1],['y1',y1],['x2',x2],['y2',y2]].forEach(([n,v])=>document.querySelector('[name='+n+']').value=v.toFixed(4));start=null;syncZones();drawZone();});
function refreshSelectedZone(){ syncZones(); drawZone(); }
document.getElementById('zoneName').addEventListener('input',refreshSelectedZone);
document.getElementById('zoneType').addEventListener('change',refreshSelectedZone);
['x1','y1','x2','y2'].forEach(name=>document.querySelector('[name='+name+']').addEventListener('input',refreshSelectedZone));
document.querySelectorAll('.camera-card').forEach(card=>card.addEventListener('click',()=>setEditMode(true)));
updateSourceMode(); simplifyMenu(); setEditMode(false); switchSection();
</script></div></main>""")
        # O bloco acima é uma string comum (e não uma f-string), então as chaves
        # duplicadas usadas para facilitar a leitura precisam voltar ao formato JS.
        page = page.replace("{{", "{").replace("}}", "}")
        page = page.replace("{camera_data}", camera_data)
        page = page.replace("{default_detection_data}", default_detection_data)
        page = page.replace("{default_evidence_clip}", str(default_evidence_clip))
        page = page.replace("img.onerror=()=>{ img.style.display='none'; canvas.style.display='none'; retryButton.style.display='inline-block'; }", "img.onerror=()=>{ img.style.display='none'; canvas.style.display='none'; retryButton.style.display='none'; const message=document.getElementById('previewMessage'); if(message){ message.textContent='A fonte já está sendo utilizada pelo monitoramento.'; message.style.display='block'; } }")
        page = page.replace("source.value=savedSource;", "source.value=savedSource; if(document.getElementById('linkedSourceValue')) document.getElementById('linkedSourceValue').value=savedSource;")
        page = page.replace("Vigilai", "VIGIL.AI")
        page = page.replace("</script></div>", """function showEditFields(editing){ const openCurrent=document.getElementById('openCurrent'); if(openCurrent) openCurrent.style.display=editing?'inline-block':'none'; const ids=['sourceTypeLabel','sourceType','ipControls','rtmpControls','sourceInput','status','testConnectionButton']; ids.forEach(id=>{ const element=document.getElementById(id); if(element) element.style.display=editing?'none':''; }); const linked=document.getElementById('linkedSource'); if(linked) linked.style.display=editing?'block':'none'; document.getElementById('cameraForm').style.display=editing?'grid':''; document.getElementById('previewSection').style.display=editing?'block':''; document.getElementById('registeredList').style.display='none'; document.getElementById('formTitle').textContent=editing?'Editar câmera':'Cadastrar câmera'; document.getElementById('deleteCurrent').style.display=editing?'inline-block':'none'; document.getElementById('recordingSettings').style.display='block'; if(editing) setMonitoringView(true); else { updateSourceMode(); setMonitoringView(false); } }
function resetNewCamera(){ document.getElementById('cameraId').value=''; document.querySelector('[name=camera_name]').value=''; sourceType.value='ip'; source.value=''; ['rtspUser','rtspPassword','rtspHost','rtspPath','rtmpUrl'].forEach(id=>document.getElementById(id).value=''); ['x1','y1','x2','y2'].forEach((key,i)=>document.querySelector('[name='+key+']').value=[0,0,1,1][i]); setDetectionClasses(defaultDetectionClasses); setZones([{id:'main',name:'Área monitorada',type:'interest',coordinates:[0,0,1,1]}]); img.src=''; img.style.display='none'; canvas.style.display='none'; retryButton.style.display='none'; status.className='status'; status.textContent=''; status.style.display='none'; updateSourceMode(); }
document.querySelectorAll('.camera-card').forEach(card=>card.addEventListener('click',()=>{ document.getElementById('sectionSelect').value='edit'; showEditFields(true); }));
 document.getElementById('sectionSelect').addEventListener('change',()=>{ if(document.getElementById('sectionSelect').value==='register'){ resetNewCamera(); showEditFields(false); } });
</script></div>""")
        page = page.replace("<div class='preview-shell'>", "<div class='preview-shell' style='display:inline-block;width:fit-content;max-width:100%'>")
        page = page.replace("if(response.ok) loadPreview();", "if(response.ok){ window.previewToken=response.headers.get('X-Vigil-Preview-Token')||''; setMonitoringView(true); loadPreview(); } else { window.previewToken=''; setMonitoringView(false); retryButton.style.display='inline-block'; }")
        page = page.replace("status.className='status error'; status.style.display='block'; status.textContent='Informe o nome da câmera antes de testar.'", "nameStatus.className='status error'; nameStatus.style.display='block'; nameStatus.textContent='Informe o nome da câmera antes de testar.'")
        page = page.replace("+'&source='+encodeURIComponent(source.value))", "+'&source='+encodeURIComponent(source.value)+'&name='+encodeURIComponent(document.querySelector('[name=camera_name]').value))")
        page = page.replace("function testConnection(){{ syncSource(); status.className='status';", "function testConnection(){{ syncSource(); nameStatus.className='status'; nameStatus.style.display='none'; status.className='status'; if(!document.querySelector('[name=camera_name]').value.trim()){{ nameStatus.className='status error'; nameStatus.style.display='block'; nameStatus.textContent='Informe o nome da câmera antes de testar.'; return; }}")
        page = page.replace("</script></div>", """function setMonitoringView(visible){ previewSection.style.display=visible?'block':'none'; const zoneLabel=Array.from(document.querySelectorAll('label')).find(label=>label.textContent.trim().startsWith('Zona')); if(zoneLabel){ zoneLabel.style.display=visible?'block':'none'; let field=zoneLabel.nextElementSibling; for(let i=0;i<4&&field;i++,field=field.nextElementSibling) field.style.display=visible?'block':'none'; } if(!visible){ img.style.display='none'; canvas.style.display='none'; retryButton.style.display='none'; clearInterval(window.previewPollTimer); } }
setMonitoringView(false);
</script></div>""")
        page = page.replace("resetNewCamera(); showEditFields(false);", "resetNewCamera(); showEditFields(false); setMonitoringView(false);")
        page = page.replace("setMonitoringView(false);\n</script></div>", "function setMonitoringView(visible){ previewSection.style.display=visible?'block':'none'; document.getElementById('analysisSettings').style.display=visible?'block':'none'; document.getElementById('recordingSettings').style.display=visible?'block':'none'; document.getElementById('saveButton').style.display=visible?'inline-block':'none'; const zoneLabel=Array.from(document.querySelectorAll('label')).find(label=>label.textContent.trim().startsWith('Zona')); if(zoneLabel){ zoneLabel.style.display=visible?'block':'none'; let field=zoneLabel.nextElementSibling; for(let i=0;i<4&&field;i++,field=field.nextElementSibling) field.style.display=visible?'block':'none'; } if(!visible){ img.style.display='none'; canvas.style.display='none'; retryButton.style.display='none'; clearInterval(window.previewPollTimer); } }\nsetMonitoringView(false);\n</script></div>")
        page = page.replace("<form id='cameraForm' method='post' onsubmit='return validateSave()'>", "<form id='cameraForm' method='post' onsubmit='return handleSave(event)'>")
        page = page.replace("setMonitoringView(false);\n</script></div>", """function handleSave(event){ event.preventDefault(); if(!validateSave()) return false; const button=document.getElementById('saveButton'); button.disabled=true; status.className='status'; status.style.display='block'; status.textContent='Salvando configuração...'; const form=document.getElementById('cameraForm'); const data=new URLSearchParams(new FormData(form)); data.set('action','save'); data.set('camera_name',document.querySelector('[name=camera_name]').value.trim()); data.set('source',source.value); fetch('/',{method:'POST',headers:{'Content-Type':'application/x-www-form-urlencoded;charset=UTF-8'},body:data.toString()}).then(async response=>{ const message=await response.text(); if(!response.ok) throw new Error(message.replace(/<[^>]*>/g,'').trim()||'Falha no servidor.'); status.className='status success'; status.textContent='Configuração salva com sucesso.'; document.getElementById('cameraId').value=data.get('camera_id')||''; setTimeout(()=>location.reload(),500); }).catch(error=>{ status.className='status error'; status.textContent=error.message||'Não foi possível salvar a configuração.'; }).finally(()=>{ button.disabled=false; }); return false; }
setMonitoringView(false);
</script></div>""")
        page = page.replace("</script></div>", "const _testConnection=testConnection; testConnection=function(){ syncSource(); return _testConnection(); };\n</script></div>")
        # O status de conexão deve ficar associado ao nome da câmera, logo abaixo
        # do campo, sem depender de reordenação via JavaScript no navegador.
        # A preview can only run after a successful test or while editing an
        # existing camera. This also cancels retry timers when the user leaves
        # the form, so a stale source can never reopen in the background.
        page = page.replace("</script></div>", """const _vigilSetMonitoringView=setMonitoringView;
window.__vigilPreviewAllowed=false;
setMonitoringView=function(visible){ window.__vigilPreviewAllowed=Boolean(visible); const coordinatesPanel=document.getElementById('coordinatesPanel'); if(coordinatesPanel) coordinatesPanel.style.display=visible?'grid':'none'; if(!visible){ clearInterval(window.previewPollTimer); clearTimeout(window.previewRetryTimer); img.onload=null; img.onerror=null; img.removeAttribute('src'); } const result=_vigilSetMonitoringView(visible); if(visible){ const analysis=document.getElementById('analysisSettings'), recording=document.getElementById('recordingSettings'); if(analysis) analysis.style.display='grid'; if(recording) recording.style.display='grid'; } return result; };
const _vigilLoadPreview=loadPreview;
loadPreview=function(){ if(!window.__vigilPreviewAllowed || previewSection.style.display==='none' || !source.value) return; return _vigilLoadPreview(); };
const _vigilSwitchSection=switchSection;
switchSection=function(){ _vigilSwitchSection(); const section=document.getElementById('sectionSelect').value; if(section!=='register' || !document.getElementById('cameraId').value) setMonitoringView(false); };
const _vigilOpenCamera=openCamera;
function updateClipSplit(){ const input=document.getElementById('evidenceClipSeconds'), seconds=Number(input.value), hint=document.getElementById('clipSplitHint'); hint.textContent=Number.isInteger(seconds)&&seconds>=2&&seconds<=60?'O clipe terá '+seconds/2+' s antes e '+seconds/2+' s depois da saída observada.':'Informe uma duração inteira entre 2 e 60 segundos.'; }
document.getElementById('evidenceClipSeconds').addEventListener('input',updateClipSplit);
openCamera=function(index){ _vigilOpenCamera(index); document.getElementById('evidenceClipSeconds').value=registeredCameras[index]?.evidence_clip_seconds??defaultEvidenceClip; updateClipSplit(); setMonitoringView(true); loadPreview(); };
const _vigilResetNewCamera=resetNewCamera;
resetNewCamera=function(){ _vigilResetNewCamera(); document.getElementById('evidenceClipSeconds').value=defaultEvidenceClip; updateClipSplit(); };
updateClipSplit();
setMonitoringView(false);
</script></div>""")
        page = page.replace(
            "'&t='+Date.now()",
            "'&token='+encodeURIComponent(window.previewToken||'')+'&t='+Date.now()",
        )
        page = page.replace("</style>", """
.source-panel{display:grid;gap:10px;padding:16px;border:1px solid #dfe6f2;border-radius:12px;background:#f8faff}
.field-heading{display:flex;align-items:center;justify-content:space-between;gap:12px}
.field-heading label{margin:0}
.compact-button{padding:8px 12px;font-size:13px;white-space:nowrap}
#cameraForm{gap:18px}
#cameraForm>h2{margin:12px 0 4px!important}
#cameraForm>label{margin-top:0}
.analysis-settings,.form-panel{display:grid;gap:14px;padding:20px;border:1px solid #dfe6f2;border-radius:14px;background:#fbfcff}
.analysis-settings h3,.form-panel h3{margin:0;color:#172b4d;font-size:17px}
.analysis-settings>.hint,.form-panel .hint{margin:0}
.detection-grid{grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:12px}
.detection-group{display:block!important;margin:0!important;padding:14px!important;border:1px solid #dbe4f0!important;border-radius:11px!important;background:#fff!important;min-width:0}
.detection-group h4{margin:0 0 10px;font-size:13px;color:#475467}
.detection-options{display:grid;gap:7px}
.detection-option{display:flex!important;align-items:center!important;justify-content:flex-start!important;gap:9px!important;width:100%!important;margin:0!important;padding:9px 10px!important;border:1px solid transparent;border-radius:8px;background:#f8fafc;font-weight:600!important;cursor:pointer}
.detection-option:hover{border-color:#b7c8f7;background:#f3f6ff}
.detection-option input{appearance:auto;width:16px!important;height:16px!important;min-width:16px!important;margin:0!important;padding:0!important;accent-color:#4169e1;flex:0 0 16px}
.detection-option span{line-height:1.2}
.info-callout{padding:11px 12px;border:1px solid #c9d7fb;border-radius:9px;background:#f2f6ff;color:#344054;font-size:13px;line-height:1.45}
.info-callout strong{color:#1d3e91}
.zone-editor{display:grid;gap:12px}
.zone-fields,.coordinate-grid,.recording-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}
.zone-fields label,.coordinate-grid label,.recording-grid label{margin:0;font-size:13px}
.panel-heading{display:flex;align-items:flex-start;justify-content:space-between;gap:16px}
.coordinate-scale{padding:4px 8px;border-radius:999px;background:#e9efff;color:#3154bd;font-size:12px;font-weight:700;white-space:nowrap}
.zone-list{gap:8px}
.zone-chip{padding:8px 11px}
#addZoneButton{justify-self:start;margin:0}
.zone-actions{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin-top:4px}
.zone-actions button{margin:0}
.danger-outline{background:#fff!important;color:#b42318!important;border:1px solid #f5b8b3!important}
.danger-outline:hover{background:#fef0ef!important;transform:none!important}
.danger-outline:disabled{cursor:not-allowed;opacity:.5;background:#f8fafc!important;color:#98a2b3!important;border-color:#d0d5dd!important}
#registeredList{padding-top:2px}
#registeredList .camera-list{display:grid;gap:10px}
.camera-card{width:100%;text-align:left;box-shadow:none}
.camera-card:hover{border-color:#b7c8f7!important;background:#f3f6ff!important}
@media(max-width:650px){.field-heading{align-items:flex-start;flex-direction:column}.compact-button{width:100%}.zone-fields,.coordinate-grid,.recording-grid{grid-template-columns:1fr}.panel-heading{flex-direction:column;gap:8px}.zone-actions{align-items:stretch;flex-direction:column}.zone-actions button{width:100%}}
</style>""")
        page = page.replace(
            "A c\ufffdmera s\ufffd \ufffd acessada ao detectar dispositivos ou testar a conex\ufffdo.",
            "A c&acirc;mera s&oacute; &eacute; acessada ao detectar dispositivos ou testar a conex&atilde;o.",
        )
        page = page.replace(
            "A c\u00e2mera s\u00f3 \u00e9 acessada ao detectar dispositivos ou testar a conex\u00e3o.",
            "A c&acirc;mera s&oacute; &eacute; acessada ao detectar dispositivos ou testar a conex&atilde;o.",
        )
        page = page.replace(
            "<label>Seção</label>",
            "<a href='/cases' style='display:inline-flex;margin:12px 0;padding:9px 14px;"
            "border-radius:8px;background:#eef2ff;color:#3154bd;text-decoration:none;font-weight:700'>"
            "Revisar ocorrências</a><label>Seção</label>",
            1,
        )
        # Credentials must never appear in browser request URLs.
        page = page.replace(
            "fetch('/test?type='+encodeURIComponent(type)+'&source='+encodeURIComponent(source.value)+'&name='+encodeURIComponent(document.querySelector('[name=camera_name]').value))",
            "fetch('/test',{method:'POST',headers:{'Content-Type':'application/x-www-form-urlencoded'},body:new URLSearchParams({type:type,source:source.value,name:document.querySelector('[name=camera_name]').value}).toString()})",
        )
        page = page.replace(
            "'/stream?source='+encodeURIComponent(source.value)+'&token='+encodeURIComponent(window.previewToken||'')",
            "'/stream?camera_id='+encodeURIComponent(document.getElementById('cameraId').value)+'&token='+encodeURIComponent(window.previewToken||'')",
        )
        page = page.replace("data.set('source',source.value); fetch('/'", "data.set('source',source.value); data.set('source_type',sourceType.value); data.set('rtmp_key',document.getElementById('rtmpKey').value); fetch('/'")
        rtmp_script = RTMP_UI_SCRIPT.read_text(encoding="utf-8")
        page = page.replace("</main>", f"<script>{rtmp_script}</script></main>")
        telegram = (config.get("pilot") or {}).get("telegram") or {}
        store_name = str((config.get("store") or {}).get("name") or "").strip()
        telegram_chat = str(telegram.get("chat_id") or "")
        telegram_title = str(telegram.get("chat_title") or "")
        telegram_enabled = bool(telegram.get("enabled") and telegram_chat)
        telegram_status = (
            f"Grupo vinculado: <strong>{escape(telegram_title or telegram_chat)}</strong>"
            if telegram_enabled else "Nenhum grupo vinculado. Os alertas estão desativados."
        )
        token_status = (
            "Token do bot disponível nesta instalação."
            if TELEGRAM_PAIRING.token() else
            f"Token ausente. Defina {TOKEN_ENV} e reinicie o VIGIL.AI antes de vincular."
        )
        telegram_panel = f"""<section id='telegramSection' style='display:none'>
<hr><h2>Alertas pelo Telegram</h2>
<p class='hint'>Esta instalação atende um cliente. Crie um grupo privado somente para esse cliente e adicione o bot. O Telegram usa o identificador do grupo; não é necessário informar o telefone de ninguém.</p>
<div style='padding:16px;border:1px solid #dbe4f0;border-radius:12px;background:#f8fafc;display:grid;gap:12px'>
<div><label>Nome da loja<input id='storeName' maxlength='80' value='{escape(store_name, quote=True)}'{' readonly' if store_name else ''} placeholder='Informe o nome usado nos alertas'></label><p class='hint'>O instalador define este nome para identificar os alertas. Depois de salvar, use Corrigir nome para alterá-lo.</p><div class='actions'><button type='button' class='secondary' id='storeNameUnlock' onclick='telegramUnlockStoreName()'{' style="display:none"' if not store_name else ''}>Corrigir nome</button><button type='button' class='secondary' onclick='telegramSaveStoreName()'>Salvar nome da loja</button></div></div>
<p style='margin:0'>{telegram_status}</p><p class='hint' style='margin:0'>{escape(token_status)}</p>
<ol style='margin:0;padding-left:20px'><li>Crie um bot próprio para esta instalação no BotFather e configure o token no ambiente.</li><li>Crie o grupo privado do cliente e adicione o bot.</li><li>Gere o código abaixo; peça à pessoa responsável pela revisão que envie o comando no grupo e clique em Verificar grupo. Essa conta do Telegram poderá concluir os casos pelos botões.</li><li>Envie uma mensagem de teste para confirmar o destino.</li></ol>
<div class='actions'><button type='button' class='secondary' onclick='telegramStart()'>Gerar código de vínculo</button><button type='button' class='secondary' onclick='telegramCheck()'>Verificar grupo</button></div>
<div id='telegramPairDetails' style='display:none'><p id='telegramBotName' class='hint'></p><label>Comando para enviar no grupo<input id='telegramCommand' readonly autocomplete='off'></label><p class='hint'>O código vence em 5 minutos e vale uma vez. Não compartilhe fora do grupo.</p></div>
<div class='actions'><button type='button' class='secondary' onclick='telegramTest()'{' disabled' if not telegram_enabled else ''}>Enviar mensagem de teste</button><button type='button' class='danger-outline' onclick='telegramDisconnect()'{' disabled' if not telegram_enabled else ''}>Desvincular grupo</button></div>
<p id='telegramMessage' class='status' role='status' aria-live='polite'></p></div></section>"""
        if os.environ.get("VIGILAI_HUB_URL"):
            try:
                hub = HubClient()
                hub_status = hub.request("GET", "/v1/status", timeout=5)
                if hub_status.get("linked"):
                    hub_content = ("<p id='hubStatus' data-linked='1'>Grupo vinculado: <strong>" +
                                   escape(str(hub_status.get("chat_title") or "Grupo privado")) +
                                   "</strong>. Alertas estão ativos. Para habilitar a revisão, "
                                   "um administrador do grupo deve responder a uma mensagem do responsável com /revisor@NomeDoBot.</p>"
                                   "<div class='actions'><button type='button' class='danger-outline' "
                                   "onclick='telegramHubUnbind()'>Desvincular grupo</button></div>")
                elif store_name:
                    enrollment = hub.request("POST", "/v1/enroll", {"store_name": store_name}, timeout=5)
                    hub_content = ("<p id='hubStatus' data-linked='0'>Aguardando o bot ser adicionado ao grupo.</p>"
                                   "<p><a class='hub-link' href='" + escape(enrollment["link"], quote=True) +
                                   "' target='_blank' rel='noopener'>Adicionar bot ao grupo desta loja</a></p>"
                                   "<p class='hint'>Use este link ao adicionar o bot. Ele vincula o grupo automaticamente e vence em 1 hora. "
                                   "Se vencer, atualize esta página para gerar outro.</p>")
                else:
                    hub_content = "<p id='hubStatus' data-linked='0'>Salve o nome da loja para obter o link do bot.</p>"
            except (ValueError, DeliveryError, KeyError) as error:
                hub_content = "<p class='status error'>Serviço central indisponível: " + escape(str(error)) + "</p>"
            telegram_panel = f"""<section id='telegramSection' style='display:none'>
<hr><h2>Alertas pelo Telegram</h2>
<p class='hint'>O instalador cria um grupo privado, adiciona o bot pelo link abaixo e inclui as pessoas do cliente. O vínculo é automático; não é preciso informar telefone nem token do bot nesta instalação.</p>
<div style='padding:16px;border:1px solid #dbe4f0;border-radius:12px;background:#f8fafc;display:grid;gap:12px'>
<div><label>Nome da loja<input id='storeName' maxlength='80' value='{escape(store_name, quote=True)}'{' readonly' if store_name else ''} placeholder='Informe o nome usado nos alertas'></label><p class='hint'>Depois de salvar, use Corrigir nome para uma alteração explícita.</p><div class='actions'><button type='button' class='secondary' id='storeNameUnlock' onclick='telegramUnlockStoreName()'{' style="display:none"' if not store_name else ''}>Corrigir nome</button><button type='button' class='secondary' onclick='telegramSaveStoreName()'>Salvar nome da loja</button></div></div>
{hub_content}<p id='telegramMessage' class='status' role='status' aria-live='polite'></p></div></section>"""
        policy_controls = f"""<div style='border-top:1px solid #dbe4f0;padding-top:14px'>
<h3>Preferências de alerta</h3>
<label style='display:flex;gap:10px;align-items:center'><input id='notifyAttention' type='checkbox' style='width:auto;margin:0'{' checked' if telegram.get('notify_attention') else ''}>Enviar também casos de Atenção ao grupo</label>
<p class='hint'>Por padrão, Atenção fica apenas em Ocorrências. Casos de Revisar geram aviso imediato.</p>
<div class='actions'><label>Silenciar das<input id='quietStart' type='time' value='{escape(str(telegram.get('quiet_hours_start') or ''), quote=True)}'></label><label>Até<input id='quietEnd' type='time' value='{escape(str(telegram.get('quiet_hours_end') or ''), quote=True)}'></label></div>
<p class='hint'>Deixe os dois horários vazios para manter alertas 24 horas. Durante o silêncio, os casos ficam no painel e não são enviados depois.</p>
<button type='button' class='secondary' onclick='telegramSavePolicy()'>Salvar preferências</button></div>"""
        telegram_panel = telegram_panel.replace("<p id='telegramMessage'", policy_controls + "<p id='telegramMessage'")
        page = page.replace("<option value='registered'>Câmeras cadastradas</option>",
                            "<option value='registered'>Câmeras cadastradas</option><option value='telegram'>Telegram</option>"
                            "<option value='activation'>Ativação da loja</option>", 1)
        telegram_script = (APP_ROOT / "ui" / "telegram_setup.js") if not getattr(sys, "frozen", False) else (Path(sys._MEIPASS) / "ui" / "telegram_setup.js")
        page = page.replace("</main>", telegram_panel + "<script>" + telegram_script.read_text(encoding="utf-8") + "</script></main>")
        page = page.replace(
            "</main>",
            "<style>" + CONFIGURATOR_UI_CSS.read_text(encoding="utf-8") + "</style>"
            "<script>" + CONFIGURATOR_UI_SCRIPT.read_text(encoding="utf-8") + "</script></main>",
        )
        self._respond(page)

    def _activation(self, route):
        try:
            submitted = {}
            if self.command == "POST":
                length = int(self.headers.get("Content-Length", "0"))
                if not 2 <= length <= 1024 or self.headers.get_content_type() != "application/json":
                    return self._json({"error": "Solicitação de ativação inválida."}, 400)
                submitted = json.loads(self.rfile.read(length))
                if not isinstance(submitted, dict):
                    return self._json({"error": "Solicitação de ativação inválida."}, 400)
            store = StoreActivation(ROOT)
            config = load_config()
            send = route == "/activation/test"
            try:
                destination, test = activation_telegram(config, send=send)
            except (ValueError, DeliveryError) as error:
                if route in {"/activation/status", "/activation/checks",
                             "/activation/scenes/start", "/activation/scenes/label"}:
                    destination, test = "", "unavailable"
                else:
                    return self._json({"error": str(error)}, 503)
            with ACTIVATION_LOCK:
                config = load_config()
                if not os.environ.get("VIGILAI_HUB_URL") and destination != direct_destination(config)[0]:
                    return self._json({"error": "O vínculo do Telegram mudou. Atualize o checklist."}, 409)
                if route in {"/activation/checks", "/activation/enable"}:
                    return self._json(store.save(config, destination, test, submitted,
                                                 activate=route == "/activation/enable"))
                if route == "/activation/scenes/start":
                    store.start_scenes(config, submitted)
                elif route == "/activation/scenes/label":
                    store.label_scene(config, submitted)
                return self._json(store.status(config, destination, test))
        except ValueError as error:
            return self._json({"error": str(error)}, 400)
        except Exception:
            LOGGER.exception("Falha no checklist de ativação da loja")
            return self._json({"error": "Não foi possível concluir a ação de ativação."}, 500)

    def _live_monitor(self, route, query_string):
        query = parse_qs(query_string)
        camera_id = query.get("camera_id", [""])[0]
        cameras = load_config().get("capture", {}).get("cameras", []) or []
        camera = next((item for item in cameras if camera_id and str(item.get("id")) == camera_id), None)
        if camera is None:
            return self._respond("Câmera não cadastrada.", 404, "text/plain; charset=utf-8")
        if route == "/monitor":
            return self._show_live_monitor(camera["name"])

        name = camera["name"]
        status = runtime_status()
        camera_state = (status.get("capture_states") or {}).get(name, {})
        if name not in status.get("cameras", []) or camera_state.get("state") != "connected":
            return self._respond("Câmera sem imagem ao vivo.", 503, "text/plain; charset=utf-8")
        markings = query.get("markings", ["1"])[0] != "0"
        path = live_frame_path(RUNTIME_PREVIEW_DIR, name, markings=markings)
        try:
            if time.time() - path.stat().st_mtime > 2:
                raise FileNotFoundError(path)
            frame = path.read_bytes()
        except OSError:
            return self._respond("Aguardando imagem da câmera.", 503, "text/plain; charset=utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "image/jpeg")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(frame)))
        self.end_headers()
        try:
            self.wfile.write(frame)
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
            pass

    def _show_live_monitor(self, camera_name):
        name = escape(camera_name)
        self._respond(f"""<!doctype html>
<html lang="pt-BR"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="icon" href="/favicon.svg"><title>{name} · VIGIL.AI</title>
<style>
body{{background:#101828;color:#f2f4f7;font:16px system-ui;margin:0}}
main{{max-width:1200px;margin:auto;padding:24px}}
header{{display:flex;align-items:center;justify-content:space-between;gap:16px;flex-wrap:wrap;margin-bottom:16px}}
h1{{font-size:20px;margin:0}}label{{display:flex;align-items:center;gap:8px;cursor:pointer}}
figure{{margin:0;background:#050a12;display:grid;place-items:center;min-height:180px;border-radius:12px;overflow:hidden}}
figure>*{{grid-area:1/1}}img{{max-width:100%;height:auto}}p{{padding:12px;text-align:center}}
</style>
<main>
  <header><h1>{name} · Ao vivo</h1><label><input type="checkbox" id="markings" checked> Mostrar marcações</label></header>
  <figure><img id="live-frame" alt="Imagem ao vivo de {escape(camera_name, quote=True)}" hidden><p id="live-status" role="status">Aguardando imagem da câmera.</p></figure>
</main>
<script>
const markings = document.getElementById('markings');
const frame = document.getElementById('live-frame');
const status = document.getElementById('live-status');
const query = new URLSearchParams(location.search);
let timer, request, currentImage;

async function refresh() {{
  const controller = new AbortController();
  request = controller;
  query.set('markings', markings.checked ? '1' : '0');
  try {{
    const response = await fetch('/monitor/frame?' + query, {{signal: controller.signal}});
    if (!response.ok) throw new Error('Imagem indisponível');
    const blob = await response.blob();
    if (controller.signal.aborted) return;
    const nextImage = URL.createObjectURL(blob);
    frame.src = nextImage;
    if (currentImage) URL.revokeObjectURL(currentImage);
    currentImage = nextImage;
    frame.hidden = false;
    status.hidden = true;
  }} catch (error) {{
    if (controller.signal.aborted) return;
    frame.hidden = true;
    status.textContent = 'Câmera sem imagem ao vivo. Tentando novamente…';
    status.hidden = false;
  }} finally {{
    if (!controller.signal.aborted) timer = setTimeout(refresh, frame.hidden ? 1000 : 200);
  }}
}}

markings.addEventListener('change', () => {{
  clearTimeout(timer);
  request?.abort();
  frame.hidden = true;
  refresh();
}});
window.addEventListener('pagehide', () => {{
  clearTimeout(timer);
  request?.abort();
  if (currentImage) URL.revokeObjectURL(currentImage);
}});
window.addEventListener('pageshow', event => {{ if (event.persisted) refresh(); }});
refresh();
</script></html>""")

    def _stream(self, query_string):
        query = parse_qs(query_string)
        cameras = load_config().get("capture", {}).get("cameras", []) or []
        camera_id = query.get("camera_id", [""])[0]
        camera = next((item for item in cameras if str(item.get("id")) == camera_id), None) if camera_id else None
        token = query.get("token", [""])[0]
        authorized = PREVIEW_AUTHORIZATIONS.get(token) if token else None
        source = str(camera.get("source")) if camera else (authorized[0] if authorized and authorized[1] > time.monotonic() else "")
        if source.isdigit():
            return self._respond("Fonte não suportada. Cadastre uma câmera RTSP ou RTMP.", 410, "text/plain; charset=utf-8")
        if not source:
            # A preview must come from a saved camera or from a successful test.
            return self._respond("Preview nao autorizada para esta fonte.", 403, "text/plain; charset=utf-8")
        status = runtime_status()
        if status.get("running") and camera and camera.get("name") in status.get("cameras", []):
            display_open = bool(status.get("display_open")) and status.get("display_camera") == camera.get("name")
            if display_open:
                # A câmera está sendo exibida pela janela principal. Não abrimos
                # uma segunda captura: mostramos o estado de uso sobre fundo escuro.
                frame = np.zeros((360, 640, 3), dtype=np.uint8)
            else:
                # O núcleo publica o último quadro para a configuração. O desfoque
                # deixa claro que é apenas uma referência, sem competir com a captura.
                frame = cv2.imread(str(runtime_preview_path(camera.get("name"))))
                if frame is None:
                    frame = np.zeros((360, 640, 3), dtype=np.uint8)
                else:
                    frame = cv2.GaussianBlur(frame, (31, 31), 0)
            message = "Câmera/NVR sendo utilizada"
            text_size = cv2.getTextSize(message, cv2.FONT_HERSHEY_SIMPLEX, 1.0, 2)[0]
            text_x = max(12, (frame.shape[1] - text_size[0]) // 2)
            text_y = max(32, (frame.shape[0] + text_size[1]) // 2)
            cv2.putText(frame, message, (text_x, text_y), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (235, 235, 235), 2, cv2.LINE_AA)
            ok, encoded = cv2.imencode(".jpg", frame)
            if ok:
                data = encoded.tobytes()
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
        cap = None
        try:
            cap, first_frame, _backend = open_source(source)
        except SourceFailure as error:
            LOGGER.warning("Stream rejeitado: codigo=%s", error.code)
            return self._respond(f"{error.public_message()} Consulte o log do processo para detalhes.", 502, "text/plain; charset=utf-8")
        except Exception:
            LOGGER.exception("Erro inesperado ao abrir stream da fonte")
            return self._respond("[STREAM_ERROR] O stream falhou. Consulte o log do processo para detalhes.", 502, "text/plain; charset=utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        try:
            ok, frame = True, first_frame
            while True:
                if not ok:
                    break
                ok, encoded = cv2.imencode(".jpg", frame)
                if not ok:
                    continue
                self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\n\r\n")
                self.wfile.write(encoded.tobytes())
                self.wfile.write(b"\r\n")
                time.sleep(0.1)
                try:
                    ok, frame = cap.read()
                except cv2.error:
                    LOGGER.exception("OpenCV falhou durante stream da fonte")
                    break
                except Exception:
                    LOGGER.exception("Erro inesperado durante stream da fonte")
                    break
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
            LOGGER.debug("Cliente encerrou o stream da fonte")
        except Exception:
            LOGGER.exception("Erro escrevendo stream da fonte")
        finally:
            safe_release(cap, source, "stream")

    def do_POST(self):
        route = urlsplit(self.path).path
        if route in {"/activation/test", "/activation/checks", "/activation/enable",
                     "/activation/scenes/start", "/activation/scenes/label"}:
            origin = self.headers.get("Origin", "")
            if origin and (urlsplit(origin).scheme != "http" or
                           urlsplit(origin).netloc != self.headers.get("Host", "")):
                return self._json({"error": "Origem da solicitação não autorizada."}, 403)
            return self._activation(route)
        if route.startswith("/telegram/"):
            origin = self.headers.get("Origin", "")
            if origin and (urlsplit(origin).scheme != "http" or
                           urlsplit(origin).netloc != self.headers.get("Host", "")):
                return self._json({"error": "Origem da solicitação não autorizada."}, 403)
            if route == "/telegram/hub-unbind":
                if not os.environ.get("VIGILAI_HUB_URL"):
                    return self._json({"error": "Serviço central não configurado."}, 404)
                try:
                    return self._json(HubClient().request("POST", "/v1/unbind", {}, timeout=5))
                except (ValueError, DeliveryError) as error:
                    return self._json({"error": str(error)}, 503)
            if route == "/telegram/store-name":
                length = int(self.headers.get("Content-Length", 0))
                if length < 1 or length > 512:
                    return self._json({"error": "Nome da loja inválido."}, 400)
                values = parse_qs(self.rfile.read(length).decode("utf-8"))
                name = " ".join(values.get("name", [""])[0].split())
                if not name or len(name) > 80:
                    return self._json({"error": "Informe um nome de loja com até 80 caracteres."}, 400)
                try:
                    config = load_config()
                    previous = str((config.get("store") or {}).get("name") or "").strip()
                    if previous and previous != name and values.get("confirm") != ["1"]:
                        return self._json({"error": "Confirme a correção do nome da loja."}, 409)
                    config.setdefault("store", {})["name"] = name
                    save_config(config)
                except (OSError, ValueError, TypeError):
                    LOGGER.exception("Falha ao salvar nome da loja")
                    return self._json({"error": "Não foi possível salvar o nome da loja."}, 500)
                if os.environ.get("VIGILAI_HUB_URL"):
                    try:
                        HubClient().request("POST", "/v1/store-name", {"store_name": name}, timeout=5)
                    except (ValueError, DeliveryError):
                        LOGGER.warning("Nome salvo localmente, mas sincronização com serviço Telegram falhou")
                        return self._json({"error": "Nome salvo localmente. Serviço Telegram indisponível; tente salvar novamente."}, 503)
                LOGGER.info("Nome da loja configurado para alertas")
                return self._json({"status": "saved", "name": name})
            if route == "/telegram/policy":
                length = int(self.headers.get("Content-Length", 0))
                if length < 1 or length > 512:
                    return self._json({"error": "Preferências inválidas."}, 400)
                values = parse_qs(self.rfile.read(length).decode("utf-8"), keep_blank_values=True)
                notify_attention = values.get("notify_attention", [""])[0] == "1"
                start = values.get("quiet_hours_start", [""])[0].strip()
                end = values.get("quiet_hours_end", [""])[0].strip()
                try:
                    parse_quiet_hours(start, end)
                    config = load_config()
                    telegram = config.setdefault("pilot", {}).setdefault("telegram", {})
                    telegram.update({"notify_attention": notify_attention,
                                     "quiet_hours_start": start, "quiet_hours_end": end})
                    save_config(config)
                except ValueError as error:
                    return self._json({"error": str(error)}, 400)
                except OSError:
                    LOGGER.exception("Falha ao salvar preferências de alerta")
                    return self._json({"error": "Não foi possível salvar as preferências."}, 500)
                return self._json({"status": "saved"})
            if int(self.headers.get("Content-Length", 0)) > 0:
                return self._json({"error": "Esta ação não aceita dados adicionais."}, 400)
            try:
                if route == "/telegram/pair":
                    if ((load_config().get("pilot") or {}).get("telegram") or {}).get("enabled"):
                        return self._json({"error": "Desvincule o grupo atual antes de criar outro vínculo."}, 409)
                    return self._json(TELEGRAM_PAIRING.start())
                if route == "/telegram/check":
                    group = TELEGRAM_PAIRING.check()
                    if group is None:
                        return self._json({"status": "waiting"})
                    TELEGRAM_PAIRING.request("sendMessage", {
                        "chat_id": group["chat_id"],
                        "text": "VIGIL.AI: grupo vinculado. Esta instalação enviará aqui alertas e clipes de possíveis ocorrências para revisão.",
                    })
                    config = load_config()
                    telegram = config.setdefault("pilot", {}).setdefault("telegram", {})
                    telegram.update({"enabled": True, "chat_id": group["chat_id"],
                                     "chat_title": group["title"],
                                     "reviewer_id": str(group["reviewer_id"]),
                                     "reviewer_name": group.get("reviewer_name", ""),
                                     "linked_at": secrets.token_hex(12),
                                     "token_env": TOKEN_ENV})
                    save_config(config)
                    return self._json({"status": "linked", "title": group["title"]})
                if route == "/telegram/test":
                    telegram = (load_config().get("pilot") or {}).get("telegram") or {}
                    if not telegram.get("enabled") or not telegram.get("chat_id"):
                        return self._json({"error": "Vincule um grupo antes de testar."}, 400)
                    TELEGRAM_PAIRING.request("sendMessage", {
                        "chat_id": telegram["chat_id"],
                        "text": "VIGIL.AI: mensagem de teste. Este grupo receberá os alertas desta instalação.",
                    })
                    return self._json({"status": "sent"})
                if route == "/telegram/disconnect":
                    config = load_config()
                    telegram = config.setdefault("pilot", {}).setdefault("telegram", {})
                    telegram.update({"enabled": False, "chat_id": "", "chat_title": "",
                                     "reviewer_id": "", "reviewer_name": ""})
                    save_config(config)
                    return self._json({"status": "disconnected"})
            except TelegramPairingError as error:
                LOGGER.warning("Ação de vínculo Telegram falhou: %s", error)
                return self._json({"error": str(error)}, 400)
            except OSError:
                LOGGER.exception("Falha ao salvar vínculo Telegram")
                return self._json({"error": "Não foi possível salvar o vínculo Telegram."}, 500)
            return self._json({"error": "Ação Telegram desconhecida."}, 404)
        if route in {"/rtmp/enroll", "/rtmp/status", "/rtmp/cancel"}:
            length = int(self.headers.get("Content-Length", 0))
            if length < 0 or length > 2048:
                return self._respond("Dados RTMP inválidos.", 400, "text/plain; charset=utf-8")
            values = {key: items[0] for key, items in parse_qs(self.rfile.read(length).decode("utf-8")).items()}
            if route == "/rtmp/enroll":
                if not values.get("name", "").strip():
                    return self._json({"error": "Informe o nome da câmera para gerar o endereço RTMP."}, 400)
                try:
                    key = RTMP_MANAGER.reserve()
                except (OSError, ValueError) as error:
                    LOGGER.exception("Falha ao reservar canal RTMP")
                    return self._json({"error": str(error)}, 503)
                return self._json({"key": key, "source": read_url(key), "port": 1935})
            key = values.get("key", "")
            if not RTMP_MANAGER.pending(key):
                return self._json({"error": "Canal RTMP expirado. Gere outro endereço."}, 404)
            if route == "/rtmp/cancel":
                RTMP_MANAGER.cancel(key)
                return self._json({"status": "cancelled"})
            if RTMP_MANAGER.error:
                return self._json({"error": RTMP_MANAGER.error}, 503)
            if not RTMP_MANAGER.stream_published(key):
                return self._json({"status": "waiting", "message": "Aguardando transmissão da câmera..."})
            source = read_url(key)
            cap = None
            try:
                cap, frame, _backend = open_source(source, network_open_timeout_seconds=3,
                                                   network_read_timeout_seconds=3)
                height, width = frame.shape[:2]
            except SourceFailure as error:
                LOGGER.warning("Canal RTMP publicou, mas não entregou quadro: %s", error.public_message())
                return self._json({"status": "waiting", "message": "Transmissão detectada; aguardando imagem válida."})
            finally:
                safe_release(cap, source, "teste RTMP")
            RTMP_MANAGER.mark_verified(key)
            return self._json({"status": "ready", "message": f"Vídeo recebido: {width}x{height}.",
                               "preview_token": issue_preview_authorization(source)})
        if urlsplit(self.path).path == "/test":
            length = int(self.headers.get("Content-Length", 0))
            if length < 1 or length > 8192:
                return self._respond("Dados da fonte inválidos.", 400, "text/plain; charset=utf-8")
            self._post_values = parse_qs(self.rfile.read(length).decode("utf-8"))
            try:
                return self.do_GET()
            finally:
                del self._post_values
        if route in {"/cases/review", "/cases/preserve", "/cases/delete"}:
            origin = self.headers.get("Origin", "")
            if origin and (urlsplit(origin).scheme != "http" or
                           urlsplit(origin).netloc != self.headers.get("Host", "")):
                return self._respond("Origem não autorizada.", 403, "text/plain; charset=utf-8")
            length = min(int(self.headers.get("Content-Length", 0)), 4096)
            values = {key: items[0] for key, items in parse_qs(self.rfile.read(length).decode("utf-8")).items()}
            try:
                directory = case_directory(load_config(), ROOT)
                case_id = values.get("case_id", "")
                if route == "/cases/review":
                    review_case(directory, case_id, values.get("decision", ""), values.get("note", ""))
                    LOGGER.info("Caso %s revisado manualmente: %s", case_id, values.get("decision", ""))
                elif route == "/cases/preserve":
                    preserve_case(directory, case_id, values.get("preserved") == "1")
                    LOGGER.info("Preservação do caso %s alterada", case_id)
                else:
                    if values.get("confirm") != case_id:
                        raise ValueError("Confirmação de exclusão inválida")
                    delete_case(directory, case_id, outbox_path=(ROOT / "state" / "telegram-outbox.sqlite3",
                                                               ROOT / "state" / "telegram-hub-outbox.sqlite3"))
            except (ValueError, OSError, json.JSONDecodeError) as error:
                LOGGER.warning("Revisão de caso rejeitada: %s", error)
                return self._respond(escape(str(error)), 400, "text/plain; charset=utf-8")
            self.send_response(303)
            self.send_header("Location", "/cases")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if urlsplit(self.path).path == "/monitor/open":
            length = int(self.headers.get("Content-Length", 0))
            values = {key: items[0] for key, items in parse_qs(self.rfile.read(length).decode()).items()}
            try:
                DISPLAY_CONTROL_PATH.write_text(
                    json.dumps({
                        "action": "open",
                        "camera": values.get("camera", "").strip() or None,
                        "timestamp": time.time(),
                    }),
                    encoding="utf-8",
                )
            except OSError:
                return self._respond(
                    "Não foi possível solicitar a abertura do monitoramento.",
                    500,
                    "text/plain; charset=utf-8",
                )
            return self._respond("Monitoramento solicitado.", 200, "text/plain; charset=utf-8")
        length = int(self.headers.get("Content-Length", 0))
        values = {key: items[0] for key, items in parse_qs(self.rfile.read(length).decode()).items()}
        if values.get("action") == "delete":
            config = load_config()
            camera_id = values.get("camera_id", "").strip()
            cameras = config.setdefault("capture", {}).setdefault("cameras", [])
            original_count = len(cameras)
            removed_camera = next((camera for camera in cameras if camera.get("id") == camera_id), None)
            cameras[:] = [camera for camera in cameras if camera.get("id") != camera_id]
            if len(cameras) == original_count:
                return self._respond("Câmera não encontrada.", 404, "text/plain; charset=utf-8")
            if not cameras:
                # Não deixe a fonte legada parecer uma câmera ativa depois da
                # exclusão do último cadastro.
                config.setdefault("capture", {})["source"] = None
            try:
                save_config(config)
            except Exception:
                LOGGER.exception("Falha ao salvar a configuração após excluir uma câmera")
                return self._respond("[CONFIG_SAVE_ERROR] Não foi possível salvar a exclusão. Consulte o log do configurador.", 500, "text/plain; charset=utf-8")
            LOGGER.info("Câmera excluída: id=%s nome=%s", camera_id,
                        removed_camera.get("name", "") if removed_camera else "")
            try:
                RTMP_MANAGER.refresh()
            except Exception:
                LOGGER.exception("Câmera excluída, mas o receptor RTMP ainda não atualizou os canais")
            return self._respond("Câmera excluída.", 200, "text/plain; charset=utf-8")
        source = values.get("source", "").strip()
        source_type = values.get("source_type", "").strip()
        rtmp_key = values.get("rtmp_key", "").strip()
        requested_id = values.get("camera_id", "").strip()
        existing_camera = next((camera for camera in load_config().get("capture", {}).get("cameras", []) or []
                                if camera.get("id") == requested_id), None)
        if source_type == "rtmp_push":
            if not valid_key(rtmp_key) or source != read_url(rtmp_key):
                return self._respond("Canal RTMP inválido.", 400, "text/plain; charset=utf-8")
            same_saved_channel = bool(existing_camera and existing_camera.get("source_type") == "rtmp_push"
                                      and existing_camera.get("rtmp_key") == rtmp_key
                                      and existing_camera.get("source") == source)
            if not same_saved_channel and not RTMP_MANAGER.verified(rtmp_key):
                return self._respond("Aguarde o vídeo da câmera antes de salvar.", 409, "text/plain; charset=utf-8")
        if not source:
            return self._respond("Informe uma fonte de vídeo.", 400, "text/plain; charset=utf-8")
        if source_type not in {"ip", "rtmp", "rtmp_push"} or source.isdigit():
            return self._respond("Somente fontes RTSP e RTMP são aceitas.", 400, "text/plain; charset=utf-8")
        if source_type == "ip" and not source.lower().startswith(("rtsp://", "rtsps://")):
            return self._respond("Informe uma URL RTSP ou RTSPS válida.", 400, "text/plain; charset=utf-8")
        if source_type in {"rtmp", "rtmp_push"} and not valid_rtmp_url(source):
            return self._respond("Informe uma URL RTMP ou RTMPS válida.", 400, "text/plain; charset=utf-8")
        if source.lower().startswith(("rtmp://", "rtmps://")) and not valid_rtmp_url(source):
            return self._respond("Informe uma URL RTMP ou RTMPS com servidor e caminho do stream.", 400, "text/plain; charset=utf-8")
        busy_cameras = load_config().get("capture", {}).get("cameras", []) or []
        if any(
            str(camera.get("source")) == source
            and camera.get("id") != requested_id
            for camera in busy_cameras
        ):
            return self._respond("Esta fonte já está vinculada a outra câmera ou NVR.", 409, "text/plain; charset=utf-8")
        if values.get("action") == "test":
            opened, width, height = probe_source(source)
            message = f"Conexão funcionando: {width}x{height}." if opened else "Não foi possível abrir essa fonte."
            return self._respond(f"<h1>{escape(message)}</h1><p><a href='/'>Voltar</a></p>")
        config = load_config()
        normalized_source = source
        def parse_number(value, default):
            try:
                return float(str(value).strip().replace(",", "."))
            except (TypeError, ValueError):
                return float(default)

        zone = [parse_number(values.get(k), d) for k, d in (("x1", 0), ("y1", 0), ("x2", 1), ("y2", 1))]
        try:
            detection_classes = json.loads(values.get("detection_classes", "[]"))
        except (TypeError, ValueError):
            detection_classes = []
        if not isinstance(detection_classes, list):
            detection_classes = []
        detection_classes = [str(value).strip() for value in detection_classes if str(value).strip()]
        if not detection_classes:
            return self._respond("Selecione pelo menos uma classe para monitorar.", 400, "text/plain; charset=utf-8")
        try:
            zones = json.loads(values.get("zones_json", "[]"))
        except (TypeError, ValueError):
            zones = []
        if not isinstance(zones, list) or not zones:
            zones = [{
                "id": "main",
                "name": values.get("zone_name", "Área monitorada").strip() or "Área monitorada",
                "type": values.get("zone_type", "interest").strip() or "interest",
                "coordinates": zone,
            }]
        normalized_zones = []
        for index, configured_zone in enumerate(zones):
            if not isinstance(configured_zone, dict):
                continue
            coordinates = configured_zone.get("coordinates", zone)
            if not isinstance(coordinates, list) or len(coordinates) != 4:
                coordinates = zone
            normalized_coordinates = [max(0.0, min(1.0, parse_number(value, 0))) for value in coordinates]
            normalized_coordinates[0], normalized_coordinates[2] = sorted((normalized_coordinates[0], normalized_coordinates[2]))
            normalized_coordinates[1], normalized_coordinates[3] = sorted((normalized_coordinates[1], normalized_coordinates[3]))
            zone_type = str(configured_zone.get("type") or "interest").strip()
            zone_data = {
                "id": str(configured_zone.get("id") or f"zone_{index}"),
                "name": str(configured_zone.get("name") or "Área monitorada").strip(),
                "type": zone_type,
                "coordinates": normalized_coordinates,
            }
            if zone_type == "door":
                try:
                    directions = normalize_door(configured_zone.get("directions"))
                except ValueError as error:
                    return self._respond(str(error), 400, "text/plain; charset=utf-8")
                zone_data["directions"] = directions
                zone_data["coordinates"] = (directions.get("entrance") or directions["exit"])["coordinates"]
            normalized_zones.append(zone_data)
        if not normalized_zones:
            normalized_zones = [{"id": "main", "name": "Área monitorada", "type": "interest", "coordinates": zone}]
        zone = normalized_zones[0]["coordinates"]
        capture = config.setdefault("capture", {})
        capture["source"] = normalized_source
        camera_name = values.get("camera_name", "").strip() or values.get("camera_name_value", "").strip() or values.get("name", "").strip() or "Câmera"
        cameras = capture.setdefault("cameras", [])
        camera_id = values.get("camera_id", "").strip() or camera_name.lower().replace(" ", "_")
        previous = next((camera for camera in cameras if camera.get("id") == camera_id), None)
        clip_raw = values.get("evidence_clip_seconds")
        if clip_raw is None or not str(clip_raw).strip():
            clip_raw = (previous or {}).get("evidence_clip_seconds",
                                               config.get("pilot", {}).get("evidence_clip_seconds", 30))
        try:
            clip_seconds = int(clip_raw)
        except (TypeError, ValueError):
            return self._respond("Informe uma duração inteira entre 2 e 60 segundos para o clipe.", 400,
                                 "text/plain; charset=utf-8")
        if not 2 <= clip_seconds <= 60:
            return self._respond("O clipe deve ter entre 2 e 60 segundos.", 400,
                                 "text/plain; charset=utf-8")
        enabled = previous.get("enabled", True) if previous else True
        limit = camera_limit()
        others = [camera for camera in cameras
                  if camera.get("id") != camera_id and camera.get("name") != camera_name]
        if enabled not in (False, 0, "false", "0") and sum(
                camera.get("enabled", True) not in (False, 0, "false", "0") for camera in others) >= limit:
            return self._respond(f"Seu plano permite até {limit} câmeras ativas. Exclua uma câmera "
                                 "ou fale com o suporte para ampliar o plano.", 409,
                                 "text/plain; charset=utf-8")
        entry = {
            "id": camera_id,
            "name": camera_name,
            "source": normalized_source,
            "zone": zone,
            "zones": normalized_zones,
            "detection": {"classes": detection_classes},
            "evidence_clip_seconds": clip_seconds,
            "enabled": enabled,
        }
        if source_type == "rtmp_push":
            entry["source_type"] = "rtmp_push"
            entry["rtmp_key"] = rtmp_key
        cameras[:] = [camera for camera in cameras if camera.get("id") != camera_id and camera.get("name") != camera_name]
        cameras.append(entry)
        config.setdefault("events", {})["restricted_zone"] = zone
        config.setdefault("recording", {})["before_seconds"] = int(parse_number(values.get("before"), 10))
        config.setdefault("recording", {})["after_seconds"] = int(parse_number(values.get("after"), 5))
        try:
            save_config(config)
        except Exception:
            LOGGER.exception("Falha ao salvar a configuração da câmera %s", camera_name)
            return self._respond("[CONFIG_SAVE_ERROR] Não foi possível salvar a configuração. Consulte o log do configurador.", 500, "text/plain; charset=utf-8")
        LOGGER.info("Câmera %s: id=%s nome=%s tipo=%s áreas=%d",
                    "atualizada" if previous else "cadastrada", camera_id, camera_name,
                    source_type, len(normalized_zones))
        try:
            if source_type == "rtmp_push":
                RTMP_MANAGER.commit(rtmp_key)
            else:
                RTMP_MANAGER.refresh()
        except Exception:
            LOGGER.exception("Câmera salva, mas o receptor RTMP ainda não atualizou os canais")
        self._respond("<h1>Configuração salva.</h1><p>O programa principal aplicará a alteração automaticamente.</p><p><a href='/'>Voltar</a></p>")

    def _show_cases(self):
        try:
            config = load_config()
            cases = list_cases(case_directory(config, ROOT))
            retention = (config.get("pilot") or {}).get("case_retention_days")
            storage = case_directory(config, ROOT).parent
            usage = shutil.disk_usage(storage if storage.exists() else ROOT)
            free_percent = 100 * usage.free / usage.total if usage.total else 0
            storage_notice = (f"<p><b>Espaço livre para gravações:</b> {usage.free / 1024 ** 3:.1f} GiB "
                              f"({free_percent:.1f}% do disco)."
                              + (" Atenção: espaço baixo; revise os casos preservados e o armazenamento." if free_percent < 15 else "")
                              + "</p>")
        except (OSError, ValueError, TypeError):
            LOGGER.exception("Falha ao listar casos")
            return self._respond("Não foi possível consultar as ocorrências.", 500, "text/plain; charset=utf-8")
        cards = []
        status_labels = {"recording": "Gravando clipe", "ready": "Clipe pronto", "processing": "Montando clipe", "failed": "Falha ao montar clipe", "no_video": "Sem vídeo"}
        decision_labels = {"not_paid": "Não pago", "paid": "Pago", "false_alarm": "Alarme falso",
                           "uncertain": "Inconclusivo", "possible_theft": "Possível furto",
                           "confirmed_theft": "Furto confirmado pelo revisor"}
        for case in cases:
            case_id = escape(case["case_id"])
            timestamp = datetime.fromtimestamp(float(case.get("ended_at", 0))).strftime("%d/%m/%Y %H:%M:%S")
            reasons = ", ".join(sorted({reason for item in case.get("items", []) for reason in item.get("reasons", [])}))
            reason_labels = {"totem_nao_observado": "totem não observado", "tempo_no_totem_curto": "tempo no totem curto", "caixa_nao_observado": "totem não observado", "tempo_no_caixa_curto": "tempo no totem curto", "possivel_ocultacao": "possível ocultação", "mao_na_bolsa": "mão na mochila/bolsa", "associacao_incerta": "associação incerta"}
            readable_reasons = ", ".join(reason_labels.get(reason, reason) for reason in reasons.split(", ") if reason)
            video = ""
            if case.get("video_status") == "ready":
                video = f"<a class='download' href='/cases/download?id={quote(case_id)}'>Baixar clipe da ocorrência</a>"
                video += f" <a class='download' href='/cases/export?id={quote(case_id)}'>Exportar caso completo</a>"
            review = case.get("review") or {}
            if not review.get("decision") and time.time() - float(case.get("ended_at", 0)) >= 48 * 3600:
                overdue = "<p><strong>Pendente de revisão há pelo menos 48 horas</strong></p>"
            else:
                overdue = ""
            level_label = "Atenção" if case.get("severity") == "attention" else "Revisar"
            review_label = decision_labels.get(review.get("decision"), "Aguardando revisão")
            preserved = bool(review.get("preserved"))
            deadline = case_expiry_at(case, retention, output_dir=storage)
            if deadline is not None:
                retention_label = ("Preservado até " if preserved else "Disponível até ") + \
                    datetime.fromtimestamp(deadline).strftime("%d/%m/%Y às %H:%M")
                if uses_current_policy(case, storage) and time.time() >= deadline:
                    video = ""
                    retention_label = "Prazo encerrado"
            else:
                retention_label = ("Preservação legada sem data de exclusão" if preserved else
                                   "Retenção indisponível")
            decisions = (("not_paid", "Não pago"), ("paid", "Pago"),
                         ("false_alarm", "Alarme falso"), ("uncertain", "Inconclusivo"))
            if review.get("decision") in {"possible_theft", "confirmed_theft"}:
                decisions += ((review["decision"], decision_labels[review["decision"]]),)
            decision_options = "".join(
                f"<option value='{value}'{' selected' if review.get('decision') == value else ''}>{label}</option>"
                for value, label in decisions
            )
            history = review.get("history") or []
            history_rows = "".join(
                f"<li>{escape(str(item.get('at') or ''))} · "
                f"{escape(decision_labels.get(item.get('decision'), str(item.get('decision') or '')))} · "
                f"{escape('Telegram' if item.get('source') == 'telegram' else 'Painel local')}"
                f"{escape(' · ID ' + str(item['actor_id']) if item.get('actor_id') else '')}</li>"
                for item in history
            )
            history_html = (f"<details><summary>Histórico de revisões ({len(history)})</summary>"
                            f"<ul>{history_rows}</ul></details>") if history else ""
            missing_count = len(case.get("evidence_missing_events") or [])
            shortened_count = sum(bool(window.get("truncated_before") or window.get("truncated_after"))
                                  for window in case.get("evidence_windows", []))
            coverage_notice = (
                f"<p><b>Imagem incompleta:</b> {missing_count} momento(s) omitido(s) e "
                f"{shortened_count} trecho(s) encurtado(s) por falta de gravação.</p>"
                if missing_count or shortened_count else ""
            )
            cards.append(
                f"<article><div class='head'><strong>{case_id}</strong><span>{escape(timestamp)}</span></div>"
                f"<p>Nível automático: <b>{level_label}</b></p>"
                f"{overdue}"
                f"<p>Revisão: <b>{escape(review_label)}</b> · {escape(status_labels.get(case.get('video_status'), 'Sem estado'))}</p>"
                f"{history_html}"
                f"<p>{escape(retention_label)}</p>"
                f"<p>Indícios: {escape(readable_reasons or 'ver metadados')} · {len(case.get('participants', []))} pessoa(s) associada(s)</p>"
                f"<p>Associação entre câmeras: {'incerta' if case.get('identity_uncertain') else 'provisória'}. "
                "A imagem não confirma pagamento nem furto.</p>"
                f"{coverage_notice}"
                f"{video}"
                f"<form method='post' action='/cases/review'><input type='hidden' name='case_id' value='{case_id}'>"
                "<label>Classificação humana <select name='decision' required>"
                "<option value=''>Selecione</option>"
                f"{decision_options}</select></label>"
                "<p class='hint'>Não pago: responsável confirmou ausência de pagamento; Pago: houve pagamento; Alarme falso: não houve retirada; Inconclusivo: vídeo insuficiente. A análise automática não confirma nenhuma dessas decisões.</p>"
                f"<label>Observação <textarea name='note' maxlength='1000' rows='2'>{escape(review.get('note', ''))}</textarea></label>"
                "<button type='submit'>Salvar revisão</button></form>"
                f"<form method='post' action='/cases/preserve'><input type='hidden' name='case_id' value='{case_id}'>"
                f"<input type='hidden' name='preserved' value='{'0' if preserved else '1'}'>"
                f"<button type='submit' class='secondary'>{'Remover preservação' if preserved else 'Preservar caso'}</button></form>"
                f"<form method='post' action='/cases/delete' onsubmit=\"return confirm('Excluir permanentemente a ocorrência {case_id} e seus vídeos locais?')\">"
                f"<input type='hidden' name='case_id' value='{case_id}'><input type='hidden' name='confirm' value='{case_id}'>"
                f"<button type='submit' class='danger' aria-label='Excluir ocorrência {case_id}'>🗑 Excluir ocorrência</button></form></article>"
            )
        content = "".join(cards) or "<p>Nenhuma ocorrência para revisar.</p>"
        page = (
            "<!doctype html><html lang='pt-BR'><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
            "<title>Ocorrências · VIGIL.AI</title><link rel='icon' type='image/svg+xml' href='/favicon.svg'><style>body{font:15px system-ui;margin:0;background:#f3f6fc;color:#101828}"
            "main{max-width:900px;margin:32px auto;padding:28px;background:white;border-radius:16px}"
            "h1{margin:12px 0}a{color:#3154bd}article{border:1px solid #d9e2f1;border-radius:12px;padding:18px;margin:16px 0}"
            ".head{display:flex;justify-content:space-between;gap:16px;flex-wrap:wrap}.download,button{display:inline-block;background:#4169e1;color:white;"
            "border:0;border-radius:8px;padding:10px 14px;text-decoration:none;cursor:pointer;font-weight:600}form{display:grid;gap:12px;margin-top:16px}"
            "label{display:grid;gap:6px}select,textarea{box-sizing:border-box;width:100%;padding:10px;border:1px solid #c9d4e6;border-radius:8px;font:inherit}"
            "button{justify-self:start}button.secondary{background:#e9efff;color:#3154bd}button.danger{background:#b42318}"
            "@media(max-width:650px){main{margin:0;border-radius:0;padding:18px}}</style>"
            "<main><a href='/'>← Configuração</a><h1>Ocorrências para revisão</h1>"
            "<p>As regras geram hipóteses. O clipe mostra o intervalo ao redor da saída e pode ter lacunas. Classifique como inconclusivo se não houver imagem suficiente; o sistema não comprova furto ou pagamento.</p>"
            f"{storage_notice}"
            "<p>Cópias baixadas, mensagens já entregues ao Telegram e gravações do DVR/NVR têm gestão separada.</p>"
            f"{content}</main></html>"
        )
        return self._respond(page)

    def _download_case(self):
        case_id = parse_qs(urlsplit(self.path).query).get("id", [""])[0]
        try:
            directory = case_directory(load_config(), ROOT)
            path = case_path(directory, case_id)
            metadata, _ = read_available_case(directory, case_id)
            if metadata.get("case_id") != case_id or metadata.get("video_status") != "ready":
                raise FileNotFoundError(case_id)
            video = path.with_name("evidencia.mp4")
            size = video.stat().st_size
        except (ValueError, OSError, json.JSONDecodeError):
            return self._respond("Evidência indisponível.", 404, "text/plain; charset=utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Disposition", f'attachment; filename="{case_id}-evidencia.mp4"')
        self.send_header("Content-Length", str(size))
        self.end_headers()
        try:
            with video.open("rb") as stream:
                while block := stream.read(1024 * 1024):
                    self.wfile.write(block)
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
            pass

    def _export_case(self):
        case_id = parse_qs(urlsplit(self.path).query).get("id", [""])[0]
        try:
            with tempfile.TemporaryFile() as archive:
                export_case(case_directory(load_config(), ROOT), case_id, archive)
                size = archive.tell()
                archive.seek(0)
                self.send_response(200)
                self.send_header("Content-Type", "application/zip")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Disposition", f'attachment; filename="{case_id}-completo.zip"')
                self.send_header("Content-Length", str(size))
                self.end_headers()
                try:
                    while block := archive.read(1024 * 1024):
                        self.wfile.write(block)
                except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
                    pass
        except (ValueError, OSError, json.JSONDecodeError) as error:
            LOGGER.warning("Exportação de caso %s indisponível: %s", case_id, error)
            return self._respond("Exportação indisponível.", 404, "text/plain; charset=utf-8")

    def _respond(self, body, status=200, content_type="text/html; charset=utf-8", headers=None):
        data = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
        self.send_header("Pragma", "no-cache")
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
            # O navegador pode cancelar uma prévia ao atualizar a imagem.
            pass

    def _json(self, value, status=200):
        data = json.dumps(value, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_):
        return


if __name__ == "__main__":
    try:
        RTMP_MANAGER.refresh()
    except Exception:
        LOGGER.exception("Falha ao preparar canais RTMP salvos; o supervisor tentará novamente")
    RTMP_MANAGER.start()
    server = ThreadingHTTPServer(("127.0.0.1", 8765), SetupHandler)
    LOGGER.info("Configurador iniciado em http://127.0.0.1:8765")
    print("Painel disponível em http://127.0.0.1:8765")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        RTMP_MANAGER.close()
        LOGGER.info("Configurador finalizado")
