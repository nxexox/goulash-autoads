import io

import pytest
from PIL import Image

from autotarget import clients
from autotarget.accounts.models import AdAccount, User
from autotarget.businesses.models import Business, Profile, Source
from autotarget.campaigns import tasks
from autotarget.integrations.direct import DirectResponse
from autotarget.integrations.llm import JsonResult, Usage
from autotarget.pipeline.ads import AdCopy, AdScore
from autotarget.semantics.models import Cluster, Query

pytestmark = pytest.mark.django_db


class FakeLlm:
    def complete_json(self, model, messages, schema, temperature=0.0):
        if schema is AdCopy:
            data = {"titles": ["Маникюр от 900 ₽", "Маникюр рядом"], "texts": ["Запишитесь онлайн за минуту"]}
        elif schema is AdScore:
            data = {"score": 5, "issues": []}
        else:
            data = {
                "sitelinks": [{"title": "Цены", "description": "От 900 ₽", "url": "https://nebo.salon/ceny"}],
                "callouts": ["Стерильные инструменты"],
            }
        return JsonResult(schema.model_validate(data), Usage())


class FakeDirect:
    def call(self, service, method, params, version="v5"):
        if service == "clients":
            return DirectResponse({"Clients": [{"Login": "o"}]}, None, None)
        return DirectResponse({"Add": [{"Keyword": k["Keyword"]} for k in params["Keywords"]]}, None, None)


class FakeCrawler:
    def fetch_bytes(self, url):
        out = io.BytesIO()
        Image.new("RGB", (1200, 1200)).save(out, "JPEG")
        return out.getvalue()


def test_ads_stage_writes_drafts_extras_photos_keywords(monkeypatch):
    monkeypatch.setattr(clients, "llm_client", FakeLlm)
    monkeypatch.setattr(clients, "direct_client", lambda token: FakeDirect())
    monkeypatch.setattr(clients, "site_crawler", FakeCrawler)
    user = User.objects.create(username="o")
    account = AdAccount.objects.create(user=user, login="o", access_token="t")
    business = Business.objects.create(
        user=user,
        ad_account=account,
        site_url="https://nebo.salon/",
        stage=Business.Stage.ADS,
        ad_settings={"placements": {"network": True, "maps": False}},
    )
    Profile.objects.create(
        business=business,
        version=1,
        data={
            "name": "НЕБО",
            "services": [{"name": "маникюр", "price": "от 900 ₽", "source": "https://nebo.salon/manikyur"}],
            "photos": ["https://nebo.salon/a.jpg"],
            "contacts": {},
        },
    )
    Source.objects.create(business=business, kind="page", url="https://nebo.salon/ceny", meta={"title": "Цены"})
    cluster = Cluster.objects.create(business=business, name="маникюр", is_selected=True)
    Query.objects.create(business=business, cluster=cluster, phrase="маникюр цена", frequency=10, source="wordstat")

    tasks.ads_business(business_id=business.pk)

    business.refresh_from_db()
    cluster.refresh_from_db()
    assert business.stage == Business.Stage.PREVIEW
    draft = cluster.ad_drafts.get()
    assert draft.titles == ["Маникюр от 900 ₽", "Маникюр рядом"] and draft.judge_score == 5
    assert cluster.keywords == ["маникюр цена"] and cluster.landing_url == "https://nebo.salon/manikyur"
    assert business.ad_settings["sitelinks"][0]["url"] == "https://nebo.salon/ceny"
    assert business.ad_settings["callouts"] == ["Стерильные инструменты"]
    assert business.ad_settings["photos"][0]["width"] == 1200
