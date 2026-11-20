from autotarget.campaigns import moderation


def ad(status, reason=""):
    return {"name": "маникюр", "state": {"Status": status, "StatusClarification": reason}}


def test_only_rejected_ads_with_reason_and_hint():
    ads = [ad("ACCEPTED"), ad("REJECTED", "Отклонено: использование превосходной степени без подтверждения")]
    result = moderation.rejected(ads)
    assert len(result) == 1
    assert result[0]["reason"].startswith("Отклонено") and "«лучший»" in result[0]["hint"]


def test_unknown_reason_gets_the_default_hint():
    assert moderation.hint(ad("REJECTED", "Нарушение правил")) == moderation.DEFAULT_HINT
    assert moderation.rejected([ad("REJECTED")])[0]["reason"] == "Причина не указана"
