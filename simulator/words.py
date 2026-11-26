"""Word forms the way Direct matches them: by lemma, stop words ignored, «!» fixes the form, quotes fix the count."""

import re
from functools import lru_cache

try:  # the same morphology the service uses; a crude prefix when it is not installed
    import pymorphy3

    _MORPH = pymorphy3.MorphAnalyzer()
except Exception:  # noqa: BLE001
    _MORPH = None

STOP = frozenset(
    "в во на по с со к ко у о об от до из за для без при про под над и или а но не ни же ли что как".split()
)
WORD = re.compile(r"[!+]?[0-9a-zа-яё-]+", re.I)


@lru_cache(maxsize=100_000)
def lemma(word: str) -> str:
    w = word.lower().replace("ё", "е").strip("-")
    if _MORPH is None:
        return w[:5]
    return _MORPH.parse(w)[0].normal_form.replace("ё", "е")


def tokens(text: str) -> list[str]:
    return [t.lower().replace("ё", "е") for t in WORD.findall(text or "")]


@lru_cache(maxsize=200_000)
def lemmas(text: str) -> frozenset[str]:
    return frozenset(lemma(t.lstrip("!+")) for t in tokens(text) if t.lstrip("!+") not in STOP)


class Keyword:
    """A phrase with its operators: `донат стрим -бесплатно`, `"купить торт"`, `!москва торт`."""

    def __init__(self, text: str):
        self.text = text
        body, *minus = re.split(r"\s+-(?=\S)", text.strip())
        self.quoted = body.startswith('"') and body.endswith('"')
        body = body.strip('"[]')
        words = tokens(body)
        self.fixed = {w[1:] for w in words if w.startswith("!")}
        self.need = {lemma(w.lstrip("!+")) for w in words if w.lstrip("!+") not in STOP or w.startswith("+")}
        self.count = len(words)
        self.minus = [set(lemmas(m)) for m in minus]

    def matches(self, query: str, query_lemmas: set[str], query_words: list[str]) -> bool:
        if not self.need or not self.need <= query_lemmas:
            return False
        if self.fixed and not self.fixed <= set(query_words):
            return False
        if self.quoted and len(query_words) != self.count:
            return False
        return not any(m and m <= query_lemmas for m in self.minus)


def blocked(negatives: list[str], query_lemmas: set[str]) -> bool:
    """Campaign negative keywords: one item may be a phrase, all its words must be in the query."""
    for item in negatives:
        need = lemmas(item)
        if need and need <= query_lemmas:
            return True
    return False
