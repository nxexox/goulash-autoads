"""Reports API: offline mode (201 → poll → 200), TSV, the account's time zone, only data that has «arrived».

A click shows up 1–4 hours after it happened, a goal when Metrika gets it, invalid clicks are written off a day
later — so today's numbers are always partial and yesterday's still move, as in Direct.
"""

import json
from bisect import bisect_right
from collections import defaultdict
from datetime import date, timedelta

from .account import Account

DIMENSIONS = ("Date", "CampaignId", "CampaignName", "AdGroupId", "AdGroupName", "AdNetworkType", "Placement",
              "Query", "Criterion", "CriterionType")  # fmt: skip
METRICS = ("Impressions", "Clicks", "Cost", "Ctr", "AvgCpc", "Conversions")
SEARCH_ONLY = {"Query"}


def _error(status: int, code: int, text: str, detail: str) -> tuple[int, dict, str]:
    body = {"error": {"error_code": code, "error_string": text, "error_detail": detail}}
    return status, {}, json.dumps(body, ensure_ascii=False)


def _period(account: Account, params: dict) -> tuple[date, date]:
    today = account.now.date()
    kind = params.get("DateRangeType", "CUSTOM_DATE")
    crit = params.get("SelectionCriteria") or {}
    if kind == "CUSTOM_DATE":
        return date.fromisoformat(crit["DateFrom"]), date.fromisoformat(crit["DateTo"])
    if kind == "TODAY":
        return today, today
    if kind == "YESTERDAY":
        return today - timedelta(days=1), today - timedelta(days=1)
    days = {"LAST_3_DAYS": 3, "LAST_5_DAYS": 5, "LAST_7_DAYS": 7, "LAST_14_DAYS": 14, "LAST_30_DAYS": 30}.get(kind)
    if days:  # Direct's «last N days» do not include today
        return today - timedelta(days=days), today - timedelta(days=1)
    raise ValueError(kind)


def handle(account: Account, headers: dict, payload: dict) -> tuple[int, dict, str]:
    params = payload.get("params") or {}
    name = params.get("ReportName")
    fields = params.get("FieldNames") or []
    kind = params.get("ReportType", "CUSTOM_REPORT")
    if not name or not fields:
        return _error(400, 8000, "Неверный запрос", "Нужны ReportName и FieldNames")
    unknown = [f for f in fields if f not in DIMENSIONS + METRICS]
    if unknown:
        return _error(400, 4000, "Неверное поле", ", ".join(unknown))
    if SEARCH_ONLY & set(fields) and kind != "SEARCH_QUERY_PERFORMANCE_REPORT":
        return _error(400, 4000, "Неверное поле", "Query есть только в SEARCH_QUERY_PERFORMANCE_REPORT")
    try:
        start, end = _period(account, params)
    except (ValueError, KeyError) as exc:
        return _error(400, 4000, "Неверный период", str(exc))
    polls = account.reports.setdefault(name, account.scenario.delays.report_polls)
    if polls > 0:
        account.reports[name] = polls - 1
        return 201, {"retryIn": "1", "reportsInQueue": "1"}, ""
    rows = build(account, params, fields, kind, start, end)
    lower = {k.lower(): v for k, v in headers.items()}
    lines = []
    if lower.get("skipreportheader") != "true":
        lines.append(f'"{name} ({start.isoformat()} - {end.isoformat()})"')
    if lower.get("skipcolumnheader") != "true":
        lines.append("\t".join(_columns(fields, params)))
    lines += ["\t".join(r) for r in rows]
    if lower.get("skipreportsummary") != "true":
        lines.append(f"Total rows: {len(rows)}")
    return 200, {"Content-Type": "text/tab-separated-values"}, "\n".join(lines) + "\n"


def _columns(fields: list[str], params: dict) -> list[str]:
    goals = params.get("Goals") or []
    models = params.get("AttributionModels") or ["AUTO"]
    out = []
    for f in fields:
        if f == "Conversions" and goals:
            out += [f"Conversions_{g}_{m}" for g in goals for m in models]
        else:
            out.append(f)
    return out


def _filters(params: dict) -> list[tuple[str, str, set[str]]]:
    crit = params.get("SelectionCriteria") or {}
    return [(f["Field"], f["Operator"], {str(v) for v in f["Values"]}) for f in crit.get("Filter") or []]


def build(account: Account, params: dict, fields: list[str], kind: str, start: date, end: date) -> list[list[str]]:
    now = account.now
    dims = [f for f in fields if f in DIMENSIONS]
    filters = _filters(params)
    goals = params.get("Goals") or []
    agg: dict[tuple, list] = defaultdict(lambda: [0, 0, 0.0, 0])
    names = {c.id: c.name for c in account.campaigns.values()}
    group_names = {g.id: g.name for g in account.groups.values()}
    getters = {
        "Date": lambda b: b.hour.date().isoformat(),
        "CampaignId": lambda b: str(b.campaign_id),
        "CampaignName": lambda b: names.get(b.campaign_id, ""),
        "AdGroupId": lambda b: str(b.ad_group_id),
        "AdGroupName": lambda b: group_names.get(b.ad_group_id, ""),
        "AdNetworkType": lambda b: b.network,
        "Placement": lambda b: b.key if b.network == "AD_NETWORK" else "Яндекс",
        "Query": lambda b: b.key,
        "Criterion": lambda b: b.criterion,
        "CriterionType": lambda b: b.criterion_type,
    }
    dim_getters = [getters[d] for d in dims]
    filter_getters = [(getters.get(f, lambda b: ""), op, vals) for f, op, vals in filters]
    search_only = kind == "SEARCH_QUERY_PERFORMANCE_REPORT"
    for b in account.buckets.values():
        if b.visible_at > now or (search_only and b.network != "SEARCH"):
            continue
        day = b.hour.date()
        if not (start <= day <= end):
            continue
        passed = True
        for get, op, vals in filter_getters:
            if not _passes(get(b), op, vals):
                passed = False
                break
        if not passed:
            continue
        row = agg[tuple([get(b) for get in dim_getters])]
        row[0] += b.impressions
        row[1] += b.clicks
        row[2] += b.cost - (b.refund if b.refund_at and b.refund_at <= now else 0)
        if b.conversions:
            row[3] += bisect_right(b.conversions, now)  # kept sorted by the market
    out = []
    for key, (imps, clicks, cost, conv) in sorted(agg.items()):
        if not imps and not clicks:
            continue
        dim_values = dict(zip(dims, key, strict=True))
        line = []
        for f in fields:
            if f in DIMENSIONS:
                line.append(dim_values[f])
            elif f == "Impressions":
                line.append(str(imps))
            elif f == "Clicks":
                line.append(str(clicks))
            elif f == "Cost":
                line.append(f"{max(cost, 0):.2f}")
            elif f == "Ctr":
                line.append(f"{clicks / imps * 100:.2f}" if imps else "--")
            elif f == "AvgCpc":
                line.append(f"{cost / clicks:.2f}" if clicks else "--")
            elif f == "Conversions":
                n = len(goals or [None]) * len(params.get("AttributionModels") or ["AUTO"])
                line += [str(conv) if conv else "--"] * n  # one goal is all the service asks for
        out.append(line)
    return out


def _passes(value: str, op: str, values: set[str]) -> bool:
    if op in ("EQUALS", "IN"):
        return value in values
    if op in ("NOT_EQUALS", "NOT_IN"):
        return value not in values
    return True
