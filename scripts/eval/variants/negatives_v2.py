"""N1: negative words that generalize. Production takes every word seen only in rejected phrases; on new queries
that kills 7% of good ones («стоимость», «под ключ», «кухонь»). Rules here:
- a word must occur in at least MIN_PHRASES different rejected phrases (one-off words are noise, not a signal);
- never commercial or function words, never a stem of the business's own services and activity;
- at least 3 letters, not a number."""

from collections import Counter, defaultdict

from autotarget.pipeline import semantics

MIN_PHRASES = 2
KEEP = {  # words that make a query MORE commercial or are pure grammar — never negative
    "цена",
    "цены",
    "стоимость",
    "сколько",
    "стоит",
    "прайс",
    "недорого",
    "дешево",
    "купить",
    "заказать",
    "заказ",
    "записаться",
    "запись",
    "рядом",
    "ключ",
    "под",
    "для",
    "через",
    "как",
    "что",
    "где",
    "кто",
    "это",
    "или",
    "при",
    "без",
    "все",
    "его",
    "она",
    "они",
    "можно",
    "нужно",
    "лучше",
    "срочно",
    "круглосуточно",
    "дом",
    "дому",
    "услуги",
    "услуга",
    "мастер",
    "компания",
    "фирма",
    "студия",
    "салон",
    "сервис",
    "центр",
    "онлайн",
    "интернет",
    "москва",
    "москве",
    "спб",
    "отзывы",
    "адрес",
    "телефон",
    "сайт",
    "официальный",
    "район",
    "метро",
    "улица",
}


def build(judged: list[semantics.Judged], profile: dict, *, min_phrases: int = MIN_PHRASES) -> list[str]:
    stem = semantics._stem  # noqa: SLF001
    own = set()
    for text in [s["name"] for s in profile.get("services", [])] + [(profile.get("activity") or {}).get("text", "")]:
        own |= {stem(w) for w in semantics.words_of(text or "")}
    good = {stem(w) for j in judged if j.label != "irrelevant" for w in semantics.words_of(j.phrase)}
    phrases: dict[str, set] = defaultdict(set)
    waste: Counter[str] = Counter()
    for j in judged:
        if j.label == "irrelevant" and j.reason != "редкий запрос":
            for w in semantics.words_of(j.phrase):
                s = stem(w)
                if s in good or s in own or w in KEEP or len(w) < 3 or w.isdigit():
                    continue
                phrases[w].add(j.phrase)
                waste[w] += j.count
    return [w for w, c in waste.most_common() if len(phrases[w]) >= min_phrases and c >= semantics.MIN_COUNT][:100]


def build3(judged, profile):
    return build(judged, profile, min_phrases=3)


def only_min_phrases(judged, profile):  # ablation: just the ≥2 phrases rule
    stem = semantics._stem  # noqa: SLF001
    good = {stem(w) for j in judged if j.label != "irrelevant" for w in semantics.words_of(j.phrase)}
    phrases, waste = defaultdict(set), Counter()
    for j in judged:
        if j.label == "irrelevant":
            for w in semantics.words_of(j.phrase):
                if stem(w) not in good and len(w) > 2 and not w.isdigit():
                    phrases[w].add(j.phrase)
                    waste[w] += j.count
    return [w for w, c in waste.most_common() if len(phrases[w]) >= 2 and c >= semantics.MIN_COUNT][:100]


def only_keep(judged, profile):  # ablation: stop-list + own stems, any number of phrases
    return build(judged, profile, min_phrases=1)


def without_seen(judged, profile):  # overfitting check: stop-list without the words seen as killers in this data
    seen = {"ключ", "под", "стоимость", "сколько", "срочно"}
    KEEP.difference_update(seen)
    try:
        return build(judged, profile)
    finally:
        KEEP.update(seen)
