"""Read-only probe: what the advertiser's Direct account says about the business itself — organisations from
Yandex Business, contact cards of old campaigns, the client's TIN. Changes nothing, costs nothing (API points).
Run explicitly: python -m scripts.probes.direct_org
"""

from ._common import direct, dump, show

CLIENT_FIELDS = [
    "ClientId",
    "ClientInfo",
    "Login",
    "Phone",
    "CountryId",
    "Type",
    "Representatives",
    "TinInfo",
    "ErirAttributes",
]
BUSINESS_FIELDS = ["Id", "Name", "Address", "Phone", "ProfileUrl", "IsPublished", "Rubric", "Type"]
VCARD_FIELDS = [
    "Id",
    "CampaignId",
    "Country",
    "City",
    "Street",
    "House",
    "Building",
    "CompanyName",
    "WorkTime",
    "Phone",
    "ContactEmail",
    "ExtraMessage",
    "Ogrn",
    "MetroStationId",
    "InstantMessenger",
]


def get(service: str, fields: list[str], criteria: dict | None = None) -> dict:
    """Ask for every field; if the API rejects one, drop fields one by one to learn which exist."""
    res = direct(
        service,
        "get",
        {"SelectionCriteria": criteria or {}, "FieldNames": fields} if criteria is not None else {"FieldNames": fields},
    )
    if "error" not in res:
        return res
    show(f"{service}.get with {fields}", res["error"])
    ok = []
    for f in fields:
        one = direct(
            service,
            "get",
            {"SelectionCriteria": criteria or {}, "FieldNames": ok + [f]}
            if criteria is not None
            else {"FieldNames": ok + [f]},
        )
        if "error" not in one:
            ok.append(f)
    print(f"{service}: accepted fields {ok}")
    return direct(
        service,
        "get",
        {"SelectionCriteria": criteria or {}, "FieldNames": ok} if criteria is not None else {"FieldNames": ok},
    )


for name, service, fields, criteria in [
    ("clients", "clients", CLIENT_FIELDS, None),
    ("businesses", "businesses", BUSINESS_FIELDS, {}),
    ("vcards", "vcards", VCARD_FIELDS, {}),
]:
    res = get(service, fields, criteria)
    dump(f"org_{name}", res)
    show(name, res)
