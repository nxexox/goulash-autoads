"""A4: v2 prompt, no LLM judge — rules only, rewrite only when a rule fails (cheaper)."""

from variants import ads_v2


def write(task, profile, llm, writer, judge):
    return ads_v2.write(task, profile, llm, writer, judge, use_judge=False)
