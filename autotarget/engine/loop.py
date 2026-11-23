"""Daily loop after launch — cheap, safe decisions that do not reset the strategy's learning:
- search queries Direct actually showed ads for → the same judge as before launch → junk words become negatives,
  good queries that brought clicks become phrases of their group (a few per day);
- network placements (sites, apps) that spent money without a single request → excluded.

Decisions are pure functions over report rows; applying them is the executor's job.
"""

from collections import defaultdict
from dataclasses import dataclass, field
from decimal import Decimal

from autotarget.pipeline import semantics
from autotarget.pipeline.semantics import Candidate, Judged

MAX_NEW_KEYWORDS_PER_GROUP = 10  # per day: more would shake the strategy's learning
MIN_PLACEMENT_COST = Decimal(100)  # rubles without a request before a site is excluded
MAX_EXCLUDED_SITES = 1000  # Direct limit


@dataclass
class QueryRow:
    query: str
    ad_group_id: int
    clicks: int
    cost: Decimal
    conversions: int


@dataclass
class Decisions:
    negatives: list[str] = field(default_factory=list)
    negatives_examples: list[str] = field(default_factory=list)
    negatives_details: dict[str, tuple[str, list[str]]] = field(default_factory=dict)  # word → (category, examples)
    negatives_cost: Decimal = Decimal(0)
    keywords: dict[int, list[str]] = field(default_factory=dict)  # ad group id → new phrases
    sites: list[str] = field(default_factory=list)
    sites_cost: Decimal = Decimal(0)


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
    judged: list[tuple[QueryRow, Judged]], kept_phrases: list[str], existing_negatives: set[str], decisions: Decisions
) -> None:
    """Negatives from junk queries (protected against forms of kept phrases); good queries with clicks become
    phrases of the group that showed them."""
    kept = [Judged(p, 1, "relevant", "kept") for p in kept_phrases] + [j for _, j in judged if j.label != "irrelevant"]
    junk = [j for _, j in judged if j.label == "irrelevant"]
    weighted = [Judged(j.phrase, max(row.clicks, 1), j.label, j.service) for row, j in judged if j in junk]
    # weight = paid clicks this week; one junk query that already cost money is enough to exclude its word
    words = semantics.negative_words(kept + weighted, limit=50, min_count=1, min_phrases=1)
    decisions.negatives = [w for w in words if w not in existing_negatives]
    blocked = set(decisions.negatives)
    decisions.negatives_examples = [j.phrase for j in junk if semantics.words_of(j.phrase) & blocked][:5]
    decisions.negatives_details = semantics.explain_negatives(decisions.negatives, junk)
    decisions.negatives_cost = sum((row.cost for row, j in judged if j in junk), Decimal(0))

    by_group: dict[int, list[str]] = defaultdict(list)
    for row, j in sorted(judged, key=lambda pair: -pair[0].clicks):
        if j.label == "relevant" and row.clicks > 0 and len(by_group[row.ad_group_id]) < MAX_NEW_KEYWORDS_PER_GROUP:
            by_group[row.ad_group_id].append(j.phrase)
    decisions.keywords = dict(by_group)


def decide_sites(
    rows: list[dict], already_excluded: set[str], decisions: Decisions, min_cost: Decimal = MIN_PLACEMENT_COST
) -> None:
    """Network placements that spent at least `min_cost` without a request."""
    spend: dict[str, Decimal] = defaultdict(Decimal)
    requests: dict[str, int] = defaultdict(int)
    for r in rows:
        spend[r["placement"]] += r["cost"]
        requests[r["placement"]] += r["conversions"]
    wasteful = sorted(
        (p for p, cost in spend.items() if cost >= min_cost and requests[p] == 0 and p and p not in already_excluded),
        key=lambda p: -spend[p],
    )
    room = MAX_EXCLUDED_SITES - len(already_excluded)
    decisions.sites = wasteful[: max(room, 0)]
    decisions.sites_cost = sum((spend[p] for p in decisions.sites), Decimal(0))
