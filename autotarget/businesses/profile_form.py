"""Profile editing: the profile is a document of facts, edited row by row (keep / change / add).

After the owner saves, every kept fact counts as confirmed: its source stays if the text is unchanged,
otherwise it becomes "owner". Assumptions therefore disappear only through the owner's review.
"""

from dataclasses import dataclass, field

OWNER = "owner"
EMPTY_ROWS = 2

SINGLE_FACTS = ["activity", "city", "address", "service_area"]
LIST_FACTS = ["advantages", "audience", "not_offered"]


@dataclass
class Row:
    index: int
    text: str = ""
    price: str = ""
    source: str | None = None
    keep: bool = True

    @property
    def is_assumption(self) -> bool:
        return bool(self.text) and self.source is None


@dataclass
class ProfileEditor:
    name: str
    facts: dict[str, Row]
    lists: dict[str, list[Row]]
    errors: list[str] = field(default_factory=list)

    @classmethod
    def from_data(cls, data: dict) -> "ProfileEditor":
        facts = {key: Row(0, *_fact(data.get(key))) for key in SINGLE_FACTS}
        lists = {key: _rows([(_text(f), "", _source(f)) for f in data.get(key) or []]) for key in LIST_FACTS}
        lists["services"] = _rows(
            [(s.get("name", ""), s.get("price") or "", s.get("source")) for s in data.get("services") or []]
        )
        return cls(name=data.get("name", ""), facts=facts, lists=lists)

    @classmethod
    def from_post(cls, post, original: dict) -> "ProfileEditor":
        editor = cls.from_data(original)
        editor.name = post.get("name", "").strip()
        for key, row in editor.facts.items():
            row.text = post.get(key, "").strip()
        for key in ["services", *LIST_FACTS]:
            editor.lists[key] = [
                Row(
                    i,
                    text=post.get(f"{key}-{i}-text", "").strip(),
                    price=post.get(f"{key}-{i}-price", "").strip(),
                    source=post.get(f"{key}-{i}-source") or None,
                    keep=post.get(f"{key}-{i}-keep") == "on",
                )
                for i in range(int(post.get(f"{key}-count", 0)))
            ]
        if not editor.name:
            editor.errors.append("Укажите, как называется бизнес.")
        if not editor.kept("services"):
            editor.errors.append("Оставьте хотя бы одну услугу — без неё нечего рекламировать.")
        return editor

    def kept(self, key: str) -> list[Row]:
        return [row for row in self.lists[key] if row.keep and row.text]

    def to_data(self, original: dict) -> dict:
        """New profile version: original data (contacts, photos, goals) with the owner's edits applied."""
        data = dict(original)
        data["name"] = self.name
        for key, row in self.facts.items():
            data[key] = {"text": row.text, "source": _confirmed(row, original.get(key))} if row.text else None
        for key in LIST_FACTS:
            data[key] = [{"text": r.text, "source": _confirmed_in_list(r, original.get(key))} for r in self.kept(key)]
        data["services"] = [
            {
                "name": r.text,
                "price": r.price or None,
                "source": _confirmed_in_list(r, original.get("services"), "name"),
            }
            for r in self.kept("services")
        ]
        return data


def _rows(items: list[tuple[str, str, str | None]]) -> list[Row]:
    rows = [Row(i, text, price, source) for i, (text, price, source) in enumerate(items)]
    return rows + [Row(len(rows) + i, keep=True) for i in range(EMPTY_ROWS)]


def _fact(fact) -> tuple[str, str, str | None]:
    return (_text(fact), "", _source(fact))


def _text(fact) -> str:
    return (fact or {}).get("text", "") if isinstance(fact, dict) else str(fact or "")


def _source(fact) -> str | None:
    return fact.get("source") if isinstance(fact, dict) else None


def _confirmed(row: Row, original) -> str:
    return _source(original) if _text(original) == row.text and _source(original) else OWNER


def _confirmed_in_list(row: Row, original_items, text_key: str = "text") -> str:
    for item in original_items or []:
        if item.get(text_key) == row.text and item.get("source"):
            return item["source"]
    return OWNER
