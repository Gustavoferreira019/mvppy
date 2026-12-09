"""Generate the VIGIL.AI Windows installer.

Runs the same way on a developer machine and on a GitHub Actions Windows
runner: ``python scripts/build_release.py --name alpha-0.4.0``. Progress is
shown while it runs and the complete output of every tool is kept in
``dist/VigilAI-<name>-build.log``.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import time
import traceback
import urllib.request
from collections import deque
from datetime import datetime
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from integrations.mediamtx_distribution import ensure_mediamtx  # noqa: E402
CUSTOMER_DOCS = ROOT / "docs" / "cliente"
DIST = ROOT / "dist"
WORK = ROOT / ".release-work"
INSTALLER_SCRIPT = ROOT / "installer" / "vigilai.iss"
NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")

# Service wrapper for the installed package (MIT). Pinned like MediaMTX: the
# build refuses a download whose SHA256 differs from the reviewed release.
WINSW_VERSION = "2.12.0"
WINSW_URL = f"https://github.com/winsw/winsw/releases/download/v{WINSW_VERSION}/WinSW-x64.exe"
WINSW_SHA256 = "05b82d46ad331cc16bdc00de5c6332c1ef818df8ceefcd49c726553209b3a0da"
WINSW_LICENSE_URL = f"https://raw.githubusercontent.com/winsw/winsw/v{WINSW_VERSION}/LICENSE.txt"
SERVICES = ("VigilAICore", "VigilAIConfig")

PYINSTALLER_MARKERS = {
    "Analyzing": 0.20,
    "Building PYZ": 0.50,
    "Building PKG": 0.70,
    "Building EXE": 0.85,
    "Building COLLECT": 0.92,
    "Build complete": 1.00,
}


class BuildError(Exception):
    """A build failure with the last lines of the tool that failed."""

    def __init__(self, message: str, details: list[str] | None = None):
        super().__init__(message)
        self.details = details or []


def format_duration(seconds: float) -> str:
    minutes, seconds = divmod(int(round(seconds)), 60)
    return f"{minutes} min {seconds:02d} s" if minutes else f"{seconds} s"


def annotation(text: str) -> str:
    """Escape a message for a GitHub Actions workflow command."""
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


class BuildLog:
    """Show the build while it runs and keep the complete output in a file.

    In a terminal: one line per step, a progress bar and the time of each step;
    ``--verbose`` also streams the output of every tool. In GitHub Actions the
    output is always streamed, folded in one collapsible group per step, errors
    become annotations and the result goes to the job summary and outputs.
    """

    def __init__(self, path: Path, *, verbose: bool):
        self.ci = os.environ.get("GITHUB_ACTIONS") == "true"
        self.interactive = sys.stdout.isatty() and not self.ci
        self.verbose = verbose or self.ci
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self.file = path.open("w", encoding="utf-8")
        self.started = time.monotonic()
        self.step_started: float | None = None
        self.bar_open = False
        self.last_label = ""

    def _record(self, text: str) -> None:
        self.file.write(text + "\n")
        self.file.flush()

    def _close_bar(self) -> None:
        if self.bar_open:
            print(flush=True)
            self.bar_open = False

    def info(self, message: str) -> None:
        self._close_bar()
        print(message, flush=True)
        self._record(message)

    def step(self, number: int, total: int, title: str) -> None:
        self.end_step()
        header = f"[{number}/{total}] {title}"
        self._record(f"\n==> {header}")
        self._close_bar()
        print(f"::group::{header}" if self.ci else f"==> {header}", flush=True)
        self.step_started = time.monotonic()
        self.last_label = ""

    def end_step(self) -> None:
        if self.step_started is None:
            return
        elapsed = format_duration(time.monotonic() - self.step_started)
        self.step_started = None
        self._close_bar()
        if self.ci:
            print("::endgroup::", flush=True)
        self.info(f"    concluído em {elapsed}")

    def progress(self, fraction: float, label: str) -> None:
        if self.verbose:
            return
        if not self.interactive:
            # Redirected output: one line per phase, not one per tool message.
            if label != self.last_label:
                print(f"    {label}", flush=True)
                self.last_label = label
            return
        width = 30
        filled = round(width * max(0.0, min(1.0, fraction)))
        print(f"\r    [{'#' * filled}{'.' * (width - filled)}] {label:<40}", end="", flush=True)
        self.bar_open = True

    def run(self, command: list[str], *, failure: str, markers: dict[str, float] | None = None) -> None:
        """Run a tool, keeping all of its output; raise BuildError on failure."""
        self._record("$ " + subprocess.list2cmdline(command))
        environment = {**os.environ, "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8"}
        tail: deque[str] = deque(maxlen=25)
        process = subprocess.Popen(command, cwd=ROOT, env=environment, stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                                   errors="replace", bufsize=1)
        assert process.stdout is not None
        with process.stdout:
            for raw in process.stdout:
                line = raw.rstrip()
                self._record(line)
                if line:
                    tail.append(line)
                if self.verbose:
                    print(line, flush=True)
                elif markers:
                    for marker, fraction in markers.items():
                        if marker in line:
                            self.progress(fraction, marker)
                            break
        code = process.wait()
        if code != 0:
            raise BuildError(f"{failure} (código {code}).", list(tail))

    def error(self, message: str, details: list[str]) -> None:
        self._close_bar()
        if self.ci and self.step_started is not None:
            print("::endgroup::", flush=True)
        self.step_started = None
        if details and not self.verbose:
            print("\n".join(f"    {line}" for line in details), flush=True)
        self._record(f"ERRO: {message}")
        if self.ci:
            print(f"::error::{annotation(message)}", flush=True)
        else:
            print(f"ERRO: {message}", file=sys.stderr, flush=True)
        print(f"Log completo: {self.path}", flush=True)

    def finish(self, installer: Path, digest: str, metadata: dict) -> None:
        self.end_step()
        total = format_duration(time.monotonic() - self.started)
        self.info(f"Build concluída em {total}.")
        self.info(f"Instalador: {installer}")
        self.info(f"SHA256: {digest}")
        self.info(f"Log completo: {self.path}")
        if metadata["local_changes"]:
            self.info("Atenção: a build inclui alterações locais sem commit (registrado em VERSION.json).")
        if not self.ci:
            return
        if os.environ.get("GITHUB_OUTPUT"):
            with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
                output.write(f"installer={installer}\nsha256={digest}\nlog={self.path}\n")
        if os.environ.get("GITHUB_STEP_SUMMARY"):
            with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
                summary.write(
                    f"### VIGIL.AI {metadata['version']}\n\n"
                    f"| Item | Valor |\n|---|---|\n"
                    f"| Instalador | `{installer.name}` |\n"
                    f"| SHA256 | `{digest}` |\n"
                    f"| Commit | `{metadata['commit']}` |\n"
                    f"| Duração | {total} |\n"
                )

    def close(self) -> None:
        self._close_bar()
        self.file.close()


def clean_work_directory() -> None:
    """Remove only the temporary build directory owned by this repository."""
    root = ROOT.resolve()
    target = WORK.resolve()
    if target.parent != root or target.name != ".release-work":
        raise RuntimeError(f"Diretório temporário de build inválido: {target}")
    if target.exists():
        shutil.rmtree(target)


def validate_name(value: str) -> str:
    value = value.strip()
    if not value or not NAME_PATTERN.fullmatch(value):
        raise argparse.ArgumentTypeError(
            "use somente letras, números, ponto, hífen ou sublinhado no nome da build"
        )
    return value


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(
        description="Gera o instalador do VIGIL.AI para Windows."
    )
    result.add_argument(
        "--name",
        type=validate_name,
        required=True,
        help="identificador obrigatório da versão",
    )
    result.add_argument("--cameras", type=camera_count, default=4,
                        help="câmeras ativas permitidas pelo plano (padrão: 4)")
    result.add_argument("--skip-tests", action="store_true",
                        help="não executa os testes automatizados antes da build")
    result.add_argument("--verbose", action="store_true",
                        help="mostra a saída completa das ferramentas (sempre ativo no GitHub Actions)")
    return result


def camera_count(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        value = 0
    if not 1 <= value <= 64:
        raise argparse.ArgumentTypeError("informe de 1 a 64 câmeras")
    return value


def numeric_version(name: str) -> str:
    """Windows file versions need four numbers; take them from the build name."""
    match = re.search(r"(\d+)\.(\d+)\.(\d+)", name)
    return ".".join(match.groups() + ("0",)) if match else "0.0.0.0"


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def git_output(*args: str) -> str:
    try:
        return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True,
                              check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return ""


def build_metadata(name: str, cameras: int = 4) -> dict:
    """Record which code produced the package, including uncommitted work.

    ``camera_limit`` is the plan read by licensing.py in the installed program.
    """
    return {
        "version": name,
        "camera_limit": cameras,
        "commit": git_output("rev-parse", "HEAD") or None,
        "local_changes": bool(git_output("status", "--porcelain")),
        "built_at": datetime.now().astimezone().isoformat(timespec="seconds"),
    }


def ensure_winsw(cache_dir: Path) -> tuple[Path, Path]:
    cache_dir.mkdir(parents=True, exist_ok=True)
    binary = cache_dir / f"WinSW-x64-{WINSW_VERSION}.exe"
    license_file = cache_dir / f"LICENSE-WinSW-{WINSW_VERSION}.txt"
    if not binary.is_file() or sha256(binary) != WINSW_SHA256:
        temporary = binary.with_suffix(".download")
        with urllib.request.urlopen(WINSW_URL, timeout=60) as source, temporary.open("wb") as output:
            shutil.copyfileobj(source, output)
        if sha256(temporary) != WINSW_SHA256:
            temporary.unlink(missing_ok=True)
            raise ValueError("O WinSW baixado não corresponde ao checksum SHA256 revisado.")
        temporary.replace(binary)
    if not license_file.is_file():
        with urllib.request.urlopen(WINSW_LICENSE_URL, timeout=60) as source:
            license_file.write_bytes(source.read())
    return binary, license_file


def find_iscc() -> Path | None:
    candidates = [os.environ.get("VIGILAI_ISCC", "")]
    for base in (os.environ.get("ProgramFiles(x86)", ""), os.environ.get("ProgramFiles", ""),
                 str(Path(os.environ.get("LOCALAPPDATA", "")) / "Programs")):
        if base:
            candidates.append(str(Path(base) / "Inno Setup 6" / "ISCC.exe"))
    candidates.append(shutil.which("ISCC.exe") or "")
    return next((Path(item) for item in candidates if item and Path(item).is_file()), None)


def pyinstaller(log: BuildLog, name: str, entrypoint: str, *extra: str) -> Path:
    """Run PyInstaller in folder mode and return that folder."""
    output = WORK / "pyinstaller-dist"
    log.run([
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--clean", "--onedir", "--noconsole",
        "--name", name,
        "--distpath", str(output),
        "--workpath", str(WORK / f"pyinstaller-build-{name}"),
        "--specpath", str(WORK),
        *extra,
        entrypoint,
    ], failure=f"PyInstaller falhou para {name}", markers=PYINSTALLER_MARKERS)
    result = output / name
    if not (result / f"{name}.exe").exists():
        raise BuildError(f"PyInstaller não gerou {result / (name + '.exe')}.")
    return result


def versioned_document(source: Path, build_name: str) -> str:
    """Customer document with the version line matching the build name."""
    text = source.read_text(encoding="utf-8")
    version = re.search(r"alpha-\d+\.\d+\.\d+", build_name, re.IGNORECASE)
    if version:
        text = re.sub(
            r"Versão Alpha \d+\.\d+\.\d+",
            f"Versão {version.group(0).replace('-', ' ').title()}",
            text,
            count=1,
        )
    return text


def stage_program(target: Path, configurator: Path, core: Path, receiver_binary: Path,
                  winsw: tuple[Path, Path], metadata: dict, int8_models: tuple[Path, ...] = ()) -> None:
    """Lay out what the installer copies to Program Files."""
    shutil.copytree(configurator, target / "configurator")
    shutil.copytree(core, target / "core")
    shutil.copy2(receiver_binary, target / "configurator" / "mediamtx.exe")
    shutil.copy2(ROOT / "state" / "mediamtx" / "LICENSE-MediaMTX.txt",
                 target / "configurator" / "LICENSE-MediaMTX.txt")
    models = target / "core" / "models"
    models.mkdir()
    for model in ("yolov8n.pt", "yolov8n-pose.pt", "person-reidentification-retail-0287.xml",
                  "person-reidentification-retail-0287.bin", "LICENSE-open-model-zoo.txt", "README.md"):
        shutil.copy2(ROOT / "models" / model, models / model)
    for int8_model in int8_models:
        # Quantized models for the default engine (OpenVINO INT8 on the CPU);
        # without them the core falls back to PyTorch, about twice as slow.
        shutil.copytree(int8_model, models / int8_model.name)
    # A build must always start clean. The developer's runtime
    # config/config.yaml can contain real cameras and credentials, so only the
    # empty template ships; the installer copies it to the data folder and the
    # first process to start creates config.yaml from it.
    (target / "templates").mkdir()
    shutil.copy2(ROOT / "config" / "config.template.yaml", target / "templates" / "config.template.yaml")
    services = target / "services"
    services.mkdir()
    binary, license_file = winsw
    for service in SERVICES:
        shutil.copy2(binary, services / f"{service}.exe")
    shutil.copy2(license_file, services / "LICENSE-WinSW.txt")
    for document in ("LEIA-ME.txt", "NOTAS-DA-VERSAO.txt"):
        (target / document).write_text(versioned_document(CUSTOMER_DOCS / document, metadata["version"]),
                                       encoding="utf-8")
    (target / "VERSION.json").write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n",
                                         encoding="utf-8")


def check_prerequisites() -> Path:
    if importlib.util.find_spec("PyInstaller") is None:
        raise BuildError("PyInstaller não está instalado neste Python. Instale o requirements.txt "
                         "ou use venv\\Scripts\\python.exe.")
    for required in (
        ROOT / "models" / "yolov8n.pt",
        ROOT / "models" / "yolov8n-pose.pt",
        ROOT / "models" / "person-reidentification-retail-0287.xml",
        ROOT / "models" / "person-reidentification-retail-0287.bin",
        ROOT / "models" / "LICENSE-open-model-zoo.txt",
        ROOT / "models" / "README.md",
        ROOT / "config" / "config.template.yaml",
        CUSTOMER_DOCS / "LEIA-ME.txt",
        CUSTOMER_DOCS / "NOTAS-DA-VERSAO.txt",
        INSTALLER_SCRIPT,
    ):
        if not required.exists():
            raise BuildError(f"Arquivo obrigatório ausente: {required.relative_to(ROOT)}")
    iscc = find_iscc()
    if iscc is None:
        raise BuildError("Inno Setup 6 não encontrado. Instale com: winget install JRSoftware.InnoSetup "
                         "(ou indique o ISCC.exe em VIGILAI_ISCC).")
    return iscc


def run_build(args: argparse.Namespace, log: BuildLog) -> None:
    package_stem = f"VigilAI-{args.name}"
    metadata = build_metadata(args.name, args.cameras)
    total = 6 if args.skip_tests else 7
    step = 0

    def next_step(title: str) -> None:
        nonlocal step
        step += 1
        log.step(step, total, title)

    log.info(f"VIGIL.AI {args.name} · até {args.cameras} câmeras · commit {metadata['commit'] or 'desconhecido'}"
             + (" · com alterações locais" if metadata["local_changes"] else ""))
    iscc = check_prerequisites()

    if not args.skip_tests:
        next_step("Testes automatizados")
        log.run([sys.executable, "-m", "unittest", "discover", "-s", "tests", "-v"],
                failure="Os testes falharam; a build foi interrompida")

    next_step("Componentes externos verificados por SHA256 (MediaMTX e WinSW)")
    receiver_binary = ensure_mediamtx(ROOT / "state" / "mediamtx", ROOT / "state")
    winsw = ensure_winsw(ROOT / "state" / "winsw")
    log.info(f"    MediaMTX: {receiver_binary.relative_to(ROOT)}")
    log.info(f"    WinSW {WINSW_VERSION}: {winsw[0].relative_to(ROOT)}")

    clean_work_directory()
    WORK.mkdir()
    next_step("Modelos de detecção e de pose quantizados (OpenVINO INT8)")
    int8_models = []
    for model in ("yolov8n", "yolov8n-pose"):
        log.run([sys.executable, str(ROOT / "scripts" / "exportar_openvino.py"),
                 "--modelo", str(ROOT / "models" / f"{model}.pt"), "--destino", str(WORK / "openvino")],
                failure=f"A geração do modelo INT8 de {model} falhou")
        int8_models.append(WORK / "openvino" / f"{model}_int8_openvino_model")

    next_step("Painel (VigilAI-Config) com PyInstaller")
    configurator = pyinstaller(log, "VigilAI-Config", "setup_server.py",
                               "--add-data", f"{ROOT / 'ui' / 'rtmp_setup.js'};ui",
                               "--add-data", f"{ROOT / 'ui' / 'telegram_setup.js'};ui",
                               "--add-data", f"{ROOT / 'ui' / 'favicon.svg'};ui",
                               "--add-data", f"{ROOT / 'ui' / 'configurator_ui.css'};ui",
                               "--add-data", f"{ROOT / 'ui' / 'configurator_ui.js'};ui")

    next_step("Núcleo (VigilAI-Core) com PyInstaller")
    core = pyinstaller(log, "VigilAI-Core", "app.py", "--collect-all", "torchvision",
                       "--collect-all", "openvino", "--collect-binaries", "imageio_ffmpeg")

    next_step("Instalador com o Inno Setup")
    staged = WORK / package_stem
    stage_program(staged, configurator, core, receiver_binary, winsw, metadata, tuple(int8_models))
    installer_name = f"{package_stem}-Setup"
    log.run([str(iscc),
             f"/DAppVersion={args.name}", f"/DNumericVersion={numeric_version(args.name)}",
             f"/DSourceDir={staged}", f"/DOutputDir={DIST}", f"/DOutputName={installer_name}",
             str(INSTALLER_SCRIPT)],
            failure="O Inno Setup falhou")
    installer = DIST / f"{installer_name}.exe"
    if not installer.exists():
        raise BuildError(f"O Inno Setup não gerou {installer}.")

    next_step("Hash SHA256 do instalador")
    digest = sha256(installer)
    (DIST / f"{package_stem}-SHA256SUMS.txt").write_text(f"{digest}  {installer.name}\n", encoding="utf-8")
    log.finish(installer, digest, metadata)


def main() -> int:
    args = parser().parse_args()
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(errors="replace")
    DIST.mkdir(exist_ok=True)
    log = BuildLog(DIST / f"VigilAI-{args.name}-build.log", verbose=args.verbose)
    try:
        run_build(args, log)
        return 0
    except BuildError as error:
        log.error(str(error), error.details)
    except KeyboardInterrupt:
        log.error("Build interrompida pelo usuário.", [])
    except Exception as error:
        log._record(traceback.format_exc())
        log.error(f"{type(error).__name__}: {error}", [])
    finally:
        try:
            clean_work_directory()
        finally:
            log.close()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
