"""Judge sees where the business works (service_area): «доставка по Москве», «онлайн по всей России»."""

from autotarget.pipeline import semantics


def _brief(profile: dict, services: list[str]) -> str:
    area = (profile.get("service_area") or {}).get("text", "")
    return _original(profile, services) + f"\nГде работает: {area or 'не указано'}"


_original = semantics._profile_brief  # noqa: SLF001
semantics._profile_brief = _brief  # noqa: SLF001
