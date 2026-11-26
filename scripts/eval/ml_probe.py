# ruff: noqa: E501 — an experiment script
"""Free probe: can small local models (CPU) judge ads the way the graders do?

Builds a dataset from every grading round (ad + profile + two blind grades) and the 30 human grades, then checks
  1. distinct — max cosine similarity between titles (embeddings) vs the «distinct» label;
  2. lang     — worst-line perplexity of a small Russian LM vs the «lang» label;
  3. true     — NLI «is this line entailed by the profile» vs the «true» label;
  4. trained  — logistic regression on embeddings + the features above, cross-validated by business,
                target «normal» (no hard defect), also scored on the human grades.
Metric: ROC AUC (0.5 = coin, 1.0 = perfect). Runs in a separate venv with torch (not a project dependency):

    $ML/bin/python scripts/eval/ml_probe.py
"""

import json
import re
import sys
from pathlib import Path

import numpy as np
import torch
from sentence_transformers import SentenceTransformer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import roc_auc_score
from sklearn.model_selection import GroupKFold
from transformers import AutoModelForCausalLM, AutoModelForSequenceClassification, AutoTokenizer

ROOT = Path(__file__).resolve().parents[2]
GRADING = ROOT / "eval" / "data" / "ads_grading"
CACHE = ROOT / "eval" / "runs" / "ml_probe"
HARD = ("lang", "match", "true", "cta", "safe")
torch.set_num_threads(8)


def flat(x) -> list[str]:
    if isinstance(x, str):
        return [x]
    if isinstance(x, dict):
        return [s for v in x.values() for s in flat(v)]
    if isinstance(x, list):
        return [s for v in x for s in flat(v)]
    return []


def dataset() -> list[dict]:
    human = {p.stem: json.loads(p.read_text()) for p in (GRADING / "human_grades").glob("*.json")}
    items, seen = [], set()
    for task in sorted(GRADING.glob("round*/task_*.json")):
        i = task.stem.split("_")[1]
        try:
            t = json.loads(task.read_text())
            ga = json.loads((task.parent / f"grades_{i}_A.json").read_text())
            gb = json.loads((task.parent / f"grades_{i}_B.json").read_text())
        except (FileNotFoundError, json.JSONDecodeError):
            continue
        for ad in t.get("ads", []):
            a, b = ga.get(ad["id"]), gb.get(ad["id"])
            if not a or not b or ad["id"] in seen or not ad.get("titles"):
                continue
            seen.add(ad["id"])
            prof = t["profiles"].get(ad["business"], {})
            facts = [
                s for k in ("activity", "services", "city", "service_area", "advantages") for s in flat(prof.get(k))
            ]
            lab = {k: int(a.get(k, 1) and b.get(k, 1)) for k in (*HARD, "distinct")}
            items.append(
                {
                    "id": ad["id"],
                    "round": task.parent.name,
                    "business": ad["business"],
                    "service": ad["service"],
                    "titles": ad["titles"],
                    "texts": ad.get("texts", []),
                    "facts": "; ".join(facts),
                    "lab": lab,
                    "normal": int(all(lab[k] for k in HARD)),
                    "human": human.get(ad["id"]),
                }
            )
    return items


def auc(y, s) -> str:
    y = np.asarray(y)
    if len(set(y)) < 2:
        return "  n/a"
    return f"{roc_auc_score(y, s):.2f}"


def main():
    CACHE.mkdir(parents=True, exist_ok=True)
    items = dataset()
    hum = [x for x in items if x["human"]]
    print(f"ads {len(items)}, with human grades {len(hum)}, businesses {len({x['business'] for x in items})}")
    for k in (*HARD, "distinct"):
        print(f"  share bad {k:8} {1 - np.mean([x['lab'][k] for x in items]):.2f}")
    print(f"  share not normal {1 - np.mean([x['normal'] for x in items]):.2f}")

    # 1. embeddings
    emb_name = sys.argv[1] if len(sys.argv) > 1 else "intfloat/multilingual-e5-small"
    emb = SentenceTransformer(emb_name, device="cpu")
    pre = "query: " if "e5" in emb_name else ""
    sim_max, ad_vec = [], []
    for x in items:
        v = emb.encode([pre + s for s in x["titles"]], normalize_embeddings=True)
        m = v @ v.T
        np.fill_diagonal(m, -1)
        sim_max.append(float(m.max()) if len(v) > 1 else 0.0)
        whole = emb.encode([pre + x["service"] + ". " + " ".join(x["titles"] + x["texts"])], normalize_embeddings=True)[
            0
        ]
        ad_vec.append(whole)
    ad_vec = np.array(ad_vec)

    # 2. LM perplexity, worst line
    lm_name = "ai-forever/rugpt3small_based_on_gpt2"
    tok = AutoTokenizer.from_pretrained(lm_name)
    lm = AutoModelForCausalLM.from_pretrained(lm_name).eval()

    @torch.no_grad()
    def loss(s: str) -> float:
        ids = tok(s, return_tensors="pt").input_ids
        return float(lm(ids, labels=ids).loss) if ids.shape[1] > 1 else 0.0

    ppl_max = [max(loss(s) for s in x["titles"] + x["texts"]) for x in items]

    # 3. NLI entailment by the profile, weakest line
    nli_name = "cointegrated/rubert-base-cased-nli-threeway"
    ntok = AutoTokenizer.from_pretrained(nli_name)
    nli = AutoModelForSequenceClassification.from_pretrained(nli_name).eval()
    ent = nli.config.label2id.get("entailment", 0)
    con = nli.config.label2id.get("contradiction", 2)

    @torch.no_grad()
    def nli_scores(premise: str, hyps: list[str]):
        enc = ntok(
            [premise] * len(hyps), hyps, truncation="only_first", max_length=512, padding=True, return_tensors="pt"
        )
        p = torch.softmax(nli(**enc).logits, -1)
        return p[:, ent].numpy(), p[:, con].numpy()

    ent_min, con_max = [], []
    for x in items:
        lines = [s for s in x["titles"] + x["texts"] if re.search(r"\w", s)]
        e, c = nli_scores(x["facts"], lines)
        ent_min.append(float(e.min()))
        con_max.append(float(c.max()))

    feats = {"sim_max": sim_max, "ppl_max": ppl_max, "ent_min": ent_min, "con_max": con_max}
    json.dump({"ids": [x["id"] for x in items], **feats}, open(CACHE / "features.json", "w"))

    print("\nAUC of ready-made signals (agents' labels | human labels on 30):")
    checks = [
        ("distinct", "sim_max", -1),
        ("lang", "ppl_max", -1),
        ("true", "ent_min", 1),
        ("true", "con_max", -1),
        ("match", "ent_min", 1),
    ]
    for lab, f, sign in checks:
        s = np.array(feats[f]) * sign
        ya = [x["lab"][lab] for x in items]
        hidx = [i for i, x in enumerate(items) if x["human"]]
        yh = [items[i]["human"].get(lab, 1) for i in hidx]
        print(f"  {lab:8} by {f:8}: agents {auc(ya, s)} | human {auc(yh, s[hidx])}")

    # 4. trained: logistic regression, CV grouped by business; humans' ads are held out of training
    X = np.hstack([ad_vec, np.array([sim_max, ppl_max, ent_min, con_max]).T])
    y = np.array([x["normal"] for x in items])
    groups = [x["business"] for x in items]
    oof = np.zeros(len(items))
    for tr, te in GroupKFold(5).split(X, y, groups):
        tr = [i for i in tr if not items[i]["human"]]
        clf = LogisticRegression(C=0.5, max_iter=2000, class_weight="balanced").fit(X[tr], y[tr])
        oof[te] = clf.predict_proba(X[te])[:, 1]
    hidx = [i for i, x in enumerate(items) if x["human"]]
    yh = [int(all(items[i]["human"].get(k, 1) for k in HARD)) for i in hidx]
    print(f"\ntrained «normal» (unseen businesses): agents {auc(y, oof)} | human {auc(yh, oof[hidx])}")
    for lab in ("distinct", "lang", "true", "match"):
        yl = np.array([x["lab"][lab] for x in items])
        o = np.zeros(len(items))
        for tr, te in GroupKFold(5).split(X, yl, groups):
            tr = [i for i in tr if not items[i]["human"]]
            o[te] = (
                LogisticRegression(C=0.5, max_iter=2000, class_weight="balanced")
                .fit(X[tr], yl[tr])
                .predict_proba(X[te])[:, 1]
            )
        yhl = [items[i]["human"].get(lab, 1) for i in hidx]
        print(f"trained «{lab}»: agents {auc(yl, o)} | human {auc(yhl, o[hidx])}")


if __name__ == "__main__":
    main()
