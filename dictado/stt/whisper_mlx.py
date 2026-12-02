"""Whisper large-v3-turbo vía mlx-whisper — motor por defecto.

Reemplazó a Parakeet como default por una razón medida: parakeet-tdt-0.6b-v3
no transcribe el español, lo TRADUCE. Verificado re-transcribiendo grabaciones
reales de reuniones — "entonces tú llegas a una mesa con un NFC o un QR" salía
como "And then you go to a mess basically with a NFC or a QR", filtrando
palabras a medio traducir ("ingreas one", "suelen serve", "pasarella").
Afectaba al 8-31% de los segmentos según la reunión. La API de parakeet-mlx no
expone control de idioma: no hay parámetro que lo arregle.

Whisper sí lo tiene, y son DOS candados independientes:
  - `language="es"` fija el idioma de salida.
  - `task="transcribe"` (nunca "translate") apaga la traducción por diseño.

Costo medido en M5 Pro: ~240 ms por dictado corto (vs ~70 ms de Parakeet) y
RTF 0.02 en audio largo — 45 s de reunión en 1.1 s.

CRÍTICO: Whisper alucina sobre silencio y sus filtros internos no lo detectan
(`no_speech_prob` = 0.000 sobre ceros exactos). El filtro real es el VAD de
`dictado.vad`, que corre ANTES de llamar aquí. No quitar esa guarda.
"""

from __future__ import annotations

import re
from collections import Counter

import numpy as np

_WORDS = re.compile(r"\w+", re.UNICODE)

# Muletillas que Whisper escupe sobre ruido: cierres de vídeo y créditos de
# subtítulos, que abundan en su corpus de entrenamiento.
#
# La lista es corta a propósito. Empezó incluyendo "gracias" y "música" sueltas
# —las alucinaciones más frecuentes— hasta caer en la cuenta de que son cosas
# que alguien dicta de verdad, y borrarle al usuario lo que dijo es peor que
# dejar pasar una alucinación ocasional. El VAD ya corta el silencio, que es de
# donde salen; aquí solo quedan frases que nadie dicta nunca.
_HALLUCINATIONS = frozenset(
    s.lower()
    for s in [
        "gracias por ver el video.", "gracias por ver el vídeo.",
        "subtítulos realizados por la comunidad de amara.org",
        "subtítulos por la comunidad de amara.org",
        "subtitulado por la comunidad de amara.org",
        "más información en www.alimmenta.com",
        "thanks for watching!", "amara.org", "subscribe",
        "you", ".", "...", "¡", "¿",
    ]
)


def looks_hallucinated(text: str) -> bool:
    """True si el texto es una de las muletillas típicas de Whisper sobre ruido."""
    return text.strip().lower().rstrip(" .!¡") in {
        h.rstrip(" .!¡") for h in _HALLUCINATIONS
    }


def is_degenerate(text: str) -> bool:
    """True si el decoder entró en bucle de repetición.

    El fallo clásico de Whisper: sobre un fragmento difícil se engancha y
    emite la misma palabra cientos de veces. Medido al reprocesar una reunión
    real: 9 segmentos con "están" repetido 223 veces — 2.007 palabras
    inventadas que el acta se tragaba como contenido.

    `compression_ratio_threshold` debería atraparlo, pero solo reintenta con
    otra temperatura y, si todas fallan, acepta igual el resultado. Esta es la
    guarda determinista que sí lo corta.
    """
    words = [w.lower() for w in _WORDS.findall(text)]
    n = len(words)
    # Umbrales deliberadamente altos: el caso real era 223 repeticiones al
    # 100%, así que hay muchísimo margen antes de rozar el habla natural.
    # Con el listón bajo (6 palabras, 50%) se descartaba "no no no no no no",
    # que alguien puede decir de verdad.
    if n < 10:
        return False
    # Una sola palabra domina el segmento.
    if Counter(words).most_common(1)[0][1] / n > 0.6:
        return True
    # Diversidad léxica mínima: cubre los bucles de n-gramas ("de la de la…"),
    # donde ninguna palabra sola domina pero el vocabulario es minúsculo.
    return n >= 12 and len(set(words)) / n < 0.25


def collapse_repeats(text: str, max_run: int = 4) -> str:
    """Recorta una palabra repetida más de `max_run` veces seguidas.

    Cuatro y no tres: "hola hola hola hola" es algo que la gente dice, y
    borrarle una palabra al dictado es peor que dejar la repetición (la
    limpieza con LLM ya quita los falsos inicios). A partir de cinco seguidas
    ya no es habla, es el decoder enganchándose.
    """
    out: list[str] = []
    run = 0
    prev = None
    for tok in text.split():
        key = tok.lower().strip(".,;:!?¿¡")
        run = run + 1 if key and key == prev else 1
        prev = key
        if run <= max_run:
            out.append(tok)
    return " ".join(out)


class WhisperEngine:
    name = "whisper"

    def __init__(
        self,
        model_id: str,
        language: str | None = "es",
        boost_terms: list[str] | None = None,
    ):
        self.model_id = model_id
        # None = detección automática. Cualquier otro valor fija el idioma.
        self.language = None if language in (None, "auto") else language
        self.boost_terms = boost_terms or []
        self._transcribe = None

    def load(self) -> None:
        import mlx_whisper

        self._transcribe = mlx_whisper.transcribe
        # Warmup: carga el modelo en el ModelHolder y compila los kernels Metal.
        self._run(np.zeros(16000, dtype=np.float32))

    def _initial_prompt(self) -> str | None:
        """Sesga la primera ventana hacia el vocabulario propio.

        Se mantiene corto: un prompt largo desplaza contexto útil y, con
        `condition_on_previous_text=False`, es lo único que ve el decoder.
        """
        if not self.boost_terms:
            return None
        return ", ".join(self.boost_terms[:40])

    def _run(self, audio: np.ndarray) -> dict:
        kwargs: dict = {
            "path_or_hf_repo": self.model_id,
            # Los dos candados contra la traducción espuria:
            "language": self.language,
            "task": "transcribe",
            # Sin acarreo de contexto entre ventanas: es el mecanismo por el
            # que Whisper entra en bucles de repetición y arrastra una
            # alucinación de una ventana a las siguientes.
            "condition_on_previous_text": False,
            "verbose": None,
        }
        prompt = self._initial_prompt()
        if prompt:
            kwargs["initial_prompt"] = prompt
        return self._transcribe(audio, **kwargs)

    def transcribe(self, audio: np.ndarray, sample_rate: int) -> str:
        if self._transcribe is None:
            raise RuntimeError("Llama a load() primero")
        if sample_rate != 16000:
            raise ValueError(f"Se esperaba 16 kHz, llegó {sample_rate}")
        if len(audio) == 0:
            return ""
        text = self._run(audio).get("text", "").strip()
        if looks_hallucinated(text) or is_degenerate(text):
            return ""
        return collapse_repeats(text)
