"""The market, one 10-minute tick at a time: demand, matching, the auction, the autostrategy's pacing, the network.

A model, not Yandex: shapes and limits follow Direct's documentation and our live campaigns, the numbers are
scenario parameters (docs/SIMULATOR.md).
"""

import math
import random
import re
import zlib
from bisect import insort
from datetime import date, datetime, timedelta

from . import quality, words
from .account import TICK, Account, Campaign
from .scenario import HOURS, WEEKDAYS, Scenario

HOUR_SUM = sum(HOURS)
TICKS_PER_HOUR = 6

GOOD_SITES = ["news", "weather", "recipes", "auto", "sport", "kino", "travel", "health", "home", "finance", "tech"]
FRAUD_APPS = ["puzzle", "match3", "runner", "slots", "bubble", "farm", "merge", "idle", "racing", "solitaire"]


def placements(scenario: Scenario, rng: random.Random) -> list[dict]:
    """Network inventory: Zipf-weighted sites and apps; a share of them are fraud (clicks, never a request)."""
    n = scenario.network.placements
    fraud = set(rng.sample(range(n), k=int(n * scenario.network.fraud_share)))
    out = []
    for i in range(n):
        is_fraud = i in fraud
        ctr = scenario.network.ctr_good
        if is_fraud:
            low, high = _ctr_range(scenario.network.ctr_fraud)
            ctr = math.exp(rng.uniform(math.log(low), math.log(high)))
            if rng.random() < scenario.network.exchange_share:
                name = f"dsp-{rng.choice(FRAUD_APPS)}{i}.yandex.ru"
            else:
                name = f"com.{rng.choice(FRAUD_APPS)}.{rng.choice(FRAUD_APPS)}{i}"
        elif i % 3 == 0:
            name = f"ru.{rng.choice(GOOD_SITES)}.app{i}"
        else:
            name = f"{rng.choice(GOOD_SITES)}-{i}.ru"
        weight = 1 / (i + 1) ** 1.05 * (scenario.network.fraud_weight if is_fraud else 1)
        out.append({"name": name, "fraud": is_fraud, "weight": weight, "ctr": ctr})
    total = sum(p["weight"] for p in out)
    for p in out:
        p["weight"] /= total
    return out


def _ctr_range(value) -> tuple[float, float]:
    """A fraud CTR as a range; an old scenario's single number keeps its value."""
    return (value, value) if isinstance(value, int | float) else (value[0], value[1])


def poisson(rng: random.Random, lam: float) -> int:
    if lam <= 0:
        return 0
    if lam > 30:
        return max(0, round(rng.gauss(lam, math.sqrt(lam))))
    threshold, k, p = math.exp(-lam), 0, 1.0
    while True:
        p *= rng.random()
        if p <= threshold:
            return k
        k += 1


def binomial(rng: random.Random, n: int, p: float) -> int:
    if n <= 0 or p <= 0:
        return 0
    if p >= 1:
        return n
    if n > 50:
        return max(0, min(n, round(rng.gauss(n * p, math.sqrt(n * p * (1 - p))))))
    return sum(1 for _ in range(n) if rng.random() < p)


def win_rate(bid: float) -> float:
    """Share of auctions won at a bid factor (1 = competitors' level)."""
    return min(0.95, 0.9 * bid / (bid + 0.6))


# --- moderation -----------------------------------------------------------------------------------------------

SUPERLATIVE = re.compile(r"\b(лучш\w*|самы[йея]\w*|№\s?1|номер один|идеальн\w*|гарантированн\w* результат)\b", re.I)


def moderation_verdict(body: dict, rng: random.Random, reject_rate: float) -> str:
    """'' — accepted; otherwise the reason Direct would give. The rules are the common ones of the law on
    advertising: superlatives without proof, shouting."""
    text = " ".join([*body.get("Titles", []), *body.get("Texts", [])])
    if SUPERLATIVE.search(text):
        return "Превосходная степень без подтверждения (ст. 5 ФЗ «О рекламе»)."
    if "!!" in text or re.search(r"\b[А-ЯЁA-Z]{5,}\b", text):
        return "Нарушены правила оформления текста."
    if rng.random() < reject_rate:
        return "Нарушены требования к рекламе (подробности — в кабинете)."
    return ""


# --- the tick -------------------------------------------------------------------------------------------------


def tick(account: Account, at: datetime) -> None:
    for campaign in account.campaigns.values():
        serve_campaign(account, campaign, at)


def _period_days(c: Campaign, today: date) -> int:
    return max((c.end - today).days + 1, 1)


def _elapsed_share(hour: int, minute: int) -> float:
    done = sum(HOURS[:hour]) + HOURS[hour] * minute / 60
    return done / HOUR_SUM


def serve_campaign(account: Account, c: Campaign, at: datetime) -> None:
    state, _, _ = account.campaign_status(c)
    today = at.date()
    if state != "ON" or not (c.start <= today <= c.end) or account.balance <= 0:
        return
    if c.schedule and c.schedule[at.weekday()][at.hour] == 0:
        return
    s = account.scenario.strategy
    if today not in c.day_target:  # the autostrategy spreads what is left over what is left of the period
        c.day_target[today] = max(c.limit - c.spent, 0) / _period_days(c, today)
    target = c.day_target[today]
    spent_today = c.spent_by_day.get(today, 0.0)
    cap = min(target * s.daily_overspend, c.limit - c.spent, account.balance)
    if cap <= 0.01 or spent_today >= cap:
        return
    # pacing: bid follows how far the day's spend is from the share of the day's demand already gone
    planned = target * _elapsed_share(at.hour, at.minute)
    ratio = (planned + 1) / (spent_today + 1)
    c.bid = min(3.0, max(0.2, c.bid * min(1.2, max(0.85, ratio**0.25))))
    c.net_bid = min(3.0, max(0.2, c.net_bid * min(1.2, max(0.85, ratio**0.25))))
    learning = c.learning_until is None or at < c.learning_until
    if c.learning_until is None:
        c.learning_until = at + timedelta(days=s.learning_days)
    budget_left = cap - spent_today
    spent = _search(account, c, at, learning, budget_left)
    if c.network.get("BiddingStrategyType") != "SERVING_OFF":
        spent += _network(account, c, at, learning, budget_left - spent)
    if spent:
        c.ever_shown = True
        c.spent += spent
        c.spent_by_day[today] = spent_today + spent
        account.balance -= spent


def _groups(account: Account, c: Campaign) -> list[tuple[int, list]]:
    out = []
    for g in account.groups.values():
        if g.campaign_id == c.id and account.serving_ads(g.id):
            out.append((g.id, account.group_keywords(g.id)))
    return out


def _match(account: Account, c: Campaign, query: str, groups) -> tuple[int, str, str] | None:
    """(group, criterion, type) Direct would show for the query, or None. Cached until the next write."""
    key = ("match", c.id, query)
    if key not in account.cache:
        account.cache[key] = _match_uncached(account, c, query, groups)
    return account.cache[key]


def _match_uncached(account: Account, c: Campaign, query: str, groups) -> tuple[int, str, str] | None:
    q_words = [t.lstrip("!+") for t in words.tokens(query)]
    q_lemmas = words.lemmas(query)
    if words.blocked(c.negatives, q_lemmas):
        return None
    best = None
    for group_id, kws in groups:
        for k in kws:
            if k.autotargeting is None and k.parsed.matches(query, q_lemmas, q_words):
                score = len(k.parsed.need)
                if best is None or score > best[0]:
                    best = (score, group_id, k.text, "KEYWORD")
    if best:
        return best[1:]
    # autotargeting: related queries that share a word with the group's phrases, a stable share of them
    share = account.scenario.search.autotargeting_share
    if (zlib.crc32(query.encode()) % 1000) / 1000 >= share:
        return None
    for group_id, kws in groups:
        if any(k.autotargeting for k in kws):
            phrase_lemmas = set().union(*(k.parsed.need for k in kws if k.autotargeting is None))
            if phrase_lemmas & q_lemmas:
                return group_id, "---autotargeting", "AUTOTARGETING"
    return None


def _title_match(account: Account, group_id: int, query: str) -> bool:
    key = ("title", group_id, query)
    if key not in account.cache:
        account.cache[key] = _title_match_uncached(account, group_id, query)
    return account.cache[key]


def _title_match_uncached(account: Account, group_id: int, query: str) -> bool:
    q = words.lemmas(query)
    for ad in account.serving_ads(group_id):
        for title in ad.served_version.get("Titles", []):
            if q and len(q & words.lemmas(title)) >= max(1, len(q) - 1):
                return True
    return False


def _search(account: Account, c: Campaign, at: datetime, learning: bool, budget: float) -> float:
    sc = account.scenario
    rng = account.market_rng
    groups = account.cache.get(("groups", c.id))
    if groups is None:
        groups = account.cache[("groups", c.id)] = _groups(account, c)
    if not groups or budget <= 0:
        return 0.0
    per_tick = HOURS[at.hour] / HOUR_SUM / TICKS_PER_HOUR * WEEKDAYS[at.weekday()]
    goal = c.search.get("BiddingStrategyType") == "WB_MAXIMUM_CONVERSION_RATE"
    spent = 0.0
    hour = at.replace(minute=0, second=0, microsecond=0)
    # all searches of the tick drawn over the whole universe before matching: what people search for does not
    # depend on our negatives, so variants of a backtest see the same demand
    universe, cumulative, total = account.demand()
    reach = max(c.bid, 1.0) ** sc.search.reach_elasticity
    searches_total = poisson(rng, total * sc.search.volume_scale * reach / 30.4 * per_tick)
    if not searches_total:
        return 0.0
    counts: dict[int, int] = {}
    for i in rng.choices(range(len(universe)), cum_weights=cumulative, k=searches_total):
        counts[i] = counts.get(i, 0) + 1
    picked = list(counts.items())
    rng.shuffle(picked)  # the budget runs out on random queries, not always the same last ones
    for index, searches in picked:
        if spent >= budget:
            break
        intent = universe[index]
        matched = _match(account, c, intent.query, groups)
        if matched is None:
            continue
        group_id, criterion, ctype = matched
        win = win_rate(c.bid)
        if goal and not learning and intent.junk:
            win *= 0.6  # a conversion strategy learns to bid junk down, never to zero
        impressions = binomial(rng, searches, win)
        if not impressions:
            continue
        ctr = sc.search.ctr * (0.6 + 0.4 * min(c.bid, 2) / 2)
        if _title_match(account, group_id, intent.query):
            ctr *= sc.search.relevance_boost
        ctr *= quality.search_ctr(account, group_id) * quality.text_match(account, group_id, intent.query)
        if learning:
            ctr *= rng.uniform(0.7, 1.1)
        clicks = binomial(rng, impressions, min(ctr, 0.5))
        cpc = intent.cpc * min(c.bid, 2.0) * rng.uniform(0.55, 0.9) * (sc.strategy.learning_cpc if learning else 1)
        if ctype == "AUTOTARGETING":  # Yandex's own wider queries: dearer than our phrases
            cpc *= sc.search.autotargeting_cpc
        if clicks and spent + clicks * cpc > budget:
            clicks = int((budget - spent) // cpc)
        b = account.bucket(hour, c.id, group_id, "SEARCH", intent.query, criterion, ctype)
        b.impressions += impressions
        if clicks:
            cost = round(clicks * cpc, 2)
            b.clicks += clicks
            b.cost += cost
            spent += cost
            cr = 0 if intent.junk else min(intent.cr * quality.landing_cr(account, group_id), 1.0)
            b.expected += clicks * cr
            for _ in range(binomial(rng, clicks, cr)):
                insort(b.conversions, at + timedelta(hours=_lag(rng, sc.delays.conversion_hours)))
    return spent


def _network(account: Account, c: Campaign, at: datetime, learning: bool, budget: float) -> float:
    sc = account.scenario.network
    rng = account.market_rng
    groups = [g for g, _ in _groups(account, c)]
    if not groups or budget <= 0:
        return 0.0
    shows = sc.daily_impressions * max(c.net_bid, 1.0) ** sc.inventory_elasticity  # a higher bid, more inventory
    hour_share = sc.night_share / 24 + (1 - sc.night_share) * HOURS[at.hour] / HOUR_SUM
    potential = shows * hour_share / TICKS_PER_HOUR * WEEKDAYS[at.weekday()]
    excluded = set(c.excluded_sites)
    hour = at.replace(minute=0, second=0, microsecond=0)
    spent = 0.0
    win = win_rate(c.net_bid)
    for p in account.placements:
        if spent >= budget:
            break
        if p["name"] in excluded:
            continue
        impressions = poisson(rng, potential * p["weight"] * win)
        if not impressions:
            continue
        group_id = groups[rng.randrange(len(groups))]
        ctr = min(p.get("ctr", sc.ctr_good) * quality.network_ctr(account, group_id), 0.5)
        clicks = binomial(rng, impressions, ctr)
        cpc = sc.cpc * min(c.net_bid, sc.cpc_bid_cap) * rng.uniform(0.6, 1.4) * (1.15 if learning else 1)
        if clicks and spent + clicks * cpc > budget:
            clicks = int((budget - spent) // cpc)
        b = account.bucket(hour, c.id, group_id, "AD_NETWORK", p["name"], "---autotargeting", "AUTOTARGETING")
        b.impressions += impressions
        if clicks:
            cost = round(clicks * cpc, 2)
            b.clicks += clicks
            b.cost += cost
            spent += cost
            cr = min(sc.cr_good * quality.landing_cr(account, group_id), 1.0)
            b.expected += 0 if p["fraud"] else clicks * cr
            if p["fraud"]:
                invalid = binomial(rng, clicks, sc.invalid_clicks)
                if invalid:
                    b.refund += round(invalid * cpc, 2)
                    b.refund_at = at + timedelta(hours=rng.uniform(12, 36))
            else:
                for _ in range(binomial(rng, clicks, cr)):
                    insort(b.conversions, at + timedelta(hours=_lag(rng, account.scenario.delays.conversion_hours)))
    return spent


def _lag(rng: random.Random, bounds: tuple) -> float:
    """Hours from the click to its goal: inverse of the knots' CDF, log-linear between knots."""
    if not isinstance(bounds[0], (list, tuple)):
        low, high = bounds
        return min(high, low + rng.expovariate(1 / max((high - low) / 4, 0.01)))
    u = rng.random()
    for (h0, p0), (h1, p1) in zip(bounds, bounds[1:], strict=False):
        if u <= p1:
            share = (u - p0) / (p1 - p0) if p1 > p0 else 1.0
            return math.exp(math.log(h0) + share * (math.log(h1) - math.log(h0)))
    return bounds[-1][0]


def apply_refunds(account: Account) -> None:
    """Invalid clicks written off: the money goes back to the account and to the period budget."""
    for b in account.buckets.values():
        if b.refund and not b.refunded and b.refund_at and b.refund_at <= account.now:
            b.refunded = True
            account.balance += b.refund
            c = account.campaigns.get(b.campaign_id)
            if c:
                c.spent = max(c.spent - b.refund, 0)


__all__ = ["TICK", "placements", "tick", "moderation_verdict", "apply_refunds"]
