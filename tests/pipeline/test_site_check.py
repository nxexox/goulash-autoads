from autotarget.integrations.browser import PageProbe, View
from autotarget.pipeline import site_check
from autotarget.pipeline.site_check import Page, evaluate

COUNTER = {"id": 5, "goals": [{"id": 7, "name": "Звонок с сайта", "type": "phone"},
                              {"id": 8, "name": "Посещение", "type": "url"}]}  # fmt: skip
GOAL = {"counter_id": 5, "goal_id": 7, "name": "Звонок с сайта"}
CALL = {"visible": True, "top": 100}


def page(url="https://salon.ru/", services=("Маникюр",), **kw) -> Page:
    mobile = kw.pop("mobile", None) or View(phones=[CALL], viewport_height=844, text="Маникюр", load_ms=1500)
    probe = PageProbe(url=url, final_url=url, status=200, metrika_hits=[5], mobile=mobile, desktop=mobile)
    for key, value in kw.items():
        setattr(probe, key, value)
    return Page(url, list(services), probe)


def codes(report, level=None):
    return [f.code for f in report.findings if level is None or f.level == level]


def test_a_healthy_page_has_nothing_to_say():
    report = evaluate([page()], COUNTER, GOAL, (1000, {7: 30, 8: 100}))
    assert report.findings == [] and report.tracking_broken is False and report.false_goals == []


def test_a_page_that_does_not_open_blocks_its_services_only():
    two = evaluate(
        [page(metrika_hits=[]), page("https://salon.ru/x", ["Педикюр"], metrika_hits=[])], COUNTER, GOAL, None
    )
    assert len(two.findings) == 1 and two.findings[0].services == ["Маникюр", "Педикюр"]  # one line, both services
    report = evaluate([page(), page("https://salon.ru/x", ["Педикюр"], status=404)], COUNTER, GOAL, None)
    assert codes(report, "block") == ["page_down"] and report.blocked == ["Педикюр"]
    assert report.tracking_broken is False  # the other page fires


def test_a_captcha_is_unknown_not_broken():
    report = evaluate([page(bot_wall=True)], COUNTER, GOAL, None)
    assert codes(report) == ["bot_wall"] and report.blocked == [] and report.tracking_broken is None


def test_metrika_not_firing_another_counter_or_no_code():
    report = evaluate([page(metrika_hits=[])], COUNTER, GOAL, None)
    assert codes(report, "tracking") == ["no_hit"] and report.tracking_broken
    assert "нет кода" in report.findings[0].title
    elsewhere = evaluate([page(metrika_hits=[])], COUNTER, GOAL, (500, {}))  # the counter has visits from other pages
    assert "стоит на других страницах" in elsewhere.findings[0].title
    other = evaluate([page(metrika_hits=[99])], COUNTER, GOAL, None)
    assert "другой счётчик" in other.findings[0].title
    gated = evaluate([page(metrika_hits=[], html_counters=[5], consent_gated=True)], COUNTER, GOAL, None)
    assert "согласия на cookie" in gated.findings[0].title
    silent = evaluate([page(metrika_hits=[], html_counters=[5])], COUNTER, GOAL, None)
    assert "не отправил" in silent.findings[0].title


def test_no_counter_at_all():
    report = evaluate([page()], None, None, None)
    assert codes(report) == ["no_counter"] and report.tracking_broken


def test_dead_and_false_goals():
    dead = evaluate([page()], COUNTER, GOAL, (1000, {7: 0, 8: 900}))
    assert codes(dead) == ["dead_goal"] and dead.false_goals == [8]
    false = evaluate([page()], COUNTER, {**GOAL, "goal_id": 8}, (1000, {7: 3, 8: 900}))
    assert "false_goal" in codes(false)
    few = evaluate([page()], COUNTER, GOAL, (50, {7: 0, 8: 50}))  # too few visits to judge
    assert codes(few) == []


def test_the_goal_needs_something_to_fire_on():
    bare = View(forms=[{"visible": True, "top": 300}], viewport_height=844, load_ms=1000)
    report = evaluate([page(mobile=bare)], COUNTER, GOAL, None)
    assert codes(report, "tracking") == ["goal_no_target"]


def test_lost_visits_after_launch():
    report = evaluate([page()], COUNTER, GOAL, None, clicks_visits=(200, 40))
    assert codes(report) == ["lost_visits"]
    assert codes(evaluate([page()], COUNTER, GOAL, None, clicks_visits=(20, 0))) == []  # too few clicks


def test_advice_on_what_a_phone_visitor_sees():
    cases = {
        "no_contacts": View(viewport_height=844),
        "contacts_below": View(phones=[{"visible": True, "top": 2000}], viewport_height=844),
        "phone_not_link": View(plain_phones=2, forms=[{"visible": True, "top": 10}], viewport_height=844),
        "form_hidden": View(phones=[CALL], forms=[{"visible": False, "top": 0}], viewport_height=844),
        "slow": View(phones=[CALL], viewport_height=844, load_ms=9000),
        "not_mobile": View(phones=[CALL], viewport_height=844, viewport_meta=False),
    }
    for code, view in cases.items():
        report = evaluate([page(mobile=view, desktop=view)], COUNTER, None, None)
        assert code in codes(report, "advice"), code


def test_a_shop_is_not_told_to_show_a_phone():
    shop = evaluate([page(mobile=View(viewport_height=844))], COUNTER, {**GOAL, "action": "purchase"}, None)
    assert "no_contacts" not in codes(shop)


def test_a_vk_page_is_not_asked_for_metrika():
    report = evaluate([page(metrika_hits=[])], None, None, None, vk=True)
    assert codes(report) == [] and report.tracking_broken is None


def test_llm_advice_is_marked(monkeypatch):
    class Llm:
        def complete_json(self, model, messages, schema):
            class R:
                data = schema(tips=[{"title": "Нет цены", "fix": "Добавьте «от …»"}])
                usage = None

            assert "Маникюр" in messages[1]["content"]
            return R()

    report = evaluate([page()], COUNTER, GOAL, None)
    site_check.advise(report, [page()], "Салон", Llm(), "m")
    assert report.findings[-1].by_llm and report.findings[-1].title == "Нет цены"


def test_a_vk_community_closed_blocked_or_silent():
    open_ = {"name": "Салон", "closed": 0, "deactivated": "", "contacts": True, "can_message": 1}
    assert site_check.evaluate_vk(open_, ["Маникюр"], "https://vk.com/salon").findings == []
    closed = site_check.evaluate_vk({**open_, "closed": 1}, ["Маникюр"], "https://vk.com/salon")
    assert [f.code for f in closed.findings] == ["vk_closed"] and closed.blocked == ["Маникюр"]
    banned = site_check.evaluate_vk({**open_, "deactivated": "banned"}, ["Маникюр"], "u")
    assert banned.blocked == ["Маникюр"]
    silent = site_check.evaluate_vk({**open_, "contacts": False, "can_message": 0}, [], "u")
    assert [f.level for f in silent.findings] == ["advice"]
    unknown = site_check.evaluate_vk(None, [], "u")
    assert [f.level for f in unknown.findings] == ["unknown"] and unknown.blocked == []
