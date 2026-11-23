from variants import ads_v3


def write(task, profile, llm, writer, judge):
    return ads_v3.write(task, profile, llm, writer, judge)
