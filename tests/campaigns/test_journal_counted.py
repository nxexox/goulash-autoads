from autotarget.campaigns.journal import counted


def test_nouns_agree_with_numbers():
    assert counted(1, "площадка") == "1 площадку"
    assert counted(3, "новый запрос") == "3 новых запроса"
    assert counted(5, "слово-исключение") == "5 слов-исключений"
    assert counted(21, "площадка") == "21 площадку"
    assert counted(11, "площадка") == "11 площадок"
