"""Direct API v5/v501 JSON, Reports and Live 4 over one `Account`, plus `/sim/*` controls.

`handle(account, method, path, headers, body) -> (status, headers, text)` is transport-free: the HTTP server and
the in-process httpx transport both call it. Shapes follow responses recorded on a live account
(scripts/probes/out/); only what the service uses is implemented, anything else answers error 55 like Direct
does for an unknown method.
"""

import base64
import hashlib
import json
from datetime import date, datetime

from . import reports
from .account import MSK, Account, Ad, AdGroup, Campaign, KeywordItem
from .words import Keyword

UNITS_LIMIT = 160_000
TITLE_MAX, TEXT_MAX, CALLOUT_MAX = 56, 81, 25
NEGATIVES_MAX_CHARS = 20_000
EXCLUDED_MAX = 1000
KEYWORDS_PER_GROUP = 200
AUTOBUDGET_WARNING = (
    "Опция автоматической поисковой ставки не будет применена, так как установлена автобюджетная стратегия"
)


class ItemError(Exception):
    def __init__(self, code: int, message: str, details: str = ""):
        self.item = {"Code": code, "Message": message, "Details": details}


def _err(code: int, message: str, details: str = "") -> dict:
    return {"Errors": [{"Code": code, "Message": message, "Details": details}]}


def _ok(**fields) -> dict:
    return {**fields, "Errors": []}


# --- entry point ----------------------------------------------------------------------------------------------


def handle(account: Account, method: str, path: str, headers: dict, body: bytes) -> tuple[int, dict, str]:
    account.sync_clock()
    path = path.split("?")[0].rstrip("/")
    try:
        payload = json.loads(body or b"{}")
    except ValueError:
        return 400, {}, json.dumps({"error": {"error_code": 8000, "error_string": "Неверный JSON"}})
    if path.startswith("/sim"):
        return _sim(account, method, path, payload)
    if path.endswith("/live/v4/json"):
        return 200, {}, json.dumps(_live4(account, payload), ensure_ascii=False)
    if path.endswith("/reports"):
        return reports.handle(account, headers, payload)
    service = path.rsplit("/", 1)[-1]
    name = payload.get("method", "")
    faults = account.scenario.faults
    if account.rng.random() < faults.error_rate:
        account.calls.append({"service": service, "method": name, "error": 1000})
        return 200, _units(account, 0), _error(1000, "Сервис временно недоступен", "Повторите запрос позже")
    handler = SERVICES.get((service, name))
    if handler is None:
        return 200, _units(account, 0), _error(55, "Не найден метод", f"{service}.{name}")
    try:
        result = handler(account, payload.get("params") or {})
    except ItemError as exc:
        return 200, _units(account, 0), _error(exc.item["Code"], exc.item["Message"], exc.item["Details"])
    if name not in ("get",):
        account.cache.clear()  # matching depends on phrases, negatives and ads
    cost = 10 + 2 * len(json.dumps(result)) // 1000
    account.units_spent += cost
    account.calls.append({"service": service, "method": name, "error": None})
    if name not in ("get",) and account.rng.random() < faults.lost_write_rate:
        return 502, {}, "Bad Gateway"  # applied, but the caller never learns it
    return 200, _units(account, cost), json.dumps({"result": result}, ensure_ascii=False)


def _units(account: Account, cost: int) -> dict:
    rest = max(UNITS_LIMIT - account.units_spent, 0)
    return {"Units": f"{cost}/{rest}/{UNITS_LIMIT}", "RequestId": hashlib.md5(str(account.now).encode()).hexdigest()}


def _error(code: int, string: str, detail: str) -> str:
    return json.dumps(
        {"error": {"error_code": code, "error_string": string, "error_detail": detail}}, ensure_ascii=False
    )


def _ids(params: dict) -> list[int]:
    return [int(i) for i in (params.get("SelectionCriteria") or {}).get("Ids") or []]


# --- campaigns ------------------------------------------------------------------------------------------------


def _strategy_period(search: dict) -> dict | None:
    for value in search.values():
        if isinstance(value, dict) and "CustomPeriodBudget" in value:
            return value["CustomPeriodBudget"]
    return None


def _check_period(account: Account, period: dict) -> None:
    s = account.scenario.strategy
    start, end = date.fromisoformat(period["StartDate"]), date.fromisoformat(period["EndDate"])
    days = (end - start).days + 1
    limit = period["SpendLimit"] / 1_000_000
    minimum = max(s.min_total, s.min_daily * days)
    if end < start:
        raise ItemError(5005, "Поле задано неверно", "Дата окончания раньше даты начала")
    if limit < minimum:
        raise ItemError(
            5005, "Поле задано неверно", f"Бюджет на период {days} дн. должен быть не меньше {minimum:.0f} руб."
        )


def _schedule(tt: dict | None) -> list[list[int]] | None:
    if not tt:
        return None
    rows = [[100] * 24 for _ in range(7)]
    for item in tt.get("Schedule", {}).get("Items", []):
        day, *hours = (int(x) for x in item.split(","))
        rows[day - 1] = hours
    return rows


def campaigns_add(account: Account, params: dict) -> dict:
    out = []
    for item in params.get("Campaigns", []):
        try:
            unified = item.get("UnifiedCampaign") or {}
            strategy = unified.get("BiddingStrategy") or {}
            search = strategy.get("Search") or {}
            period = _strategy_period(search)
            if not item.get("Name"):
                raise ItemError(8000, "Неверный запрос", "Не задано имя кампании")
            if period is None:
                raise ItemError(8000, "Неверный запрос", "Стратегия без бюджета на период не поддерживается")
            _check_period(account, period)
            negatives = (item.get("NegativeKeywords") or {}).get("Items") or []
            if sum(len(w) + 1 for w in negatives) > NEGATIVES_MAX_CHARS:
                raise ItemError(5001, "Превышена длина", "Минус-фразы кампании длиннее 20 000 символов")
            c = Campaign(
                id=account.new_id(),
                name=item["Name"],
                start=date.fromisoformat(item.get("StartDate") or period["StartDate"]),
                end=date.fromisoformat(period["EndDate"]),
                limit=period["SpendLimit"] / 1_000_000,
                search={**search, **_with_budget_type(search)},
                network=strategy.get("Network") or {"BiddingStrategyType": "NETWORK_DEFAULT"},
                negatives=list(negatives),
                schedule=_schedule(item.get("TimeTargeting")),
                counter_ids=(unified.get("CounterIds") or {}).get("Items") or [],
                raw=item,
            )
            account.campaigns[c.id] = c
            out.append(_ok(Id=c.id))
        except ItemError as exc:
            out.append({"Errors": [exc.item]})
    return {"AddResults": out}


def _with_budget_type(search: dict) -> dict:
    out = {}
    for key, value in search.items():
        if isinstance(value, dict) and "CustomPeriodBudget" in value:
            out[key] = {**value, "BudgetType": "CUSTOM_PERIOD_BUDGET", "BidCeiling": value.get("BidCeiling")}
    return out


def _campaign_view(account: Account, c: Campaign, fields: list[str], unified: list[str]) -> dict:
    state, status, clarification = account.campaign_status(c)
    full = {
        "Id": c.id,
        "Name": c.name,
        "State": state,
        "Status": status,
        "StatusClarification": clarification,
        "StatusPayment": "ALLOWED",
        "StartDate": c.start.isoformat(),
        "EndDate": c.end.isoformat(),
        "NegativeKeywords": {"Items": c.negatives} if c.negatives else None,
        "ExcludedSites": {"Items": c.excluded_sites} if c.excluded_sites else None,
        "Statistics": {"Clicks": 0, "Impressions": 0},
        "Funds": {"Mode": "SHARED_ACCOUNT_FUNDS", "SharedAccountFunds": {"Spend": int(c.spent * 1e6)}},
    }
    view = {k: full[k] for k in fields if k in full}
    if unified:
        u = {"BiddingStrategy": {"Search": c.search, "Network": c.network}, "CounterIds": {"Items": c.counter_ids}}
        view["UnifiedCampaign"] = {k: u[k] for k in unified if k in u}
    return view


def campaigns_get(account: Account, params: dict) -> dict:
    ids = _ids(params)
    fields = params.get("FieldNames") or ["Id"]
    unified = params.get("UnifiedCampaignFieldNames") or []
    found = [c for c in account.campaigns.values() if not ids or c.id in ids]
    return {"Campaigns": [_campaign_view(account, c, fields, unified) for c in found]} if found else {}


def campaigns_update(account: Account, params: dict) -> dict:
    out = []
    for item in params.get("Campaigns", []):
        c = account.campaigns.get(int(item.get("Id", 0)))
        if c is None:
            out.append(_err(8800, "Объект не найден", "Кампания не найдена"))
            continue
        try:
            if "NegativeKeywords" in item:
                words = (item["NegativeKeywords"] or {}).get("Items") or []
                if sum(len(w) + 1 for w in words) > NEGATIVES_MAX_CHARS:
                    raise ItemError(5001, "Превышена длина", "Минус-фразы кампании длиннее 20 000 символов")
                c.negatives = list(words)
            if "ExcludedSites" in item:
                sites = (item["ExcludedSites"] or {}).get("Items") or []
                if len(sites) > EXCLUDED_MAX:
                    raise ItemError(5001, "Превышено количество", "Не больше 1000 площадок")
                c.excluded_sites = list(sites)
            if "TimeTargeting" in item:
                c.schedule = _schedule(item["TimeTargeting"])
            if "StartDate" in item:
                c.start = date.fromisoformat(item["StartDate"])
            unified = item.get("UnifiedCampaign") or {}
            strategy = unified.get("BiddingStrategy") or {}
            if "Search" in strategy:
                new = strategy["Search"]
                period = _strategy_period(new)
                if period:
                    _check_period(account, period)
                    c.limit = period["SpendLimit"] / 1_000_000
                    c.end = date.fromisoformat(period["EndDate"])
                    new_start = date.fromisoformat(period["StartDate"])
                    if new_start > c.start or new_start == account.now.date():  # a renewal starts a new period
                        c.spent, c.day_target = 0.0, {}
                if new.get("BiddingStrategyType") != c.search.get("BiddingStrategyType"):
                    c.learning_until = None  # a new strategy learns from scratch
                c.search = {**{k: v for k, v in c.search.items() if k == "PlacementTypes"}, **new}
                c.search.update(_with_budget_type(new))
                c.day_target.pop(account.now.date(), None)
            if "Network" in strategy:
                c.network = strategy["Network"]
            if "CounterIds" in unified:
                c.counter_ids = unified["CounterIds"].get("Items") or []
            out.append(_ok(Id=c.id))
        except ItemError as exc:
            out.append({"Errors": [exc.item]})
    return {"UpdateResults": out}


def _state_change(action: str):
    key = f"{action.capitalize()}Results"

    def run(account: Account, params: dict) -> dict:
        out = []
        for cid in _ids(params):
            c = account.campaigns.get(cid)
            if c is None:
                out.append(_err(8800, "Объект не найден", "Кампания не найдена"))
                continue
            _, status, _ = account.campaign_status(c)
            if action == "suspend":
                if status == "DRAFT":
                    out.append(
                        _err(
                            8300,
                            "Неверный статус у объекта",
                            "Кампания является черновиком и не может быть остановлена",
                        )
                    )  # noqa: E501
                    continue
                c.suspended = True
            elif action == "resume":
                if c.archived:
                    out.append(_err(8300, "Неверный статус у объекта", "Кампания в архиве"))
                    continue
                c.suspended = False
            elif action == "archive":
                if not (c.suspended or account.now.date() > c.end or status == "DRAFT"):
                    out.append(
                        _err(8300, "Неверный статус у объекта", "Архивировать можно только остановленную кампанию")
                    )  # noqa: E501
                    continue
                c.archived = True
            elif action == "delete":
                if c.ever_shown or status not in ("DRAFT", "MODERATION", "REJECTED"):
                    out.append(_err(8301, "Невозможно удалить объект", "У кампании были показы"))
                    continue
                for g in [g for g in account.groups.values() if g.campaign_id == cid]:
                    _drop_group(account, g.id)
                del account.campaigns[cid]
            out.append(_ok(Id=cid))
        return {key: out}

    return run


def _drop_group(account: Account, group_id: int) -> None:
    account.groups.pop(group_id, None)
    for k in [k for k, v in account.keywords.items() if v.ad_group_id == group_id]:
        del account.keywords[k]
    for a in [a for a, v in account.ads.items() if v.ad_group_id == group_id]:
        del account.ads[a]


# --- groups, phrases, ads, extensions -------------------------------------------------------------------------


def adgroups_add(account: Account, params: dict) -> dict:
    out = []
    for item in params.get("AdGroups", []):
        cid = int(item.get("CampaignId", 0))
        if cid not in account.campaigns:
            out.append(_err(8800, "Объект не найден", "Кампания не найдена"))
            continue
        if not item.get("RegionIds"):
            out.append(_err(5005, "Поле задано неверно", "Не задан регион показа"))
            continue
        g = AdGroup(account.new_id(), cid, item.get("Name", ""), list(item["RegionIds"]))
        account.groups[g.id] = g
        out.append(_ok(Id=g.id))
    return {"AddResults": out}


def adgroups_get(account: Account, params: dict) -> dict:
    crit = params.get("SelectionCriteria") or {}
    ids, cids = set(crit.get("Ids") or []), set(crit.get("CampaignIds") or [])
    found = [g for g in account.groups.values() if (not ids or g.id in ids) and (not cids or g.campaign_id in cids)]
    fields = params.get("FieldNames") or ["Id"]

    def full(g: AdGroup) -> dict:
        return {"Id": g.id, "Name": g.name, "CampaignId": g.campaign_id, "RegionIds": g.regions, "Status": "ACCEPTED"}

    return {"AdGroups": [{k: v for k, v in full(g).items() if k in fields} for g in found]} if found else {}


def adgroups_update(account: Account, params: dict) -> dict:
    out = []
    for item in params.get("AdGroups", []):
        g = account.groups.get(int(item.get("Id", 0)))
        if g is None:
            out.append(_err(8800, "Объект не найден", "Группа не найдена"))
            continue
        if "RegionIds" in item:
            g.regions = list(item["RegionIds"])
        if "Name" in item:
            g.name = item["Name"]
        out.append(_ok(Id=g.id))
    return {"UpdateResults": out}


def keywords_add(account: Account, params: dict) -> dict:
    out = []
    today = account.now.date()
    for item in params.get("Keywords", []):
        gid = int(item.get("AdGroupId", 0))
        if gid not in account.groups:
            out.append(_err(8800, "Объект не найден", "Группа не найдена"))
            continue
        text = item.get("Keyword", "").strip()
        existing = account.group_keywords(gid)
        same = next((k for k in existing if k.text.lower() == text.lower()), None)
        if same:  # Direct keeps the old one and says so
            out.append(
                {
                    "Id": same.id,
                    "Warnings": [{"Code": 10140, "Message": "Ключевая фраза уже существует", "Details": text}],
                    "Errors": [],
                }
            )  # noqa: E501
            continue
        if len(existing) >= KEYWORDS_PER_GROUP:
            out.append(_err(7001, "Превышен лимит", "Не больше 200 фраз в группе"))
            continue
        if text != "---autotargeting" and (len(text.split()) > 7 or len(text) > 4096):
            out.append(_err(5001, "Превышена длина", "Не больше 7 слов в ключевой фразе"))
            continue
        auto = item.get("AutotargetingSettings") if text == "---autotargeting" else None
        k = KeywordItem(account.new_id(), gid, text, auto or ({} if text == "---autotargeting" else None))
        k.parsed = Keyword(text) if k.autotargeting is None else None
        account.keywords[k.id] = k
        cid = account.groups[gid].campaign_id
        c = account.campaigns[cid]
        c.new_keywords[today] = c.new_keywords.get(today, 0) + 1
        if c.ever_shown and c.new_keywords[today] > account.scenario.strategy.relearn_keywords:
            c.learning_until = None  # too much new at once: the strategy starts learning again
        warnings = []
        if auto is not None:
            warnings = [
                {
                    "Code": 10165,
                    "Message": "Параметр не будет применен",
                    "Details": AUTOBUDGET_WARNING,
                }
            ]
        out.append({"Id": k.id, **({"Warnings": warnings} if warnings else {}), "Errors": []})
    return {"AddResults": out}


def keywords_get(account: Account, params: dict) -> dict:
    crit = params.get("SelectionCriteria") or {}
    ids, gids = set(crit.get("Ids") or []), set(crit.get("AdGroupIds") or [])
    found = [k for k in account.keywords.values() if (not ids or k.id in ids) and (not gids or k.ad_group_id in gids)]
    fields = params.get("FieldNames") or ["Id"]
    full = lambda k: {"Id": k.id, "AdGroupId": k.ad_group_id, "Keyword": k.text, "State": k.state, "Status": "ACCEPTED"}  # noqa: E731,E501
    return {"Keywords": [{f: v for f, v in full(k).items() if f in fields} for k in found]} if found else {}


def _check_ad(body: dict) -> None:
    titles, texts = body.get("Titles") or [], body.get("Texts") or []
    if not titles or not texts or not body.get("Href"):
        raise ItemError(5000, "Не указан обязательный параметр", "Нужны заголовки, тексты и ссылка")
    for t in titles:
        if len(t) > TITLE_MAX:
            raise ItemError(5001, "Превышена длина", f"Заголовок длиннее {TITLE_MAX} символов: {t}")
    for t in texts:
        if len(t) > TEXT_MAX:
            raise ItemError(5001, "Превышена длина", f"Текст длиннее {TEXT_MAX} символов: {t}")


def ads_add(account: Account, params: dict) -> dict:
    out = []
    for item in params.get("Ads", []):
        gid = int(item.get("AdGroupId", 0))
        g = account.groups.get(gid)
        if g is None:
            out.append(_err(8800, "Объект не найден", "Группа не найдена"))
            continue
        body = item.get("ResponsiveAd") or item.get("TextAd") or {}
        try:
            _check_ad(body)
            for h in body.get("AdImageHashes") or []:
                if h not in account.images:
                    raise ItemError(8800, "Объект не найден", f"Изображение {h} не найдено")
        except ItemError as exc:
            out.append({"Errors": [exc.item]})
            continue
        ad = Ad(account.new_id(), gid, g.campaign_id, body)
        account.ads[ad.id] = ad
        out.append(_ok(Id=ad.id))
    return {"AddResults": out}


def ads_get(account: Account, params: dict) -> dict:
    crit = params.get("SelectionCriteria") or {}
    ids, gids = set(crit.get("Ids") or []), set(crit.get("AdGroupIds") or [])
    found = [a for a in account.ads.values() if (not ids or a.id in ids) and (not gids or a.ad_group_id in gids)]
    fields = params.get("FieldNames") or ["Id"]

    def full(a: Ad) -> dict:
        state = "ON" if a.served_version and account.campaigns[a.campaign_id].suspended is False else "OFF"
        if account.campaigns[a.campaign_id].suspended or a.suspended:
            state = "SUSPENDED"
        return {"Id": a.id, "AdGroupId": a.ad_group_id, "CampaignId": a.campaign_id, "Status": a.status,
                "State": state, "StatusClarification": a.clarification, "Type": "TEXT_AD"}  # fmt: skip

    return {"Ads": [{f: v for f, v in full(a).items() if f in fields} for a in found]} if found else {}


def _ads_state(suspend: bool):
    def handler(account: Account, params: dict) -> dict:
        out = []
        for ad_id in (params.get("SelectionCriteria") or {}).get("Ids") or []:
            ad = account.ads.get(int(ad_id))
            if ad is None:
                out.append(_err(8800, "Объект не найден", "Объявление не найдено"))
                continue
            ad.suspended = suspend
            out.append(_ok(Id=ad.id))
        return {("SuspendResults" if suspend else "ResumeResults"): out}

    return handler


def ads_update(account: Account, params: dict) -> dict:
    out = []
    for item in params.get("Ads", []):
        ad = account.ads.get(int(item.get("Id", 0)))
        if ad is None:
            out.append(_err(8800, "Объект не найден", "Объявление не найдено"))
            continue
        body = {**ad.body, **(item.get("ResponsiveAd") or {})}
        try:
            _check_ad(body)
        except ItemError as exc:
            out.append({"Errors": [exc.item]})
            continue
        ad.body = body
        if ad.status in ("ACCEPTED", "REJECTED", "MODERATION"):  # the old version keeps running meanwhile
            ad.status, ad.clarification = "MODERATION", "Идёт модерация новой версии."
            ad.decide_at = account.now + _moderation_lag(account)
        out.append(_ok(Id=ad.id))
    return {"UpdateResults": out}


def _moderation_lag(account: Account):
    from datetime import timedelta

    low, high = account.scenario.delays.moderation_hours
    return timedelta(hours=min(high, low + account.rng.expovariate(1 / max((high - low) / 3, 0.01))))


def ads_moderate(account: Account, params: dict) -> dict:
    out = []
    for ad_id in _ids(params):
        ad = account.ads.get(ad_id)
        if ad is None:
            out.append(_err(8800, "Объект не найден", "Объявление не найдено"))
            continue
        if ad.status != "DRAFT":
            out.append(_err(8300, "Неверный статус у объекта", "Объявление уже отправлено на модерацию"))
            continue
        ad.status, ad.clarification = "MODERATION", "Идёт модерация."
        ad.decide_at = account.now + _moderation_lag(account)
        out.append(_ok(Id=ad_id))
    return {"ModerateResults": out}


def sitelinks_add(account: Account, params: dict) -> dict:
    out = []
    for item in params.get("SitelinksSets", []):
        links = item.get("Sitelinks") or []
        if not links or len(links) > 8:
            out.append(_err(5005, "Поле задано неверно", "От 1 до 8 быстрых ссылок"))
            continue
        sid = account.new_id()
        account.sitelinks[sid] = item
        out.append(_ok(Id=sid))
    return {"AddResults": out}


def adextensions_add(account: Account, params: dict) -> dict:
    out = []
    for item in params.get("AdExtensions", []):
        text = (item.get("Callout") or {}).get("CalloutText", "")
        if not text or len(text) > CALLOUT_MAX:
            out.append(_err(5001, "Превышена длина", f"Уточнение длиннее {CALLOUT_MAX} символов"))
            continue
        eid = account.new_id()
        account.callouts[eid] = text
        out.append(_ok(Id=eid))
    return {"AddResults": out}


def adimages_add(account: Account, params: dict) -> dict:
    out = []
    for item in params.get("AdImages", []):
        try:
            data = base64.b64decode(item.get("ImageData", ""), validate=True)
        except ValueError:
            out.append(_err(5005, "Поле задано неверно", "Изображение не в base64"))
            continue
        h = base64.urlsafe_b64encode(hashlib.md5(data).digest()).decode()[:22]
        account.images[h] = {"Name": item.get("Name"), "Type": item.get("Type"), "size": len(data), "data": data}
        out.append(_ok(AdImageHash=h))
    return {"AddResults": out}


def clients_get(account: Account, params: dict) -> dict:
    c = account.client
    item = {"Login": c["Login"], "Currency": "RUB"}
    if c["TinInfo"]:
        item["TinInfo"] = c["TinInfo"]
    if c["Organization"]:
        item["ErirAttributes"] = {"Organization": c["Organization"]}
    return {"Clients": [item]}


def clients_update(account: Account, params: dict) -> dict:
    for item in params.get("Clients", []):
        if item.get("TinInfo"):
            account.client["TinInfo"] = item["TinInfo"]
        org = (item.get("ErirAttributes") or {}).get("Organization")
        if org:
            account.client["Organization"] = org
    return {"UpdateResults": [_ok(ClientId=1)]}


GEO = [(225, "Россия", "Country", None), (213, "Москва", "City", 1), (1, "Москва и Московская область", "Region", 225),
       (2, "Санкт-Петербург", "City", 10174), (10174, "Санкт-Петербург и Ленинградская область", "Region", 225),
       (54, "Екатеринбург", "City", 11162), (11162, "Свердловская область", "Region", 225),
       (43, "Казань", "City", 11119), (11119, "Республика Татарстан", "Region", 225),
       (35, "Краснодар", "City", 10995), (10995, "Краснодарский край", "Region", 225),
       (50, "Пермь", "City", 11108), (11108, "Пермский край", "Region", 225),
       (39, "Ростов-на-Дону", "City", 11029), (11029, "Ростовская область", "Region", 225),
       (47, "Нижний Новгород", "City", 11079), (11079, "Нижегородская область", "Region", 225)]  # fmt: skip


def dictionaries_get(account: Account, params: dict) -> dict:
    out = {}
    if "GeoRegions" in (params.get("DictionaryNames") or []):
        out["GeoRegions"] = [
            {"GeoRegionId": i, "GeoRegionName": n, "GeoRegionType": t, "ParentId": p} for i, n, t, p in GEO
        ]
    return out


SERVICES = {
    ("campaigns", "add"): campaigns_add,
    ("campaigns", "get"): campaigns_get,
    ("campaigns", "update"): campaigns_update,
    ("campaigns", "suspend"): _state_change("suspend"),
    ("campaigns", "resume"): _state_change("resume"),
    ("campaigns", "archive"): _state_change("archive"),
    ("campaigns", "delete"): _state_change("delete"),
    ("adgroups", "add"): adgroups_add,
    ("adgroups", "get"): adgroups_get,
    ("adgroups", "update"): adgroups_update,
    ("keywords", "add"): keywords_add,
    ("keywords", "get"): keywords_get,
    ("ads", "add"): ads_add,
    ("ads", "get"): ads_get,
    ("ads", "update"): ads_update,
    ("ads", "moderate"): ads_moderate,
    ("ads", "suspend"): _ads_state(True),
    ("ads", "resume"): _ads_state(False),
    ("sitelinks", "add"): sitelinks_add,
    ("adextensions", "add"): adextensions_add,
    ("adimages", "add"): adimages_add,
    ("clients", "get"): clients_get,
    ("clients", "update"): clients_update,
    ("dictionaries", "get"): dictionaries_get,
    ("businesses", "get"): lambda account, params: {},
}


# --- Live 4: balance and forecast -----------------------------------------------------------------------------


def _live4(account: Account, payload: dict) -> dict:
    method, param = payload.get("method"), payload.get("param")
    if method == "AccountManagement":
        return {"data": {"Accounts": [{"AccountID": 1, "Login": "sim-login", "Amount": round(account.balance, 2)}]}}
    if method == "CreateNewForecast":
        fid = len(account.forecasts) + 1
        account.forecasts[fid] = list((param or {}).get("Phrases") or [])
        return {"data": fid}
    if method == "GetForecastList":
        return {"data": [{"ForecastID": f, "StatusForecast": "Done"} for f in account.forecasts]}
    if method == "GetForecast":
        return {"data": _forecast(account, account.forecasts.get(int(param), []))}
    if method == "DeleteForecastReport":
        account.forecasts.pop(int(param), None)
        return {"data": 1}
    return {"error_code": 509, "error_str": "Метод недоступен", "error_detail": str(method)}


def _forecast(account: Account, phrases: list[str]) -> dict:
    from .words import lemmas

    sc = account.scenario
    rows = []
    for phrase in phrases:
        need = lemmas(phrase)
        hits = [i for i in account.universe if need and need <= lemmas(i.query)]
        shows = int(sum(i.monthly for i in hits) * sc.search.volume_scale)
        cpc = round(sum(i.cpc for i in hits) / len(hits), 2) if hits else 0
        clicks = int(shows * sc.search.ctr * 0.5)
        rows.append(
            {
                "Phrase": phrase,
                "Shows": shows,
                "Clicks": clicks,
                "PremiumClicks": int(shows * sc.search.ctr),
                "Min": cpc,
                "Max": round(cpc * 1.1, 2),
                "PremiumMin": round(cpc * 1.6, 2),
                "Currency": "RUB",
            }
        )
    common = {
        "Shows": sum(r["Shows"] for r in rows),
        "Clicks": sum(r["Clicks"] for r in rows),
        "PremiumClicks": sum(r["PremiumClicks"] for r in rows),
        "Min": round(sum(r["Clicks"] * r["Min"] for r in rows), 2),
        "Max": round(sum(r["Clicks"] * r["Max"] for r in rows), 2),
        "PremiumMin": round(sum(r["PremiumClicks"] * r["PremiumMin"] for r in rows), 2),
    }
    return {"Common": common, "Phrases": rows}


# --- /sim controls --------------------------------------------------------------------------------------------


def _sim(account: Account, method: str, path: str, payload: dict) -> tuple[int, dict, str]:
    from datetime import timedelta

    if path == "/sim/advance":
        to = (
            datetime.fromisoformat(payload["to"])
            if "to" in payload
            else account.now + timedelta(hours=float(payload.get("hours", 1)))
        )
        account.realtime = False
        account.advance(to)
    elif path == "/sim/truth":
        return 200, {}, json.dumps(truth(account), ensure_ascii=False)
    elif path != "/sim/state":
        return 404, {}, json.dumps({"error": "unknown"})
    return 200, {}, json.dumps(state(account), ensure_ascii=False, default=str)


def state(account: Account) -> dict:
    return {
        "now": account.now.isoformat(),
        "balance": round(account.balance, 2),
        "campaigns": [
            {
                "id": c.id,
                "name": c.name,
                "state": account.campaign_status(c),
                "limit": c.limit,
                "spent": round(c.spent, 2),
                "by_day": {d.isoformat(): round(v, 2) for d, v in sorted(c.spent_by_day.items())},
                "bid": round(c.bid, 2),
                "negatives": len(c.negatives),
                "excluded_sites": len(c.excluded_sites),
            }
            for c in account.campaigns.values()
        ],
        "ads": {a.id: a.status for a in account.ads.values()},
        "units_spent": account.units_spent,
    }


def truth(account: Account) -> dict:
    """What the service must never see: junk queries, fraud placements, every goal including unreported."""
    junk = {i.query for i in account.universe if i.junk}
    fraud = {p["name"] for p in account.placements if p["fraud"]}
    buckets = list(account.buckets.values())
    net = lambda b: b.cost - b.refund * b.refunded  # noqa: E731
    return {
        "junk_queries": sorted(junk),
        "fraud_placements": sorted(fraud),
        "conversions": sum(len(b.conversions) for b in buckets),
        "junk_cost": round(sum(b.cost for b in buckets if b.network == "SEARCH" and b.key in junk), 2),
        "fraud_cost": round(sum(net(b) for b in buckets if b.network == "AD_NETWORK" and b.key in fraud), 2),
        "cost": round(sum(net(b) for b in buckets), 2),
    }


__all__ = ["handle", "state", "truth", "MSK"]
