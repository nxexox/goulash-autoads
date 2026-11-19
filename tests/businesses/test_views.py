import pytest
from django.urls import reverse
from procrastinate.contrib.django.models import ProcrastinateJob

from autotarget.accounts.models import User
from autotarget.businesses.models import Business, Profile, StepRun
from tests.businesses.test_profile_form import ORIGINAL


@pytest.fixture
def owner(client):
    user = User.objects.create(username="owner")
    client.force_login(user)
    return user


@pytest.fixture
def business(owner):
    return Business.objects.create(user=owner, site_url="https://nebo.salon/")


@pytest.mark.django_db
def test_anonymous_is_sent_to_login(client):
    assert client.get(reverse("business_list")).url.startswith(reverse("login"))


@pytest.mark.django_db
def test_new_business_normalizes_url_and_queues_research(client, owner):
    response = client.post(reverse("business_new"), {"site_url": "salon.ru"})
    business = Business.objects.get()
    assert response.url == reverse("business_detail", args=[business.pk])
    assert business.site_url == "https://salon.ru" and business.user == owner
    assert ProcrastinateJob.objects.filter(task_name__endswith="research_business").count() == 1


@pytest.mark.django_db
def test_other_users_business_is_not_visible(client, owner):
    business = Business.objects.create(user=User.objects.create(username="x"), site_url="https://x.ru")
    assert client.get(reverse("business_detail", args=[business.pk])).status_code == 404


@pytest.mark.django_db
def test_progress_shows_steps_then_redirects_when_profile_is_ready(client, business):
    StepRun.objects.create(business=business, step="collect", inputs_hash="h", status=StepRun.Status.RUNNING)
    response = client.get(reverse("business_progress", args=[business.pk]))
    assert "Изучаем сайт" in response.content.decode()

    business.stage = Business.Stage.PROFILE
    business.save()
    response = client.get(reverse("business_progress", args=[business.pk]))
    assert response["HX-Redirect"] == reverse("business_detail", args=[business.pk])


@pytest.mark.django_db
def test_failed_step_offers_retry(client, business):
    StepRun.objects.create(business=business, step="collect", inputs_hash="h", status=StepRun.Status.FAILED)
    page = client.get(reverse("business_detail", args=[business.pk])).content.decode()
    assert "Попробовать снова" in page
    client.post(reverse("business_retry", args=[business.pk]))
    assert ProcrastinateJob.objects.filter(task_name__endswith="research_business").exists()


@pytest.mark.django_db
def test_profile_review_saves_new_version_and_moves_on(client, business):
    business.stage = Business.Stage.PROFILE
    business.save()
    Profile.objects.create(business=business, version=1, data=ORIGINAL)

    page = client.get(reverse("business_profile", args=[business.pk])).content.decode()
    assert "Проверьте описание бизнеса" in page and "проверьте" in page

    response = client.post(
        reverse("business_profile", args=[business.pk]),
        {
            "name": "НЕБО",
            "activity": "Маникюр",
            "city": "Екатеринбург",
            "service_area": "В салоне",
            "services-count": "1",
            "services-0-text": "Маникюр",
            "services-0-keep": "on",
            "not_offered-count": "0",
            "advantages-count": "0",
            "audience-count": "0",
        },
    )
    assert response.url == reverse("business_detail", args=[business.pk])
    business.refresh_from_db()
    assert business.stage == Business.Stage.SEMANTICS
    latest = business.profiles.first()
    assert latest.version == 2 and latest.edited_by_user


@pytest.mark.django_db
def test_healthz(client):
    assert client.get("/healthz").content == b"ok"
