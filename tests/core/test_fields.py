import pytest
from django.db import connection

from autotarget.accounts.models import AdAccount, User
from autotarget.core.fields import EncryptedTextField


def test_value_is_encrypted_and_decrypted():
    field = EncryptedTextField()
    stored = field.get_prep_value("y0_secret")
    assert stored != "y0_secret"
    assert field.from_db_value(stored, None, None) == "y0_secret"


@pytest.mark.django_db
def test_token_is_not_stored_in_plain_text():
    user = User.objects.create(username="owner")
    AdAccount.objects.create(user=user, login="client", access_token="y0_secret")
    with connection.cursor() as cursor:  # raw SQL: ORM reads would decrypt
        cursor.execute(f"SELECT access_token FROM {AdAccount._meta.db_table}")
        raw = cursor.fetchone()[0]
    assert "y0_secret" not in raw
    assert AdAccount.objects.get().access_token == "y0_secret"
