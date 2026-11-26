from django.conf import settings
from django.contrib.auth.models import AbstractUser
from django.db import models

from autotarget.core.fields import EncryptedTextField


class User(AbstractUser):
    """Service user; signs in with Yandex ID. `username` is the Yandex login, `yandex_id` the stable key."""

    yandex_id = models.CharField(max_length=32, unique=True, null=True, blank=True)


class AdAccount(models.Model):
    """A connected Yandex Direct + Metrika account. One user may connect several logins."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="ad_accounts")
    login = models.CharField(max_length=255)
    access_token = EncryptedTextField()
    refresh_token = EncryptedTextField(blank=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    scopes = models.JSONField(default=list, blank=True)
    metrika = models.JSONField(default=list, blank=True, help_text="Counters with goals, synced in background")
    metrika_synced_at = models.DateTimeField(null=True, blank=True)
    balance = models.DecimalField(
        max_digits=14, decimal_places=2, null=True, blank=True, help_text="Direct shared account, ₽"
    )
    balance_at = models.DateTimeField(null=True, blank=True)
    needs_reconnect = models.BooleanField(default=False, help_text="Yandex refused the token: owner must sign in again")
    connected_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "login"], name="uniq_ad_account_login")]

    def __str__(self):
        return self.login


class HiddenTodo(models.Model):
    """A to-do the owner hid from the home screen for good (by its key: business and kind of task)."""

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="hidden_todos")
    key = models.CharField(max_length=200)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "key"], name="uniq_hidden_todo")]

    def __str__(self):
        return self.key
