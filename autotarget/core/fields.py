"""Model field that stores ad-account tokens encrypted (Fernet key from TOKEN_ENCRYPTION_KEY)."""

from cryptography.fernet import Fernet
from django.conf import settings
from django.db import models


def _fernet() -> Fernet:
    return Fernet(settings.TOKEN_ENCRYPTION_KEY)


class EncryptedTextField(models.TextField):
    def get_prep_value(self, value):
        if value in (None, ""):
            return value
        return _fernet().encrypt(str(value).encode()).decode()

    def from_db_value(self, value, expression, connection):
        if value in (None, ""):
            return value
        return _fernet().decrypt(value.encode()).decode()
