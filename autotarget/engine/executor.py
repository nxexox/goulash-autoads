"""The executor: the only code that writes to Direct.

Idempotency. Every object of a plan has a stable local key; every write is an Operation with a unique key.
- object already in PlatformObject → skipped;
- Operation DONE → its stored response is reused (crash after the write, before the mapping was saved);
- Operation PENDING → the request may have reached Direct while the response was lost, so the object is
  looked up in Direct (by name or by parent) before writing again.
So calling `create` again after any failure never duplicates a campaign, group, phrase or ad.
"""

import base64
import logging
from collections.abc import Callable
from dataclasses import dataclass

from django.utils import timezone

from autotarget.businesses.models import Business
from autotarget.campaigns.journal import log_change
from autotarget.campaigns.models import Operation, Plan, PlatformObject
from autotarget.integrations.direct import DirectClient
from autotarget.pipeline import photos

from . import payloads

log = logging.getLogger(__name__)
Kind = PlatformObject.Kind
KEYWORDS_PER_CALL = 1000
LABELS = {
    Kind.CAMPAIGN: "Кампания",
    Kind.AD_GROUP: "Группа объявлений",
    Kind.SITELINKS: "Быстрые ссылки",
    Kind.CALLOUT: "Уточнение",
    Kind.AD: "Объявление",
}


class ExecutorError(Exception):
    """A write Direct refused; `message` is shown to the owner as is."""

    def __init__(self, message: str, details: list | None = None):
        super().__init__(message)
        self.message = message
        self.details = details or []


@dataclass
class Executor:
    business: Business
    direct: DirectClient
    fetch: Callable[[str], bytes | None] = lambda url: None  # photo downloader

    # --- create -----------------------------------------------------------------------------------------------

    def create(self, plan: Plan) -> int:
        """Creates every object of the plan as drafts and returns the campaign id. Safe to call again."""
        snapshot = plan.snapshot
        sitelinks_id = self._sitelinks(plan, snapshot["sitelinks"])
        callout_ids = [self._callout(plan, text) for text in snapshot["callouts"]]
        image_hashes = self._images(plan, snapshot["photos"])
        campaign_id = self._campaign(plan)
        for group in snapshot["groups"]:
            group_id = self._ad_group(plan, group, campaign_id, snapshot["campaign"]["regions"])
            self._keywords(plan, group, group_id)
            urls = group.get("photos") or list(image_hashes)[:3]  # plans built before the library: any 3 photos
            own = [h for url in urls for h in image_hashes.get(url, [])][:5]
            self._ad(plan, group, group_id, sitelinks_id, callout_ids, own)
        plan.status = Plan.Status.CREATED
        plan.save(update_fields=["status"])
        log_change(
            self.business,
            "create",
            reason_code="owner_created",
            actor="user",
            after={"campaign_id": campaign_id, "plan": plan.version, "groups": len(snapshot["groups"])},
        )
        return campaign_id

    def _campaign(self, plan: Plan) -> int:
        item = payloads.campaign(plan.snapshot, campaign_name(self.business, plan), timezone.localdate())

        def find():
            found = self._read("campaigns", {"SelectionCriteria": {}, "FieldNames": ["Id", "Name"]}, "Campaigns")
            return next((c["Id"] for c in found if c["Name"] == item["Name"]), None)

        return self._add_one(plan, Kind.CAMPAIGN, "campaign", "campaigns", {"Campaigns": [item]}, find)

    def _ad_group(self, plan: Plan, group: dict, campaign_id: int, regions: list[int]) -> int:
        item = payloads.ad_group(group, campaign_id, regions)

        def find():
            found = self._read(
                "adgroups",
                {"SelectionCriteria": {"CampaignIds": [campaign_id]}, "FieldNames": ["Id", "Name"]},
                "AdGroups",
            )
            return next((g["Id"] for g in found if g["Name"] == item["Name"]), None)

        return self._add_one(plan, Kind.AD_GROUP, group["key"], "adgroups", {"AdGroups": [item]}, find)

    def _keywords(self, plan: Plan, group: dict, group_id: int) -> None:
        """Phrases go in batches; a phrase Direct rejects is skipped (noted), only an empty group is an error."""
        key = f"{group['key']}:keywords"
        if self._known(Kind.KEYWORD, key):
            return
        first_batch = f"{key}:0"
        if self._pending(plan, first_batch) and self._read(
            "keywords", {"SelectionCriteria": {"AdGroupIds": [group_id]}, "FieldNames": ["Id"]}, "Keywords"
        ):
            self._remember(Kind.KEYWORD, key, group_id, {"recovered": True})
            return
        items = payloads.keywords(group, group_id)
        added, rejected = 0, []
        for start in range(0, len(items), KEYWORDS_PER_CALL):
            batch = items[start : start + KEYWORDS_PER_CALL]
            result = self._write(plan, f"{key}:{start}", "keywords", "add", {"Keywords": batch})
            for item, answer in zip(batch, result.get("AddResults", []), strict=False):
                if answer.get("Id"):
                    added += 1
                else:
                    rejected.append({"keyword": item["Keyword"], "errors": answer.get("Errors")})
        if not added:
            raise ExecutorError(f"Запросы группы «{group['name']}»: Директ не принял ни одной фразы.", rejected)
        self._remember(Kind.KEYWORD, key, group_id, {"added": added, "rejected": rejected})

    def _ad(self, plan, group, group_id, sitelinks_id, callout_ids, image_hashes) -> int:
        org = plan.snapshot.get("organization")  # plans built before the lookup have none
        item = payloads.ad(group, group_id, sitelinks_id, callout_ids, image_hashes, org["id"] if org else None)

        def find():
            found = self._read("ads", {"SelectionCriteria": {"AdGroupIds": [group_id]}, "FieldNames": ["Id"]}, "Ads")
            return found[0]["Id"] if found else None

        return self._add_one(
            plan, Kind.AD, f"{group['key']}:ad", "ads", {"Ads": [item]}, find, label=f"Объявление «{group['name']}»"
        )

    def _sitelinks(self, plan: Plan, items: list[dict]) -> int | None:
        if not items:
            return None
        # Direct creates an identical set only once, so writing it again after a lost response is harmless
        return self._add_one(
            plan, Kind.SITELINKS, "sitelinks", "sitelinks", {"SitelinksSets": [payloads.sitelinks(items)]}, lambda: None
        )

    def _callout(self, plan: Plan, text: str) -> int:
        return self._add_one(
            plan,
            Kind.CALLOUT,
            f"callout:{text}",
            "adextensions",
            {"AdExtensions": [{"Callout": {"CalloutText": text}}]},
            lambda: None,
        )

    def _images(self, plan: Plan, items: list[dict]) -> dict[str, list[str]]:
        """Each enabled photo uploaded once, as a square (plus 16:9 for wide ones): url → its image hashes. A photo
        gone from the site or the disk is skipped."""
        hashes: dict[str, list[str]] = {}
        for photo in items[: photos.LIBRARY_MAX]:
            formats = [("square", photos.SQUARE, "REGULAR")]
            if photo.get("width", 0) / max(photo.get("height", 1), 1) >= 1.2:
                formats.append(("wide", photos.WIDE, "WIDE"))
            for suffix, size, image_type in formats:
                key = f"image:{photo['url']}:{suffix}"
                image_hash = self._known(Kind.IMAGE, key)
                data = photos.read(photo["url"], self.fetch) if image_hash is None else None
                try:
                    cropped = photos.crop(data, size) if data else None
                except Exception:  # noqa: BLE001 — the site answered with a page, not a picture: skipped like a gone photo
                    log.warning("not an image: %s", photo["url"])
                    cropped = None
                if cropped:
                    body = {
                        "AdImages": [
                            {
                                "ImageData": base64.b64encode(cropped).decode(),
                                "Name": f"{suffix}.jpg",
                                "Type": image_type,
                            }
                        ]
                    }
                    image_hash = (self._write(plan, key, "adimages", "add", body).get("AddResults") or [{}])[0].get(
                        "AdImageHash"
                    )
                    if image_hash:
                        self._remember(Kind.IMAGE, key, image_hash)
                if image_hash:
                    hashes.setdefault(photo["url"], []).append(image_hash)
        return hashes

    # --- after creation ---------------------------------------------------------------------------------------

    def launch(self) -> None:
        """Sends ads to moderation; shows start once Direct accepts them and the account has money."""
        ad_ids = [int(o.platform_id) for o in self.business.platform_objects.filter(kind=Kind.AD)]
        result = self.direct.call("ads", "moderate", {"SelectionCriteria": {"Ids": ad_ids}}, version="v501").result
        _raise_item_errors(result, "Отправка на модерацию", key="ModerateResults")
        log_change(self.business, "launch", reason_code="owner_launched", actor="user", after={"ads": len(ad_ids)})

    def pause(self, *, actor: str = "user", reason_code: str = "owner_paused", reason_params: dict | None = None):
        self._campaign_state("suspend", "pause", actor, reason_code, reason_params)

    def remove(self) -> str:
        """Takes the campaign off Direct: deleted if it never ran (Direct allows that only then), otherwise stopped
        and archived; «stopped» when Direct does not archive it yet. Returns what happened."""
        ids = {"SelectionCriteria": {"Ids": [self.campaign_id()]}}
        deleted = self.direct.call("campaigns", "delete", ids, version="v501").result.get("DeleteResults", [{}])
        if not deleted[0].get("Errors"):
            return "deleted"
        self.direct.call("campaigns", "suspend", ids, version="v501")
        archived = self.direct.call("campaigns", "archive", ids, version="v501").result.get("ArchiveResults", [{}])
        return "stopped" if archived[0].get("Errors") else "archived"

    def resume(self) -> None:
        self._campaign_state("resume", "resume", "user", "owner_resumed", None)

    def set_budget(self, budget, start: str, end: str, *, before, move_start: bool = False) -> None:
        campaign_id = self.campaign_id()
        current = self._read(
            "campaigns",
            {
                "SelectionCriteria": {"Ids": [campaign_id]},
                "FieldNames": ["Id"],
                "UnifiedCampaignFieldNames": ["BiddingStrategy"],
            },
            "Campaigns",
        )[0]
        strategy = current["UnifiedCampaign"]["BiddingStrategy"]["Search"]
        item = payloads.budget_update(campaign_id, strategy, budget, start, end, move_start=move_start)
        result = self.direct.call("campaigns", "update", {"Campaigns": [item]}, version="v501").result
        _raise_item_errors(result, "Изменение бюджета", key="UpdateResults")
        log_change(
            self.business,
            "budget",
            reason_code="owner_budget",
            actor="user",
            before={"budget": str(before)},
            after={"budget": str(budget), "start": start, "end": end},
        )

    def advertiser(self) -> dict:
        """The account's advertiser data as Direct has it (for marking)."""
        found = self.direct.call(
            "clients",
            "get",
            {
                "FieldNames": ["Login"],
                "TinInfoFieldNames": ["TinType", "Tin"],
                "OrganizationFieldNames": ["Name"],
            },
        ).result.get("Clients", [])
        return found[0] if found else {}

    def set_advertiser(self, tin_type: str, inn: str, name: str) -> None:
        result = self.direct.call(
            "clients",
            "update",
            {
                "Clients": [
                    {
                        "TinInfo": {"TinType": tin_type, "Tin": inn},
                        "ErirAttributes": {"Organization": {"Name": name}},
                    }
                ]
            },
        ).result
        _raise_item_errors(result, "Данные рекламодателя", key="UpdateResults")
        log_change(
            self.business, "advertiser", reason_code="owner_advertiser", actor="user", reason_params={"name": name}
        )

    def update_settings(self, old: dict, new: dict, negatives: list[str]) -> list[str]:
        """Applies the owner's changes; returns what changed in plain words (for the log)."""
        changed = []
        if [r["id"] for r in old["regions"]] != [r["id"] for r in new["regions"]]:
            groups = [int(o.platform_id) for o in self.business.platform_objects.filter(kind=Kind.AD_GROUP)]
            regions = [r["id"] for r in new["regions"]]
            result = self.direct.call(
                "adgroups", "update", {"AdGroups": [{"Id": g, "RegionIds": regions} for g in groups]}, version="v501"
            ).result
            _raise_item_errors(result, "Регион показа", key="UpdateResults")
            changed.append("регион: " + ", ".join(r["name"] for r in new["regions"]))

        fields: dict = {}
        if old["schedule"] != new["schedule"]:
            hours = (
                (new["schedule"]["from"], new["schedule"]["to"])
                if new["schedule"]["mode"] == "hours"
                else payloads.ALL_DAY
            )
            fields["TimeTargeting"] = payloads.time_targeting(*hours)
            changed.append("время показа")
        if negatives != self._campaign_field("NegativeKeywords"):
            fields["NegativeKeywords"] = {"Items": payloads.merge_negatives([], negatives)}
            changed.append("слова-исключения")
        if old["placements"] != new["placements"] or old.get("goal") != new.get("goal"):
            fields["UnifiedCampaign"] = self._strategy(new["placements"], new.get("goal"))
            if old["placements"] != new["placements"]:
                changed.append("места показа")
            if old.get("goal") != new.get("goal"):
                changed.append("цель: " + (new["goal"]["name"] if new.get("goal") else "переходы на сайт"))
        if fields:
            self._update_campaign(fields, "Настройки кампании")
        if changed:
            log_change(
                self.business,
                "settings",
                reason_code="owner_settings",
                actor="user",
                reason_params={"what": "; ".join(changed)},
            )
        return changed

    def update_ads(self, texts: dict[int, dict]) -> int:
        """New titles/texts for ads; edited ads go back to moderation (Direct shows only checked copy)."""
        result = self.direct.call(
            "ads",
            "update",
            {
                "Ads": [
                    {"Id": ad_id, "ResponsiveAd": {"Titles": t["titles"][:7], "Texts": t["texts"][:3]}}
                    for ad_id, t in texts.items()
                ]
            },
            version="v501",
        ).result
        _raise_item_errors(result, "Объявление", key="UpdateResults")
        drafts = [
            a["Id"]
            for a in self._read(
                "ads", {"SelectionCriteria": {"Ids": list(texts)}, "FieldNames": ["Id", "Status"]}, "Ads"
            )
            if a["Status"] == "DRAFT"
        ]
        if drafts and self.business.stage == "launched":
            moderated = self.direct.call("ads", "moderate", {"SelectionCriteria": {"Ids": drafts}}, version="v501")
            _raise_item_errors(moderated.result, "Отправка на модерацию", key="ModerateResults")
        log_change(self.business, "ads", reason_code="owner_ads", actor="user", reason_params={"count": len(texts)})
        return len(texts)

    def add_negatives(self, words: list[str], *, reason_params: dict, reason_code: str = "loop_negatives") -> None:
        """Merges new negative words into the campaign's list (Direct replaces the whole list on update)."""
        current = self._campaign_field("NegativeKeywords")
        merged = payloads.merge_negatives(current, words)
        self._update_campaign({"NegativeKeywords": {"Items": merged}}, "Минус-слова")
        log_change(
            self.business,
            "negatives",
            reason_code=reason_code,
            actor="system",
            before={"count": len(current)},
            after={"count": len(merged), "words": words},
            reason_params=reason_params,
        )

    def exclude_sites(self, sites: list[str], *, reason_params: dict, reason_code: str = "loop_sites") -> None:
        current = self._campaign_field("ExcludedSites")
        merged = list(dict.fromkeys(current + sites))[:1000]
        self._update_campaign({"ExcludedSites": {"Items": merged}}, "Исключение площадок")
        log_change(
            self.business,
            "exclude_sites",
            reason_code=reason_code,
            actor="system",
            before={"count": len(current)},
            after={"count": len(merged), "sites": sites},
            reason_params=reason_params,
        )

    def add_keywords(self, ad_group_id: int, phrases: list[str], *, reason_params: dict) -> int:
        result = self.direct.call(
            "keywords", "add", {"Keywords": [{"AdGroupId": ad_group_id, "Keyword": p} for p in phrases]}, version="v501"
        ).result
        added = [p for p, r in zip(phrases, result.get("AddResults", []), strict=False) if r.get("Id")]
        if added:
            log_change(
                self.business,
                "keywords",
                reason_code="loop_keywords",
                actor="system",
                after={"ad_group_id": ad_group_id, "phrases": added},
                reason_params={**reason_params, "count": len(added), "examples": ", ".join(added[:3])},
            )
        return len(added)

    def suspend_group(self, ad_group_id: int, *, reason_params: dict) -> None:
        """Stops a service: its ads suspended, the campaign's strategy spends on the other groups."""
        ads = self._read("ads", {"SelectionCriteria": {"AdGroupIds": [ad_group_id]}, "FieldNames": ["Id"]}, "Ads")
        if not ads:
            return
        ids = {"SelectionCriteria": {"Ids": [a["Id"] for a in ads]}}
        result = self.direct.call("ads", "suspend", ids, version="v501").result
        _raise_item_errors(result, "Остановка услуги", key="SuspendResults")
        log_change(
            self.business,
            "pause_group",
            reason_code="loop_group_paused",
            actor="system",
            after={"ad_group_id": ad_group_id, "ads": [a["Id"] for a in ads]},
            reason_params=reason_params,
        )

    def set_network(self, on: bool, *, reason_code: str, reason_params: dict) -> None:
        """The optimiser turns the ad network off (its breaker) or back on; the search strategy stays as it is."""
        placements = {**self.business.ad_settings.get("placements", {}), "network": on}
        self._update_campaign(
            {"UnifiedCampaign": self._strategy(placements, self.business.ad_settings.get("goal"))}, "Места показа"
        )
        self.business.ad_settings = {**self.business.ad_settings, "placements": placements}
        self.business.save(update_fields=["ad_settings"])
        log_change(
            self.business,
            "network",
            reason_code=reason_code,
            actor="system",
            after={"network": on},
            reason_params=reason_params,
        )

    def follow_tracking(self) -> bool:
        """«Сайт и заявки»: while Metrika does not fire on the ad pages the strategy goes for clicks — «максимум
        конверсий» would learn from nothing; back to requests once it fires. True when the strategy changed."""
        settings_ = self.business.ad_settings
        broken = bool((settings_.get("site_check") or {}).get("tracking_broken"))
        if not settings_.get("goal") or broken == bool(settings_.get("strategy_clicks")):
            return False
        self.business.ad_settings = {**settings_, "strategy_clicks": broken}  # read by _strategy below
        self._update_campaign(
            {"UnifiedCampaign": self._strategy(settings_.get("placements", {}), settings_["goal"])}, "Стратегия"
        )
        self.business.save(update_fields=["ad_settings"])
        log_change(
            self.business,
            "strategy",
            reason_code="site_clicks" if broken else "site_requests",
            actor="system",
            after={"strategy": "clicks" if broken else "requests"},
        )
        return True

    def _strategy(self, placements: dict, goal: dict | None) -> dict:
        if self.business.ad_settings.get("strategy_clicks"):
            goal = None  # Metrika does not fire on the site: see follow_tracking
        current = self._read(
            "campaigns",
            {
                "SelectionCriteria": {"Ids": [self.campaign_id()]},
                "FieldNames": ["Id"],
                "UnifiedCampaignFieldNames": ["BiddingStrategy"],
            },
            "Campaigns",
        )[0]
        unified = {
            "BiddingStrategy": {
                "Search": payloads.search_strategy(
                    current["UnifiedCampaign"]["BiddingStrategy"]["Search"], placements, goal
                ),
                "Network": payloads.network_strategy(placements),
            }
        }
        if goal:
            unified["CounterIds"] = {"Items": [goal["counter_id"]]}
        return unified

    def excluded_sites(self) -> list[str]:
        return self._campaign_field("ExcludedSites")

    def _campaign_field(self, name: str) -> list[str]:
        found = self._read(
            "campaigns", {"SelectionCriteria": {"Ids": [self.campaign_id()]}, "FieldNames": [name]}, "Campaigns"
        )
        return ((found[0].get(name) or {}).get("Items") or []) if found else []

    def _update_campaign(self, fields: dict, label: str) -> None:
        result = self.direct.call(
            "campaigns", "update", {"Campaigns": [{"Id": self.campaign_id(), **fields}]}, version="v501"
        ).result
        _raise_item_errors(result, label, key="UpdateResults")

    def campaign_id(self) -> int:
        return int(self.business.platform_objects.get(kind=Kind.CAMPAIGN).platform_id)

    def _campaign_state(self, method, action, actor, reason_code, reason_params):
        result = self.direct.call(
            "campaigns", method, {"SelectionCriteria": {"Ids": [self.campaign_id()]}}, version="v501"
        ).result
        _raise_item_errors(result, "Кампания", key=f"{method.capitalize()}Results")
        log_change(self.business, action, reason_code=reason_code, reason_params=reason_params or {}, actor=actor)

    # --- idempotency machinery --------------------------------------------------------------------------------

    def _add_one(self, plan, kind, key, service, params, find, *, label: str | None = None):
        known = self._known(kind, key)
        if known is not None:
            return _as_id(known)
        found = find() if self._pending(plan, key) else None
        if found is None:
            result = self._write(plan, key, service, "add", params)
            _raise_item_errors(result, label or LABELS.get(kind, kind))
            found = result["AddResults"][0]["Id"]
        self._remember(kind, key, found)
        return _as_id(found)

    def _write(self, plan: Plan, key: str, service: str, method: str, params: dict) -> dict:
        op, _ = Operation.objects.get_or_create(
            idempotency_key=self._op_key(plan, key),
            defaults={"business": self.business, "service": service, "method": method, "request": _brief(params)},
        )
        if op.status == Operation.Status.DONE:  # written before; only the mapping was lost
            return op.response
        response = self.direct.call(service, method, params, version="v501")  # on failure op stays PENDING
        op.response = response.result
        op.units_spent = response.units.spent if response.units else 0
        op.status = Operation.Status.DONE
        op.save(update_fields=["response", "units_spent", "status"])
        return response.result

    def _op_key(self, plan: Plan, key: str) -> str:
        """The operation's idempotency key; a long one (a photo URL from VK) becomes a stable digest to fit 128."""
        full = f"{self.business.pk}:{plan.version}:{key}"
        if len(full) <= 128:
            return full
        import hashlib

        return f"{full[:80]}:{hashlib.sha256(full.encode()).hexdigest()[:40]}"

    def _read(self, service: str, params: dict, key: str) -> list[dict]:
        return self.direct.call(service, "get", params, version="v501").result.get(key, [])

    def _pending(self, plan: Plan, key: str) -> bool:
        return Operation.objects.filter(
            idempotency_key=self._op_key(plan, key), status=Operation.Status.PENDING
        ).exists()

    def _known(self, kind, key) -> str | None:
        obj = self.business.platform_objects.filter(kind=kind, local_key=key).first()
        return obj.platform_id if obj else None

    def _remember(self, kind, key, platform_id, state: dict | None = None) -> None:
        PlatformObject.objects.update_or_create(
            business=self.business,
            kind=kind,
            local_key=key,
            defaults={"platform_id": str(platform_id), "last_state": state or {}},
        )


def campaign_name(business: Business, plan: Plan) -> str:
    """Unique per business and plan version, so a lost response can be matched by name."""
    return f"{business.name or business.site_url} · EasyTarget #{business.pk}.{plan.version}"


def _raise_item_errors(result: dict, label: str, key: str = "AddResults") -> None:
    errors = [e for item in result.get(key, []) for e in item.get("Errors") or []]
    if errors:
        first = errors[0]
        raise ExecutorError(
            f"{label}: Директ ответил «{first.get('Message')}». {first.get('Details', '')}".strip(), errors
        )


def _as_id(value):
    return int(value) if str(value).isdigit() else value


def _brief(params: dict) -> dict:
    """Operation log without image bytes."""
    if "AdImages" in params:
        return {"AdImages": [{k: v for k, v in i.items() if k != "ImageData"} for i in params["AdImages"]]}
    return params
