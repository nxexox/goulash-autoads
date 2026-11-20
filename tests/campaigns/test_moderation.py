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


def test_journal_says_period_when_only_dates_changed():
    from autotarget.campaigns.journal import explain
    from autotarget.campaigns.models import ChangeLog

    entry = ChangeLog(
        reason_code="owner_budget",
        action="budget",
        before={"budget": "300"},
        after={"budget": "300", "end": "2026-11-21"},
    )
    assert explain(entry) == "Вы изменили срок рекламы: до 21.11.2026, бюджет 300 ₽"
    entry.after["budget"] = "500"
    assert explain(entry).startswith("Вы изменили бюджет: 300 ₽ → 500 ₽")
