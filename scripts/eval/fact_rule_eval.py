"""Would a code rule catch v5's distorted facts? Free: over the blind-graded v5 held-out ads (round 4).

Rule: every number in an ad line must come with the same word before it as in one of the task's facts
(«от 14 дней» may not become «за 14 дней», «15%» must keep its «скидка»/«−»), else the line is flagged.
Compares flagged ads with the graders' «true» = 0 (an invented or distorted fact).
"""

import re
import sys
from collections import defaultdict

from common import DATA, RUNS, businesses, load
from variants import ads_v4

WORD_NUM = re.compile(r"([А-Яа-яЁёA-Za-z−-]*)\s*(\d[\d\s]*)")


def pairs(text: str) -> set[tuple[str, str]]:
    out = set()
    for word, num in WORD_NUM.findall(text.replace(" ", " ")):
        out.add((word.lower()[:4], re.sub(r"\s", "", num)))
    return out


def flagged(ad: dict, facts: list[str]) -> list[str]:
    allowed = set().union(*(pairs(f) for f in facts)) if facts else set()
    numbers = {n for _, n in allowed}
    bad = []
    for line in ad["titles"] + ad["texts"]:
        for word, num in pairs(line):
            if num in numbers and (word, num) not in allowed and word not in ("", "в", "на", "и", "с"):
                bad.append(f"{line} [{word} {num}]")
            elif num not in numbers:
                bad.append(f"{line} [{num} нет в фактах]")
    return bad


profiles = {b["id"]: b["profile"] for b in businesses()}
tasks = {t["task"]: t for t in load(DATA / "ads_tasks_heldout.json")}
ads = {a["task"]: a for a in load(RUNS / "ads_v5_ho" / "ads.json")}
folder = DATA / "ads_grading" / "round4_heldout"
key = load(folder / "key.json")
truth = defaultdict(list)
for path in folder.glob("grades_*.json"):
    for aid, g in load(path).items():
        if key[aid]["run"] == "ads_v5_ho":
            truth[key[aid]["task"]].append((g["true"], g["note"]))
tp = fp = fn = 0
for task, grades in truth.items():
    t = tasks[task]
    bad = flagged(ads[task], ads_v4.facts(t, profiles[t["business"]]))
    wrong = any(v == 0 for v, _ in grades)
    tp += bool(bad) and wrong
    fp += bool(bad) and not wrong
    fn += (not bad) and wrong
    if bad or wrong:
        notes = [n for v, n in grades if v == 0][:1]
        print(f"{'FLAG' if bad else '    '} {'WRONG' if wrong else 'ok   '} {task[:30]:30} {bad[:1]} | {notes}")
print(f"\ncaught {tp} of {tp + fn} distorted ads, false alarms {fp}", file=sys.stderr)
