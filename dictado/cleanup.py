"""Limpieza opcional con Ollama local. FAIL-OPEN: cualquier error → texto crudo.

Verificado empíricamente en este equipo (Ollama 0.30.10 + qwen3.6:latest):
- think:false funciona (sin tokens de razonamiento)
- limpieza warm de 1-3 frases: ~1.3 s
Solo stdlib (urllib): sin dependencias para hablar con localhost.
"""

from __future__ import annotations

import json
import re
import threading
import urllib.error
import urllib.request

from .config import CleanupConfig

_THINK_BLOCK = re.compile(r"<think>.*?</think>\s*", re.DOTALL)

# Palabras-función exclusivas de cada idioma: señal barata (sin dependencias)
# para distinguir "esto es español" de "esto es inglés". No es un detector de
# idioma general; solo sirve para pillar cuando qwen traduce pese al modo clean.
_ES_WORDS = frozenset(
    "el la los las un una unos unas que de del y o pero como para por con sin "
    "sobre entre es son está están fue eran ser estar haber muy más esto esta "
    "este esa ese eso aquí allí sí no se su sus lo le les nos me te cuando "
    "donde porque también nuestro nuestra hay hacer tiene tienen uno".split()
)
_EN_WORDS = frozenset(
    "the a an and or but of to in on at for with without we you they it he she "
    "is are was were be been being this that these those here there yes no his "
    "her its our their have has had do does did going will would when where "
    "because also make makes number photos load load".split()
)
_WORD_RE = re.compile(r"[a-záéíóúñü]+")


def _lang_counts(text: str) -> tuple[int, int]:
    low = text.lower()
    words = _WORD_RE.findall(low)
    es = sum(w in _ES_WORDS for w in words)
    en = sum(w in _EN_WORDS for w in words)
    es += sum(ch in "áéíóúñ¿¡" for ch in low)  # tildes/ñ: señal fuerte de español
    return es, en


def _flipped_language(src: str, out: str) -> bool:
    """True si la entrada está claramente en un idioma y la salida se pasó al
    otro. Conservador a propósito: exige dominancia 2:1 en la entrada, así que
    no se dispara con code-switching genuino (donde no hay idioma 'correcto')."""
    se, sn = _lang_counts(src)
    oe, on = _lang_counts(out)
    if se + sn < 3 or oe + on < 3:
        return False  # demasiado corto para decidir con confianza
    src_es = se >= 2 * max(sn, 1)
    src_en = sn >= 2 * max(se, 1)
    return (src_es and on > oe) or (src_en and oe > on)


def _post(url: str, payload: dict, timeout: float) -> dict:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read())


def warmup(cfg: CleanupConfig) -> None:
    """Carga el modelo en Ollama y lo deja residente. No bloquea: hilo aparte.

    keep_alive:-1 debe ir en TODAS las llamadas o el timer se resetea al default.
    """
    if not cfg.enabled:
        return

    def _warm():
        try:
            _post(
                f"{cfg.ollama_url}/api/generate",
                {"model": cfg.model, "keep_alive": -1},
                timeout=120,  # la carga inicial del modelo puede tardar
            )
            # Generación mínima: fuerza el page-in de los pesos. Sin esto, la
            # primera limpieza real tras un arranque frío puede exceder el
            # timeout de 3 s (se midió una cascada así en desarrollo).
            _post(
                f"{cfg.ollama_url}/api/generate",
                {
                    "model": cfg.model,
                    "prompt": "hola",
                    "think": False,
                    "stream": False,
                    "keep_alive": -1,
                    "options": {"num_predict": 4},
                },
                timeout=60,
            )
        except Exception:
            pass  # Ollama caído: clean() hará fail-open igual

    threading.Thread(target=_warm, daemon=True).start()


def list_models(cfg: CleanupConfig, timeout: float = 1.5) -> list[str] | None:
    """Modelos instalados en Ollama, o None si Ollama no responde."""
    try:
        req = urllib.request.Request(f"{cfg.ollama_url}/api/tags")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read())
        return sorted(m["name"] for m in data.get("models", []))
    except Exception:
        return None


def unload(cfg: CleanupConfig, model: str) -> None:
    """Libera de la RAM un modelo que dejamos residente con keep_alive:-1.
    Sin esto, cambiar de modelo desde el menú dejaba los dos cargados."""

    def _go():
        try:
            _post(f"{cfg.ollama_url}/api/generate", {"model": model, "keep_alive": 0}, timeout=10)
        except Exception:
            pass

    threading.Thread(target=_go, daemon=True).start()


def clean(text: str, cfg: CleanupConfig) -> str:
    """Devuelve el texto limpio, o el crudo si algo falla o tarda demasiado."""
    if not cfg.enabled or not text.strip():
        return text
    try:
        result = _post(
            f"{cfg.ollama_url}/api/generate",
            {
                "model": cfg.model,
                "system": cfg.prompt,
                "prompt": text,
                "think": False,
                "stream": False,
                "keep_alive": -1,
                "options": {
                    "temperature": 0,
                    # tope proporcional al input: corta una alucinación runaway
                    # sin truncar dictados largos (~1 token ≈ 3 chars)
                    "num_predict": max(96, int(len(text) / 2)),
                },
            },
            timeout=cfg.timeout_s,
        )
        out = _THINK_BLOCK.sub("", result.get("response", "")).strip()
        if not out:
            return text
        # Guardas anti-alucinación: si el LLM acorta o infla demasiado,
        # mejor el texto crudo que uno inventado.
        ratio = len(out) / len(text)
        if not (0.3 <= ratio <= 2.5):
            return text
        # En modo clean qwen a veces traduce igual (visto en producción con
        # dictados muy code-switched): si cambió el idioma, devuelve el crudo.
        if cfg.mode == "clean" and _flipped_language(text, out):
            return text
        return out
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return text
