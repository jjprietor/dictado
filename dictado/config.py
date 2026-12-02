"""Carga y validación de config.yaml con defaults seguros."""

from __future__ import annotations

import dataclasses
from pathlib import Path

import yaml

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config.yaml"
# Ajustes propios de cada máquina (no versionado): se fusiona sobre config.yaml.
LOCAL_CONFIG_PATH = PROJECT_ROOT / "config.local.yaml"
LOG_PATH = Path.home() / "Library" / "Logs" / "Dictado.log"


@dataclasses.dataclass
class HotkeyConfig:
    key: str = "alt_r"
    mode: str = "push_to_talk"  # push_to_talk | toggle


@dataclasses.dataclass
class AudioConfig:
    sample_rate: int = 16000
    channels: int = 1
    device: int | str | None = None
    min_duration_s: float = 0.25
    max_duration_s: float = 120.0
    trim_silence: bool = True
    silence_threshold_db: float = -42.0
    silence_padding_ms: int = 150


@dataclasses.dataclass
class SttConfig:
    # whisper por defecto: parakeet-tdt-v3 traduce el español al inglés en vez
    # de transcribirlo y su API no expone control de idioma (ver stt/whisper_mlx.py).
    engine: str = "whisper"
    language: str = "es"
    models: dict = dataclasses.field(
        default_factory=lambda: {
            "parakeet": "mlx-community/parakeet-tdt-0.6b-v3",
            "whisper": "mlx-community/whisper-large-v3-turbo",
            "qwen_asr": None,
        }
    )


@dataclasses.dataclass
class CleanupConfig:
    enabled: bool = True
    ollama_url: str = "http://localhost:11434"
    model: str = "qwen3.6:latest"
    timeout_s: float = 3.0
    mode: str = "clean"  # clean | translate_es | translate_en
    prompts: dict = dataclasses.field(default_factory=dict)

    @property
    def prompt(self) -> str:
        return self.prompts.get(self.mode) or self.prompts.get("clean", "")


@dataclasses.dataclass
class VocabularyConfig:
    path: str = "vocabulary.json"

    def resolved_path(self) -> Path:
        """Tu vocabulario si existe; si no, el de ejemplo que trae el repo."""
        p = PROJECT_ROOT / self.path
        return p if p.exists() else PROJECT_ROOT / "vocabulary.example.json"


@dataclasses.dataclass
class InjectConfig:
    restore_clipboard: bool = True
    restore_delay_s: float = 0.6


@dataclasses.dataclass
class MeetingConfig:
    dir: str = "meetings"
    chunk_max_s: float = 45.0
    chunk_silence_s: float = 0.7
    chunk_min_voiced_s: float = 0.3  # voz mínima acumulada para transcribir un segmento
    silence_threshold_db: float = -45.0  # solo fallback si Silero no está
    vad_threshold: float = 0.5       # probabilidad de Silero para contar como voz
    dedup_crosstalk: bool = True     # descartar el eco de parlantes en el mic
    merge_turns: bool = True         # unir intervenciones seguidas del mismo canal
    merge_gap_s: float = 1.5         # pausa máxima que sigue siendo el mismo turno
    diarize: bool = True
    compress_audio: bool = True      # tras el acta, WAV → FLAC (lossless, ~50%)
    acta_num_ctx: int = 40960
    acta_timeout_s: float = 300.0
    acta_prompt: str = ""
    # Por encima de estos caracteres el acta se genera en dos pasos (resumen
    # por tramos y luego síntesis). Una reunión de 90 min no cabe con holgura
    # en una sola ventana y el modelo empieza a olvidar el principio.
    acta_chunk_chars: int = 24000
    acta_map_prompt: str = ""


@dataclasses.dataclass
class Config:
    hotkey: HotkeyConfig = dataclasses.field(default_factory=HotkeyConfig)
    audio: AudioConfig = dataclasses.field(default_factory=AudioConfig)
    stt: SttConfig = dataclasses.field(default_factory=SttConfig)
    cleanup: CleanupConfig = dataclasses.field(default_factory=CleanupConfig)
    vocabulary: VocabularyConfig = dataclasses.field(default_factory=VocabularyConfig)
    inject: InjectConfig = dataclasses.field(default_factory=InjectConfig)
    meeting: MeetingConfig = dataclasses.field(default_factory=MeetingConfig)


def _build_section(cls, data: dict | None):
    """Construye una sección ignorando claves desconocidas (config vieja no rompe)."""
    data = data or {}
    fields = {f.name for f in dataclasses.fields(cls)}
    return cls(**{k: v for k, v in data.items() if k in fields})


STATE_PATH = PROJECT_ROOT / "state.yaml"


def save_state(**overrides) -> None:
    """Persiste los toggles del menú sin tocar config.yaml (y sus comentarios)."""
    state = {}
    if STATE_PATH.exists():
        state = yaml.safe_load(STATE_PATH.read_text()) or {}
    state.update(overrides)
    STATE_PATH.write_text(yaml.safe_dump(state))


def _apply_state(cfg: "Config") -> None:
    if not STATE_PATH.exists():
        return
    state = yaml.safe_load(STATE_PATH.read_text()) or {}
    if "cleanup_enabled" in state:
        cfg.cleanup.enabled = bool(state["cleanup_enabled"])
    if "cleanup_mode" in state:
        cfg.cleanup.mode = state["cleanup_mode"]
    if "stt_engine" in state:
        cfg.stt.engine = state["stt_engine"]
    if "stt_language" in state:
        cfg.stt.language = state["stt_language"]
    if "hotkey_mode" in state:
        cfg.hotkey.mode = state["hotkey_mode"]
    if state.get("cleanup_model"):
        cfg.cleanup.model = state["cleanup_model"]


def _merge(base: dict, over: dict) -> dict:
    """Fusión profunda: las secciones de config.local.yaml pisan clave a clave."""
    out = dict(base)
    for k, v in over.items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def load_config(path: Path | str | None = None) -> Config:
    path = Path(path) if path else DEFAULT_CONFIG_PATH
    raw: dict = {}
    if path.exists():
        raw = yaml.safe_load(path.read_text()) or {}
    if LOCAL_CONFIG_PATH.exists():
        raw = _merge(raw, yaml.safe_load(LOCAL_CONFIG_PATH.read_text()) or {})

    cfg = Config(
        hotkey=_build_section(HotkeyConfig, raw.get("hotkey")),
        audio=_build_section(AudioConfig, raw.get("audio")),
        stt=_build_section(SttConfig, raw.get("stt")),
        cleanup=_build_section(CleanupConfig, raw.get("cleanup")),
        vocabulary=_build_section(VocabularyConfig, raw.get("vocabulary")),
        inject=_build_section(InjectConfig, raw.get("inject")),
        meeting=_build_section(MeetingConfig, raw.get("meeting")),
    )

    _apply_state(cfg)
    if cfg.hotkey.mode not in ("push_to_talk", "toggle"):
        raise ValueError(f"hotkey.mode inválido: {cfg.hotkey.mode!r}")
    if cfg.stt.engine not in ("parakeet", "whisper", "qwen_asr"):
        raise ValueError(f"stt.engine inválido: {cfg.stt.engine!r}")
    if cfg.cleanup.mode not in ("clean", "translate_es", "translate_en"):
        raise ValueError(f"cleanup.mode inválido: {cfg.cleanup.mode!r}")
    return cfg
