from autotarget.pipeline import marking


def test_inn_checksums():
    assert marking.inn_checksum_ok("7707083893")  # 10 digits, organization
    assert marking.inn_checksum_ok("500100732259")  # 12 digits, person
    assert not marking.inn_checksum_ok("7707083894")
    assert not marking.inn_checksum_ok("500100732258")


def test_validate_by_type():
    advertiser, errors = marking.validate("legal", "7707 083 893", "ООО Ромашка")
    assert errors == [] and advertiser.inn == "7707083893" and advertiser.tin_type == "LEGAL"
    _, errors = marking.validate("individual", "7707083893", "Иванов Иван")
    assert "12 цифр" in errors[0]  # an individual's INN is 12 digits
    _, errors = marking.validate("", "", "")
    assert len(errors) == 2


def test_from_direct_only_when_complete():
    full = {
        "TinInfo": {"TinType": "INDIVIDUAL", "Tin": "500100732259"},
        "ErirAttributes": {"Organization": {"Name": "ИП Иванов"}},
    }
    assert marking.from_direct(full) == marking.Advertiser("individual", "500100732259", "ИП Иванов")
    assert marking.from_direct({"ErirAttributes": {"Organization": {"Name": None}}}) is None
    assert marking.from_direct({}) is None
