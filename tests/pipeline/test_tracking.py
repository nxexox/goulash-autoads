from autotarget.integrations.metrika import Counter, Goal
from autotarget.pipeline import tracking


class FakeMetrika:
    def __init__(self, counters=(), goals=()):
        self._counters, self._goals, self.created = list(counters), list(goals), []

    def counters(self):
        return self._counters

    def create_counter(self, name, site):
        counter = Counter(500, name, site)
        self._counters.append(counter)
        return counter, "<script>ym(500)</script>"

    def counter_code(self, counter_id):
        return f"<script>ym({counter_id})</script>"

    def goals(self, counter_id):
        return self._goals

    def create_goal(self, counter_id, name, goal_type, conditions):
        self.created.append((name, goal_type, conditions))
        goal = Goal(len(self.created), name, goal_type, False)
        self._goals.append(goal)
        return goal


CONTACTS = {
    "booking": ["https://n1139481.yclients.com/company/1"],
    "messengers": ["https://t.me/x"],
    "phones": ["+73433430630"],
}


def test_creates_counter_and_goals_for_found_contacts():
    metrika = FakeMetrika()
    result = tracking.ensure("https://www.nebo.salon/", "НЕБО", CONTACTS, metrika)
    assert result.created_counter and result.counter_id == 500 and "ym(500)" in result.code
    assert [(n, t) for n, t, _ in metrika.created] == [
        ("Переход в онлайн-запись", "url"),
        ("Переход в мессенджер", "messenger"),
        ("Звонок с сайта", "phone"),
    ]
    assert metrika.created[0][2] == [{"type": "contain", "url": "n1139481.yclients.com"}]


def test_existing_counter_and_goal_types_are_reused():
    metrika = FakeMetrika([Counter(7, "Салон", "nebo.salon")], [Goal(1, "Звонок", "phone", True)])
    result = tracking.ensure("https://nebo.salon/", "НЕБО", {"phones": ["+7"], "emails": ["a@b"]}, metrika)
    assert not result.created_counter and result.counter_id == 7
    assert result.created_goals == ["Письмо с сайта"]  # phone goal already exists


def test_without_contacts_phone_and_messenger_are_assumed():
    assert [t for _, t, _ in tracking.wanted_goals({})] == ["phone", "messenger"]
