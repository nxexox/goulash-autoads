"""AI Studio Wordstat checks: topRequests (freshness of the 30-day window) and daily dynamics around 07.10.2026."""

from ._common import EKATERINBURG, ENV, WORDSTAT, ai_headers, client, dump, show

folder = ENV["AI_STUDIO_FOLDER_ID"]

top = client.post(
    f"{WORDSTAT}/topRequests",
    headers=ai_headers(),
    json={"phrase": "маникюр", "numPhrases": "50", "regions": [str(EKATERINBURG)], "folderId": folder},
)
data = top.json()
dump("wordstat_top", data)
show(
    f"topRequests HTTP {top.status_code}",
    {
        "totalCount": data.get("totalCount"),
        "results_n": len(data.get("results", [])),
        "results_top5": data.get("results", [])[:5],
        "associations_n": len(data.get("associations", [])),
        "error": data if top.status_code != 200 else None,
    },
    2500,
)

dyn = client.post(
    f"{WORDSTAT}/dynamics",
    headers=ai_headers(),
    json={
        "phrase": "маникюр",
        "period": "PERIOD_DAILY",
        "fromDate": "2026-09-25T00:00:00Z",
        "toDate": "2026-11-18T00:00:00Z",
        "regions": [str(EKATERINBURG)],
        "folderId": folder,
    },
)
data = dyn.json()
dump("wordstat_dynamics", data)
points = data.get("results", [])
show(f"dynamics HTTP {dyn.status_code}: last 10 days returned", points[-10:] if points else data, 2500)
