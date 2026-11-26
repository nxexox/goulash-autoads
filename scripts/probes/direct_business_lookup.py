"""Read-only probe: can Businesses.get find an organisation (Yandex Business card) by the site URL or by name?
Run explicitly: python -m scripts.probes.direct_business_lookup
"""

from ._common import direct, dump, show

probe = direct("businesses", "get", {"SelectionCriteria": {"Url": "https://nebo.salon/"}, "FieldNames": ["Bad"]})
show("allowed fields", probe.get("error", probe))
detail = probe.get("error", {}).get("error_detail", "")
fields = [f.strip() for f in detail.split(":", 1)[-1].split(",")] if "ожидается" in detail else ["Id", "Name"]
print("fields:", fields)
for criteria in [
    {"Url": "https://nebo.salon/"},
    {"Url": "nebo.salon"},
    {"Name": "НЕБО"},
    {"Url": "https://pilkinail.ru/"},
    {"Url": "https://zasorich.ru/"},
    {"Url": "https://gazelkin.ru/"},
    {"Url": "https://welcomevet.ru/"},
    {"Url": "https://js-service.ru/"},
    {"Url": "https://dvs-avto.ru/"},
]:
    res = direct("businesses", "get", {"SelectionCriteria": criteria, "FieldNames": fields})
    dump(f"business_{list(criteria.values())[0].replace('/', '_').replace(':', '')}", res)
    show(str(criteria), res, limit=2500)
