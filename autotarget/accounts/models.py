from django.conf import settings
from django.contrib.auth.models import AbstractUser
from django.db import models

from autotarget.core.fields import EncryptedTextField


class User(AbstractUser):
    """Service user; signs in with Yandex ID (or Google). Custom from day one to keep migrations simple later."""


class AdAccount(models.Model):
    """A connected Yandex Direct + Metrika account. One user may connect several logins."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="ad_accounts")
    login = models.CharField(max_length=255)
    access_token = EncryptedTextField()
    refresh_token = EncryptedTextField(blank=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    scopes = models.JSONField(default=list, blank=True)
    connected_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "login"], name="uniq_ad_account_login")]

    def __str__(self):
        return self.login
