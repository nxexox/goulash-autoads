from autotarget.integrations.metrika import Counter, Goal, MetrikaClient
from tests.conftest import ok


def make(api):
    return MetrikaClient("token", base_url="https://metrika.test/management/v1", **api.kwargs)


def test_counters_and_goals(fake_api):
    api = fake_api(
        ok({"counters": [{"id": 1, "name": "Салон", "site2": {"site": "salon.ru"}}]}),
        ok({"goals": [{"id": 7, "name": "Автоцель: отправка формы", "type": "form", "goal_source": "auto"}]}),
    )
    client = make(api)
    assert client.counters() == [Counter(1, "Салон", "salon.ru")]
    assert client.goals(1) == [Goal(7, "Автоцель: отправка формы", "form", is_auto=True)]
    assert api.requests[0].headers["Authorization"] == "OAuth token"


def test_create_goal(fake_api):
    api = fake_api(ok({"goal": {"id": 9, "name": "Мессенджер", "type": "messenger", "goal_source": "user"}}))
    goal = make(api).create_goal(1, "Мессенджер", "messenger", [{"type": "messenger", "url": "all_messengers"}])
    assert goal.id == 9 and not goal.is_auto
    assert api.body()["goal"]["type"] == "messenger"


def test_goal_reaches_and_ad_visits(fake_api):
    api = fake_api(ok({"totals": [1200.0, 0.0, 900.0]}), ok({"totals": [40.0]}))
    client = MetrikaClient("t", base_url="https://m.test/management/v1", stat_url="https://m.test/stat/v1",
                           **api.kwargs)  # fmt: skip
    assert client.goal_reaches(5, [7, 8]) == (1200, {7: 0, 8: 900})
    assert api.requests[0].url.params["metrics"] == "ym:s:visits,ym:s:goal7reaches,ym:s:goal8reaches"
    assert api.requests[0].url.path == "/stat/v1/data"
    assert client.ad_visits(5) == 40
    assert api.requests[1].url.params["filters"] == "ym:s:lastsignTrafficSource=='ad'"
