from autotarget.campaigns.journal import counted


def test_nouns_agree_with_numbers():
    assert counted(1, "площадка") == "1 площадку"
    assert counted(3, "новый запрос") == "3 новых запроса"
    assert counted(5, "слово-исключение") == "5 слов-исключений"
    assert counted(21, "площадка") == "21 площадку"
    assert counted(11, "площадка") == "11 площадок"


def test_applications_in_accusative():
    assert counted(1, "заявка") == "1 заявку"
    assert counted(2, "заявка") == "2 заявки"
    assert counted(5, "заявка") == "5 заявок"
    assert counted(21, "заявка") == "21 заявку"
