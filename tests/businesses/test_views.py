import pytest
from django.urls import reverse

from autotarget.accounts.models import User
from autotarget.businesses.models import Business


@pytest.fixture
def owner(client):
    user = User.objects.create(username="owner")
    client.force_login(user)
    return user


@pytest.mark.django_db
def test_anonymous_is_sent_to_login(client):
    assert client.get(reverse("business_list")).status_code == 302


@pytest.mark.django_db
def test_new_business_normalizes_url_and_belongs_to_owner(client, owner):
    response = client.post(reverse("business_new"), {"site_url": "salon.ru"})
    business = Business.objects.get()
    assert response.url == reverse("business_detail", args=[business.pk])
    assert business.site_url == "https://salon.ru" and business.user == owner


@pytest.mark.django_db
def test_other_users_business_is_not_visible(client, owner):
    stranger = User.objects.create(username="stranger")
    business = Business.objects.create(user=stranger, site_url="https://x.ru")
    assert client.get(reverse("business_detail", args=[business.pk])).status_code == 404


def test_healthz(client):
    assert client.get("/healthz").content == b"ok"
