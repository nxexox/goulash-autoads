"""Daily loop after launch — cheap, safe decisions that do not reset the strategy's learning:
- search queries Direct actually showed ads for → the same judge as before launch → junk words become negatives,
  good queries that brought clicks become phrases of their group (a few per day);
- network placements (sites, apps) that spent money without a single request → excluded;
- a service whose request costs far more than the campaign's → its ads suspended,
  the strategy moves its money to the other services. Only while the budget, not demand, limits the campaign.

Decisions are pure functions over report rows; applying them is the executor's job.
"""

import math
import re
from collections import defaultdict
from dataclasses import dataclass, field
from decimal import Decimal

from autotarget.pipeline import semantics
from autotarget.pipeline.semantics import Candidate, Judged

MAX_NEW_KEYWORDS_PER_GROUP = 10  # per day: more would shake the strategy's learning
# knobs of controlled experiments (python manage.py sim_story --variant …, docs/SIMULATOR.md)
NEGATIVE_MIN_PHRASES = 1  # junk queries a word must appear in before it becomes a negative word
NEW_PHRASE_MIN_CLICKS = 1  # a good query becomes a phrase after this many clicks…
NEW_PHRASE_MIN_IMPRESSIONS = 0  # …and this many impressions
MIN_PLACEMENT_COST = Decimal(100)  # rubles without a request before a site is excluded
MAX_EXCLUDED_SITES = 1000  # Direct limit
SUSPICIOUS_CTR = 0.03  # sites run 0.5–1%; apps clicked by accident far more
SUSPICIOUS_CLICKS = 5
MAX_SUSPICIOUS_CTR = 0.06  # junk everywhere lifts the «typical» site too; the limit stops here (sendonate 27.11)
NETWORK_DAY_SHARE = 0.2  # the network spent this share of the day's budget today…
NETWORK_JUNK_SHARE = 0.5  # …more than half of it on suspicious placements, no request: the network is off
NETWORK_PAUSE_DAYS = (1, 7)  # back the next day; a repeat — a week later (a channel, not more often than weekly)
GROUP_STOPLOSS = True  # suspend a service with a far dearer request (round 3: +1%, never worse; docs/SIMULATOR.md)
GROUP_MIN_CONVERSIONS = 5  # the campaign's requests in the window before services are compared
GROUP_CPA_RATIO = 2.0  # «far dearer»: the request costs more than this × the campaign's
# the owner's priority of a service moves the bar: an important one is suspended later, a minor one sooner
PRIORITY_CPA_RATIO = {"high": 3.0, "low": 1.5}
GROUP_CONFIDENCE = 0.9  # how sure, by the Gamma-Poisson posterior, before suspending
GROUP_MIN_SERVING = 2  # never leave fewer services running
BUDGET_LIMITED_SHARE = 0.85  # spent ≥ this share of the plan to date: the budget, not demand, is the limit


@dataclass
class QueryRow:
    query: str
    ad_group_id: int
    clicks: int
    cost: Decimal
    conversions: int
    impressions: int = 0


@dataclass
class Decisions:
    negatives: list[str] = field(default_factory=list)
    negatives_examples: list[str] = field(default_factory=list)
    negatives_details: dict[str, tuple[str, list[str]]] = field(default_factory=dict)  # word → (category, examples)
    negatives_cost: Decimal = Decimal(0)
    keywords: dict[int, list[str]] = field(default_factory=dict)  # ad group id → new phrases
    sites: list[str] = field(default_factory=list)
    sites_cost: Decimal = Decimal(0)
    sites_why: dict[str, str] = field(default_factory=dict)  # site → why, in the owner's words
    checked_queries: int = 0
    junk_queries: int = 0
    junk_cost: Decimal = Decimal(0)
    checked_sites: int = 0
    paused_groups: list[int] = field(default_factory=list)
    paused_why: dict[int, dict] = field(default_factory=dict)  # group → {cost, conversions, cpa, campaign_cpa}
    network: str = ""  # "off" — the breaker tripped, "on" — the network is back after its pause


def judge_queries(
    rows: list[QueryRow], known: set[str], profile: dict, llm, model: str
) -> list[tuple[QueryRow, Judged]]:
    """Only queries not seen before go to the judge; each costs a fraction of a kopeck on Flash."""
    fresh = {}
    for row in rows:
        phrase = semantics.normalize(row.query)
        if phrase and phrase not in known and phrase not in fresh:
            fresh[phrase] = row
    if not fresh:
        return []
    candidates = [Candidate(p, r.clicks, "search_report") for p, r in fresh.items()]
    judged, _ = semantics.judge(candidates, profile, llm, model)
    return [(fresh[j.phrase], j) for j in judged]


def decide_queries(
    judged: list[tuple[QueryRow, Judged]],
    kept_phrases: list[str],
    existing_negatives: set[str],
    decisions: Decisions,
    no_new_phrases: set[int] = frozenset(),
) -> None:
    """Negatives from junk queries (protected against forms of kept phrases); good queries with clicks become
    phrases of the group that showed them."""
    kept = [Judged(p, 1, "relevant", "kept") for p in kept_phrases] + [j for _, j in judged if j.label != "irrelevant"]
    junk = [j for _, j in judged if j.label == "irrelevant"]
    weighted = [Judged(j.phrase, max(row.clicks, 1), j.label, j.service) for row, j in judged if j in junk]
    # weight = paid clicks this week; one junk query that already cost money is enough to exclude its word
    words = semantics.negative_words(kept + weighted, limit=50, min_count=1, min_phrases=NEGATIVE_MIN_PHRASES)
    decisions.negatives = [w for w in words if w not in existing_negatives]
    blocked = set(decisions.negatives)
    decisions.negatives_examples = [j.phrase for j in junk if semantics.words_of(j.phrase) & blocked][:5]
    decisions.negatives_details = semantics.explain_negatives(decisions.negatives, junk)
    decisions.negatives_cost = sum((row.cost for row, j in judged if j in junk), Decimal(0))

    by_group: dict[int, list[str]] = defaultdict(list)
    for row, j in sorted(judged, key=lambda pair: (-pair[0].clicks, -pair[0].impressions)):
        enough = row.clicks >= NEW_PHRASE_MIN_CLICKS and row.impressions >= NEW_PHRASE_MIN_IMPRESSIONS
        if (
            j.label == "relevant"
            and enough
            and row.ad_group_id not in no_new_phrases  # a minor service the owner keeps small
            and len(by_group[row.ad_group_id]) < MAX_NEW_KEYWORDS_PER_GROUP
        ):
            by_group[row.ad_group_id].append(j.phrase)
    decisions.keywords = dict(by_group)


def decide_sites(
    rows: list[dict],
    already_excluded: set[str],
    decisions: Decisions,
    min_cost: Decimal = MIN_PLACEMENT_COST,
    has_goal: bool = True,
) -> None:
    """Network placements to exclude: (a) spent at least `min_cost` without a request — only when a goal counts
    requests; (b) clicked suspiciously often without a request: CTR at least SUSPICIOUS_CTR and 3× the campaign's
    typical site. The simulator showed fraud spread over dozens of apps, none reaching 100 ₽ (docs/SIMULATOR.md)."""
    spend: dict[str, Decimal] = defaultdict(Decimal)
    requests: dict[str, int] = defaultdict(int)
    clicks: dict[str, int] = defaultdict(int)
    shows: dict[str, int] = defaultdict(int)
    for r in rows:
        spend[r["placement"]] += r["cost"]
        requests[r["placement"]] += r["conversions"]
        clicks[r["placement"]] += r.get("clicks", 0)
        shows[r["placement"]] += r.get("impressions", 0)
    rates = sorted(clicks[p] / shows[p] for p in shows if shows[p] >= 100)
    typical = rates[len(rates) // 2] if rates else 0.0
    ctr_limit = min(max(SUSPICIOUS_CTR, 3 * typical), MAX_SUSPICIOUS_CTR)

    def wasteful(p: str) -> bool:
        if not p or p in already_excluded or requests[p]:
            return False
        if has_goal and spend[p] >= min_cost:
            decisions.sites_why[p] = f"потратил {spend[p]:.0f} ₽ без единой заявки"
            return True
        if clicks[p] >= SUSPICIOUS_CLICKS and shows[p] and clicks[p] / shows[p] >= ctr_limit:
            decisions.sites_why[p] = (
                f"кликают подозрительно часто: {clicks[p] / shows[p] * 100:.0f}% показов против обычных "
                f"{typical * 100:.1f}%, заявок нет — похоже на случайные нажатия"
            )
            return True
        return False

    decisions.checked_sites = len(spend)

    chosen = sorted((p for p in spend if wasteful(p)), key=lambda p: -spend[p])
    room = MAX_EXCLUDED_SITES - len(already_excluded)
    decisions.sites = chosen[: max(room, 0)]
    decisions.sites_cost = sum((spend[p] for p in decisions.sites), Decimal(0))


APP = re.compile(r"^(com|ru|net|org|io|ai|me|app|co|air|tv)\.[\w-]+\.", re.IGNORECASE)  # com.vitastudio.mahjong


def looks_untargeted(placement: str) -> bool:
    """A mobile app (a reversed domain) or an ad exchange (dsp-*.yandex.ru): where accidental taps live.
    Sendonate 27.11.2026: 96% of the night's network money."""
    return bool(APP.match(placement)) or (placement.startswith("dsp") and placement.endswith(".yandex.ru"))


def decide_network(today: list[dict], day_budget: Decimal, has_goal: bool = True) -> dict | None:
    """The network's breaker: today it ate a fair share of the day's budget, mostly on placements clicked
    suspiciously often, and brought no request — turn it off before the night spends the rest. Sendonate 27.11.2026:
    4.5 thousand ₽ overnight, 3.4 thousand of them on mobile games. Returns why, or None."""
    spent = sum((r["cost"] for r in today), Decimal(0))
    if not spent or any(r["conversions"] for r in today) or spent < day_budget * Decimal(str(NETWORK_DAY_SHARE)):
        return None
    probe = Decisions()
    decide_sites(today, set(), probe, has_goal=False)  # the CTR rule only: which of today's placements look clicked
    flagged = set(probe.sites_why)
    if not has_goal:  # nothing counts requests: apps and exchanges are the junk we can name
        flagged |= {r["placement"] for r in today if looks_untargeted(r["placement"])}
    junk = sum((r["cost"] for r in today if r["placement"] in flagged), Decimal(0))
    if junk < spent * Decimal(str(NETWORK_JUNK_SHARE)):
        return None
    return {"spent": f"{spent:.0f}", "junk": f"{junk:.0f}", "share": f"{junk / spent * 100:.0f}"}


def _prob_rate_below(shape: int, rate: float, x: float) -> float:
    """P(λ < x) for λ ~ Gamma(shape, rate) with an integer shape: 1 − Poisson(shape − 1; rate·x) tail."""
    y = rate * x
    term, total = math.exp(-y), 0.0
    for i in range(shape):
        total += term
        term *= y / (i + 1)
    return max(0.0, 1.0 - total)


def decide_groups(
    rows: list[QueryRow],
    serving: set[int],
    budget_limited: bool,
    decisions: Decisions,
    priorities: dict[int, str] | None = None,
) -> None:
    """The service whose requests are, with `GROUP_CONFIDENCE`, more than `GROUP_CPA_RATIO` times dearer than the
    campaign's → suspended (one a day). Requests per ruble of a service ~ Gamma-Poisson with the campaign's rate
    as the prior worth one request, so a service is not judged by its first 1–2 requests or by none."""
    if not (GROUP_STOPLOSS and budget_limited) or len(serving) <= GROUP_MIN_SERVING:
        return
    cost: dict[int, float] = defaultdict(float)
    conv: dict[int, int] = defaultdict(int)
    for r in rows:
        if r.ad_group_id in serving:
            cost[r.ad_group_id] += float(r.cost)
            conv[r.ad_group_id] += r.conversions
    total_cost, total_conv = sum(cost.values()), sum(conv.values())
    if total_conv < GROUP_MIN_CONVERSIONS or not total_cost:
        return
    rate = total_conv / total_cost  # requests per ruble
    worst = None
    for g, spent in cost.items():
        ratio = PRIORITY_CPA_RATIO.get((priorities or {}).get(g, ""), GROUP_CPA_RATIO)
        p = _prob_rate_below(1 + conv[g], 1 / rate + spent, rate / ratio)
        if p >= GROUP_CONFIDENCE and (worst is None or p > worst[1]):
            worst = (g, p)
    if worst:
        g = worst[0]
        decisions.paused_groups.append(g)
        decisions.paused_why[g] = {
            "cost": round(cost[g]),
            "conversions": conv[g],
            "cpa": round(cost[g] / conv[g]) if conv[g] else None,
            "campaign_cpa": round(total_cost / total_conv),
        }
