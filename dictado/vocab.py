"""Corrección de vocabulario post-STT: reemplazos literales + fuzzy matching.

Tres pasadas, de la más segura a la más agresiva:
  1. Reemplazos literales de vocabulary.json (case-insensitive, límite de palabra)
     — cubre formas multipalabra conocidas ("mercado pago" → "MercadoPago").
  2. Casing canónico: si un token coincide exacto (ignorando mayúsculas/acentos)
     con un término, se escribe con su forma canónica ("kushki" → "Kushki").
  3. Fuzzy: tokens parecidos a un término (ratio ≥ 0.8 sobre forma normalizada)
     se corrigen ("cuski" → "Kushki"). Solo para términos de ≥4 caracteres con
     alguna mayúscula — corregir palabras comunes en fuzzy causa falsos positivos.
"""

from __future__ import annotations

import json
import re
import unicodedata
from difflib import SequenceMatcher
from pathlib import Path

FUZZY_THRESHOLD = 0.8


def _norm(s: str) -> str:
    """minúsculas sin acentos: 'Kushki' → 'kushki', 'facturación' → 'facturacion'"""
    return "".join(
        c
        for c in unicodedata.normalize("NFD", s.lower())
        if unicodedata.category(c) != "Mn"
    )


_PHONETIC_SUBS = [
    ("gue", "ge"),  # dígrafos primero: 'guetnet' y 'Getnet' pliegan igual
    ("gui", "gi"),
    ("qu", "k"),
    ("ll", "y"),
    ("h", ""),   # muda en español
    ("v", "b"),
    ("z", "s"),
    ("ce", "se"),
    ("ci", "si"),
    ("c", "k"),  # el resto de las c suenan /k/
    ("ge", "je"),
    ("gi", "ji"),
    ("x", "ks"),
]


def _phonetic(s: str) -> str:
    """Clave fonética aproximada para español: 'cuski' y 'kushki' → 'kuski'."""
    s = _norm(s)
    for old, new in _PHONETIC_SUBS:
        s = s.replace(old, new)
    return s


class Vocabulary:
    def __init__(self, replacements: dict[str, str], terms: list[str]):
        # Literales: más largos primero para que "libre dte" gane a "dte".
        self._literal = [
            (re.compile(rf"\b{re.escape(k)}\b", re.IGNORECASE), v)
            for k, v in sorted(replacements.items(), key=lambda kv: -len(kv[0]))
        ]
        self._canonical = {_norm(t): t for t in terms}
        self._fuzzy_terms = [
            (t, _phonetic(t))
            for t in terms
            if len(t) >= 4 and any(c.isupper() for c in t)
        ]

    @classmethod
    def load(cls, path: Path | str) -> "Vocabulary":
        path = Path(path)
        if not path.exists():
            return cls({}, [])
        data = json.loads(path.read_text())
        return cls(data.get("replacements", {}), data.get("terms", []))

    def _fix_token(self, token: str) -> str:
        norm = _norm(token)
        canonical = self._canonical.get(norm)
        if canonical is not None:
            return canonical
        if len(norm) >= 4:
            phon = _phonetic(token)
            best, best_ratio = None, FUZZY_THRESHOLD
            for term, term_phon in self._fuzzy_terms:
                ratio = SequenceMatcher(None, phon, term_phon).ratio()
                if ratio >= best_ratio:
                    best, best_ratio = term, ratio
            if best is not None:
                return best
        return token

    def apply(self, text: str) -> str:
        for pattern, repl in self._literal:
            text = pattern.sub(repl, text)
        # Pasada por tokens preservando espacios y puntuación tal cual.
        parts = re.findall(r"\w+|\W+", text, re.UNICODE)
        return "".join(self._fix_token(p) if p[0].isalnum() else p for p in parts)

    @property
    def boost_terms(self) -> list[str]:
        """Para initial_prompt de whisper."""
        return list(self._canonical.values())
