"""Moderation results in plain words: Direct's reason as is, plus what to do about it.

Direct's reason text (StatusClarification) is shown verbatim — it is the authority; the hint only translates the
most common reasons into an action the owner can take on this screen.
"""

HINTS = [
    (("превосход", "лучш", "№ 1", "№1"), "Уберите слова «лучший», «самый», «№1» — для них Яндекс требует документы."),
    (("недоступ", "не открыва", "не работает сайт"), "Проверьте, что сайт открывается, и сохраните объявление снова."),
    (
        ("не соответств", "отсутствует на сайте", "на сайте нет"),
        "Объявление должно говорить то же, что сайт: проверьте цены и услуги в тексте.",
    ),
    (
        ("лиценз", "сертификат", "документ"),
        "Яндекс просит документы (лицензию или сертификат) — их загружают в Директе, в разделе «Документы».",
    ),
    (("заглав", "регистр"), "Уберите слова, написанные целиком заглавными буквами."),
    (("телефон",), "Уберите телефон из текста — клиенты увидят его на сайте и в карточке организации."),
]
DEFAULT_HINT = "Поправьте текст по причине выше и сохраните — отправим на проверку снова. Подробности — в Директе."


def rejected(ads: list[dict]) -> list[dict]:
    """Ads Direct rejected, each with the reason and a hint."""
    return [
        {**ad, "reason": ad["state"].get("StatusClarification") or "Причина не указана", "hint": hint(ad)}
        for ad in ads
        if ad.get("state", {}).get("Status") == "REJECTED"
    ]


def hint(ad: dict) -> str:
    reason = (ad.get("state", {}).get("StatusClarification") or "").lower()
    return next((text for keys, text in HINTS if any(k in reason for k in keys)), DEFAULT_HINT)
