"""Advertiser data for ad marking (ОРД Яндекса, ЕРИР). Direct registers every ad and adds «Реклама» itself; a direct
advertiser only has to give their type, INN and name. A phone (needed for individuals) cannot be sent via the API,
so the owner adds it in Direct — the screen says so.
"""

from dataclasses import dataclass

TYPES = {
    "legal": ("LEGAL", "Организация (ООО, АО)", 10),
    "individual": ("INDIVIDUAL", "Индивидуальный предприниматель", 12),
    "physical": ("PHYSICAL", "Физическое лицо или самозанятый", 12),
}
_WEIGHTS_10 = [2, 4, 10, 3, 5, 9, 4, 6, 8]
_WEIGHTS_12_1 = [7, 2, 4, 10, 3, 5, 9, 4, 6, 8]
_WEIGHTS_12_2 = [3, 7, 2, 4, 10, 3, 5, 9, 4, 6, 8]


@dataclass(frozen=True)
class Advertiser:
    kind: str  # key of TYPES
    inn: str
    name: str

    @property
    def tin_type(self) -> str:
        return TYPES[self.kind][0]

    @property
    def needs_phone_in_direct(self) -> bool:
        return self.kind == "physical"


def validate(kind: str, inn: str, name: str) -> tuple[Advertiser | None, list[str]]:
    errors = []
    inn = "".join(ch for ch in inn if ch.isdigit())
    if kind not in TYPES:
        errors.append("Выберите, кто вы: организация, ИП или физическое лицо.")
    elif len(inn) != TYPES[kind][2] or not inn_checksum_ok(inn):
        errors.append(
            f"Проверьте ИНН: у {'организации' if kind == 'legal' else 'вас'} он из {TYPES[kind][2]} цифр, "
            "и, похоже, в нём опечатка."
        )
    if len(name.strip()) < 3:
        errors.append("Укажите название организации или ФИО — как в документах.")
    return (Advertiser(kind, inn, name.strip()) if not errors else None), errors


def inn_checksum_ok(inn: str) -> bool:
    digits = [int(c) for c in inn]
    if len(digits) == 10:
        return _check(digits, _WEIGHTS_10) == digits[9]
    if len(digits) == 12:
        return _check(digits, _WEIGHTS_12_1) == digits[10] and _check(digits, _WEIGHTS_12_2) == digits[11]
    return False


def from_direct(client: dict) -> Advertiser | None:
    """What Direct already has, so the owner is not asked twice."""
    tin = client.get("TinInfo") or {}
    name = ((client.get("ErirAttributes") or {}).get("Organization") or {}).get("Name")
    kind = next((k for k, (api, _, _) in TYPES.items() if api == tin.get("TinType")), None)
    if kind and tin.get("Tin") and name:
        return Advertiser(kind, tin["Tin"], name)
    return None


def _check(digits: list[int], weights: list[int]) -> int:
    return sum(d * w for d, w in zip(digits, weights, strict=False)) % 11 % 10
