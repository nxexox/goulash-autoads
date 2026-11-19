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
