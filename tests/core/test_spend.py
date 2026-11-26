import base64
import json
from decimal import Decimal

import pytest
from pydantic import BaseModel

from autotarget.accounts.models import User
from autotarget.businesses.models import Business
from autotarget.core import spend
from autotarget.core.models import Spend
from autotarget.integrations.llm import LlmClient, LlmError, Usage
from autotarget.integrations.wordstat import WordstatClient
from tests.conftest import ok


class Answer(BaseModel):
    text: str


@pytest.fixture
def business():
    return Business.objects.create(user=User.objects.create(username="o"), site_url="https://x.ru/", name="Кедр")


def chat(content: str) -> dict:
    return {"choices": [{"message": {"content": content}}], "usage": {"prompt_tokens": 1000, "completion_tokens": 2000}}


def test_price_tokens_and_units():
    assert spend.price("llm", "qwen3.6-35b-a3b", Usage(1000, 2000)) == Decimal("0.8")  # 0.2 + 2 × 0.3
    assert spend.price("image", "aliceai-image-art-3.0", Usage(), 2) == Decimal("4.46")
    assert spend.price("llm", "some-new-model", Usage(1000, 0)) == Decimal("1")  # unknown: priced high, not free


@pytest.mark.django_db
def test_llm_call_recorded_for_the_business_even_when_off_schema(fake_api, business, settings):
    settings.SPEND_LOG = True
    api = fake_api(ok(chat(json.dumps({"text": "ок"}))), ok(chat("not json")), ok(chat("not json")))
    llm = LlmClient("key", "folder", base_url="https://llm.test/v1", meter=spend.Meter(business, "ads"), **api.kwargs)
    llm.complete_json("qwen3.6-35b-a3b", [{"role": "user", "content": "?"}], Answer)
    with pytest.raises(LlmError):
        llm.complete_json("qwen3.6-35b-a3b", [{"role": "user", "content": "?"}], Answer)
    rows = list(Spend.objects.order_by("id"))
    assert len(rows) == 2  # the broken answer was paid for too
    assert {(r.business_id, r.user_id, r.step, r.kind) for r in rows} == {(business.pk, business.user_id, "ads", "llm")}
    assert rows[0].cost == Decimal("0.8") and rows[0].business_name == "Кедр"


@pytest.mark.django_db
def test_image_and_wordstat_priced_per_request(fake_api, business, settings):
    settings.SPEND_LOG = True
    picture = base64.b64encode(b"jpeg").decode()
    api = fake_api(ok({"data": [{"b64_json": picture}]}))
    llm = LlmClient(
        "key", "folder", base_url="https://llm.test/v1", meter=spend.Meter(business, "images"), **api.kwargs
    )
    assert llm.generate_image("aliceai-image-art-3.0", "торт", "1024x1024") == b"jpeg"
    assert api.body()["model"] == "art://folder/aliceai-image-art-3.0"
    ws_api = fake_api(ok({"totalCount": "10", "results": [], "associations": []}))
    ws = WordstatClient(
        "key", "folder", base_url="https://ws.test", meter=spend.Meter(business, "semantics"), **ws_api.kwargs
    )
    ws.top_requests("торты", [213])
    costs = dict(Spend.objects.values_list("kind", "cost"))
    assert costs == {"image": Decimal("2.23"), "wordstat": Decimal("0.02")}


@pytest.mark.django_db
def test_spend_kept_after_business_deleted_and_off_switch(business, settings):
    settings.SPEND_LOG = True
    spend.Meter(business, "research")("llm", "aliceai-llm-flash", Usage(1000, 1000))
    business.delete()
    row = Spend.objects.get()
    assert row.business_id is None and row.business_name == "Кедр"
    settings.SPEND_LOG = False
    spend.Meter(None, "research")("llm", "aliceai-llm-flash", Usage(1000, 1000))
    assert Spend.objects.count() == 1


@pytest.mark.django_db
def test_spend_page_shows_only_own_and_filters_by_campaign(client, business, settings):
    settings.SPEND_LOG = True
    spend.Meter(business, "ads")("llm", "yandexgpt-5.1", Usage(1000, 1000))
    other = Business.objects.create(user=User.objects.create(username="b"), site_url="https://y.ru/", name="Чужой")
    spend.Meter(other, "ads")("llm", "yandexgpt-5.1", Usage(5000, 5000))
    client.force_login(business.user)
    page = client.get("/spend/", HTTP_HOST="localhost").content.decode()
    assert "Кедр" in page and "Чужой" not in page
    assert "1,60" in page or "1.60" in page
    filtered = client.get(f"/spend/?business={other.pk}", HTTP_HOST="localhost").content.decode()
    assert "Чужой" not in filtered and "Ничего не найдено" in filtered
