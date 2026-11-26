"""Round 3b: v4 + style rules in code — near-duplicate titles dropped (6 asked, 5 kept), a word repeated within
a line (any form) or filler words reject the line; exact facts and «clients are not facts» in the prompt."""

import re

from autotarget.pipeline import ads, semantics
from variants import ads_v4

ads_v4.PROMPT = "ads_v5"
_v4_check = ads_v4.check  # the original: write() swaps ads_v4.check for ours
FILLER = re.compile(
    r"\b(комфортн\w*|удобн\w*|качественн\w*|профессиональн\w*|с использованием|осуществля\w*|"
    r"предоставля\w*)\b",
    re.I,
)
STOP = {"для", "при", "без", "под", "над", "ваш", "вам", "вас", "наш", "нас", "это", "или", "все", "как"}


class Flat6(ads_v4.Flat):
    title6: str

    def to_copy(self):
        d = self.model_dump()
        return ads.AdCopy(titles=[d[f"title{i}"] for i in range(1, 7)], texts=[d[f"text{i}"] for i in range(1, 4)])


def _stems(line: str) -> list[str]:
    return [semantics._stem(w) for w in semantics.words_of(line) if len(w) > 2 and w not in STOP]  # noqa: SLF001


def check(copy, service, profile, task):
    titles, texts, problems = _v4_check(copy, service, profile, task)
    kept_titles, seen = [], []
    for t in titles:
        stems = set(_stems(t))
        if any(len(stems & s) >= 0.8 * min(len(stems), len(s)) for s in seen if s):
            continue  # a near-duplicate: drop silently, the 6th title covers it
        seen.append(stems)
        kept_titles.append(t)
    out_texts = []
    for line in kept_titles[:5] + texts:
        stems = _stems(line)
        if len(stems) != len(set(stems)):
            problems.append(f"«{line}»: одно слово повторяется в строке")
        elif FILLER.search(line):
            problems.append(f"«{line}»: вода — «{FILLER.search(line).group(0)}»")
        elif line in texts:
            out_texts.append(line)
    good_titles = [t for t in kept_titles[:5] if not any(p.startswith(f"«{t}»") for p in problems)]
    return good_titles, out_texts, problems


def write(task, profile, llm, writer, judge):
    flat, chk = ads_v4.Flat, ads_v4.check
    ads_v4.Flat, ads_v4.check = Flat6, check
    try:
        return ads_v4.write(task, profile, llm, writer, judge)
    finally:
        ads_v4.Flat, ads_v4.check = flat, chk
