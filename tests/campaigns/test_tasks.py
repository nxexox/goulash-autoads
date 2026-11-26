import io

import pytest
from PIL import Image

from autotarget import clients
from autotarget.accounts.models import AdAccount, User
from autotarget.businesses.models import Business, Profile, Source
from autotarget.campaigns import tasks
from autotarget.integrations.direct import DirectResponse
from autotarget.integrations.llm import JsonResult, Usage
from autotarget.pipeline.ad_mix import Flat6, _Verdict
from autotarget.semantics.models import Cluster, Query

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def media(settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    settings.IMAGES_PER_GROUP = 1


class FakeLlm:
    def complete_json(self, model, messages, schema, temperature=0.0, **kw):
        if schema is Flat6:
            data = {
                "title1": "Маникюр от 900 ₽",
                "title2": "Маникюр рядом",
                "title3": "Стерильный маникюр",
                "title4": "Маникюр в салоне",
                "title5": "Запись на маникюр",
                "title6": "Салон маникюра",
                "text1": "Запишитесь онлайн за минуту",
                "text2": "Приходите на маникюр",
                "text3": "Оставьте заявку на сайте",
            }
        elif schema is _Verdict:
            data = {"claims": [], "ok": True, "lang": []}
        elif schema.__name__ == "Scenes":
            data = {"scenes": ["Маникюр крупным планом", "Руки на светлом столе"], "wish_ok": True, "wish_problem": ""}
        else:
            data = {
                "sitelinks": [{"title": "Цены", "description": "От 900 ₽", "url": "https://nebo.salon/ceny"}],
                "callouts": ["Стерильные инструменты"],
            }
        return JsonResult(schema.model_validate(data), Usage())

    def generate_image(self, model, prompt, size):
        width, height = map(int, size.split("x"))
        out = io.BytesIO()
        Image.new("RGB", (width, height)).save(out, "JPEG")
        return out.getvalue()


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


def _business(monkeypatch, crawler=FakeCrawler):
    monkeypatch.setattr(clients, "llm_client", lambda *_a, **_k: FakeLlm())
    monkeypatch.setattr(clients, "direct_client", lambda token: FakeDirect())
    monkeypatch.setattr(clients, "site_crawler", crawler)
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

    return business, cluster


def test_ads_stage_writes_drafts_extras_photos_keywords(monkeypatch):
    business, cluster = _business(monkeypatch)
    tasks.ads_business(business_id=business.pk)

    business.refresh_from_db()
    cluster.refresh_from_db()
    assert business.stage == Business.Stage.PREVIEW
    draft = cluster.ad_drafts.get()
    assert draft.titles[:2] == ["Маникюр от 900 ₽", "Маникюр рядом"] and draft.judge_score == 5
    assert cluster.keywords == ["маникюр цена"] and cluster.landing_url == "https://nebo.salon/manikyur"
    assert business.ad_settings["sitelinks"][0]["url"] == "https://nebo.salon/ceny"
    assert business.ad_settings["callouts"] == ["Стерильные инструменты"]
    assert business.ad_settings["photos"][0]["width"] == 1200
    if business.ad_settings["photos"][0]["source"] == "site":  # the site has photos: nothing is drawn
        assert not [p for p in business.ad_settings["photos"] if p["source"] == "generated"]


def test_a_second_run_keeps_written_ads_and_writes_only_new_groups(monkeypatch):
    test_ads_stage_writes_drafts_extras_photos_keywords(monkeypatch)
    business = Business.objects.get()
    old = Cluster.objects.get()
    old.ad_drafts.update(titles=["Правка владельца"])
    new = Cluster.objects.create(business=business, name="педикюр", is_selected=True)
    Query.objects.create(business=business, cluster=new, phrase="педикюр цена", frequency=5, source="wordstat")
    calls = []
    real = FakeLlm.complete_json

    def counting(self, model, messages, schema, temperature=0.0, **kw):
        calls.append(schema.__name__)
        return real(self, model, messages, schema, temperature, **kw)

    monkeypatch.setattr(FakeLlm, "complete_json", counting)
    tasks.ads_business(business_id=business.pk)

    assert old.ad_drafts.get().titles == ["Правка владельца"]  # the owner's edit survives
    assert new.ad_drafts.exists() and "Extras" not in calls  # extras were written once already
    new.refresh_from_db()
    assert new.keywords == ["педикюр цена"]
    business.refresh_from_db()
    assert not [p for p in business.ad_settings["photos"] if p["source"] == "generated"]  # site photos fit any group


def test_a_group_without_photos_gets_one_wide_picture(monkeypatch):
    class NoPhotos(FakeCrawler):
        def fetch_bytes(self, url):
            return None

    business, _ = _business(monkeypatch, NoPhotos)
    tasks.ads_business(business_id=business.pk)
    business.refresh_from_db()
    drawn = [p for p in business.ad_settings["photos"] if p["source"] == "generated"]
    assert [(p["width"], p["groups"]) for p in drawn] == [(1536, ["маникюр"])] and drawn[0]["prompt"]
    assert business.ad_settings["images_drawn"] == ["маникюр"]
    tasks.ads_business(business_id=business.pk)  # drawn once: a second run (or a deleted picture) draws nothing
    business.refresh_from_db()
    assert len([p for p in business.ad_settings["photos"] if p["source"] == "generated"]) == 1
