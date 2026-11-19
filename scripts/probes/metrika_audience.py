"""Metrika (read + create/delete a test goal) and Audience geo-circle access with the Direct OAuth token."""

from ._common import ENV, client, dump, show

METRIKA = "https://api-metrika.yandex.net/management/v1"
H = {"Authorization": f"OAuth {ENV['DIRECT_TOKEN']}"}

counters = client.get(f"{METRIKA}/counters", headers=H, params={"per_page": 50}).json()
dump("metrika_counters", counters)
rows = [
    {"id": c["id"], "name": c.get("name"), "site": c.get("site2", {}).get("site"), "status": c.get("code_status")}
    for c in counters.get("counters", [])
]
show("Metrika counters", {"rows": counters.get("rows"), "counters": rows, "error": counters.get("errors")}, 1500)

if rows:
    cid = rows[0]["id"]
    goals = client.get(f"{METRIKA}/counter/{cid}/goals", headers=H).json()
    dump("metrika_goals", goals)
    show(
        f"goals of {cid}", [{"id": g["id"], "name": g["name"], "type": g["type"]} for g in goals.get("goals", [])], 1500
    )

    # create + delete a messenger goal: the wizard creates goals when the owner has none
    created = client.post(
        f"{METRIKA}/counter/{cid}/goals",
        headers=H,
        json={
            "goal": {
                "name": "autoads-probe messenger",
                "type": "messenger",
                "conditions": [{"type": "messenger", "url": "all_messengers"}],
            }
        },
    )
    body = created.json()
    dump("metrika_goal_create", body)
    show(f"create messenger goal HTTP {created.status_code}", body, 800)
    gid = body.get("goal", {}).get("id")
    if not gid:  # fall back to the simplest goal type to see whether write access works at all
        created = client.post(
            f"{METRIKA}/counter/{cid}/goals",
            headers=H,
            json={
                "goal": {
                    "name": "autoads-probe url",
                    "type": "url",
                    "conditions": [{"type": "contain", "url": "autoads-probe-thanks"}],
                }
            },
        )
        body = created.json()
        show(f"create url goal HTTP {created.status_code}", body, 800)
        gid = body.get("goal", {}).get("id")
    if gid:
        deleted = client.delete(f"{METRIKA}/counter/{cid}/goal/{gid}", headers=H)
        show(f"delete goal {gid} HTTP {deleted.status_code}", deleted.text, 300)

audience_h = {"Authorization": f"OAuth {ENV.get('AUDIENCE_TOKEN') or ENV['DIRECT_TOKEN']}"}
audience = client.get("https://api-audience.yandex.ru/v1/management/segments", headers=audience_h)
show(f"Audience segments list HTTP {audience.status_code}", audience.text[:600], 700)
