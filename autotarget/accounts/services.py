"""Sign-in and ad-account logic, kept out of views so it is testable without HTTP."""

from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from autotarget.integrations.yandex_oauth import TokenSet, YandexOAuthClient, YandexUser

from .models import AdAccount, User

REFRESH_BEFORE = timedelta(days=1)


@transaction.atomic
def sign_in(yandex_user: YandexUser, tokens: TokenSet, *, current_user: User | None = None) -> tuple[User, AdAccount]:
    """First consent creates the user; later consents refresh tokens. A signed-in user connecting another
    Yandex login gets that login as an extra ad account instead of a second user."""
    user = current_user or _user_for(yandex_user)
    account, _ = AdAccount.objects.update_or_create(
        user=user,
        login=yandex_user.login,
        defaults={
            "access_token": tokens.access_token,
            "refresh_token": tokens.refresh_token,
            "expires_at": tokens.expires_at,
            "scopes": tokens.scopes,
        },
    )
    return user, account


def access_token(account: AdAccount, oauth: YandexOAuthClient) -> str:
    """Valid access token for API calls; refreshes it when it expires within a day."""
    if account.expires_at and account.refresh_token and account.expires_at - timezone.now() < REFRESH_BEFORE:
        tokens = oauth.refresh(account.refresh_token)
        account.access_token = tokens.access_token
        account.refresh_token = tokens.refresh_token or account.refresh_token
        account.expires_at = tokens.expires_at
        account.save(update_fields=["access_token", "refresh_token", "expires_at"])
    return account.access_token


def _user_for(yandex_user: YandexUser) -> User:
    user = User.objects.filter(yandex_id=yandex_user.id).first()
    if user is None:
        user = User.objects.create_user(username=yandex_user.login, yandex_id=yandex_user.id)
    elif user.username != yandex_user.login:  # Yandex logins can be renamed; the id is stable
        user.username = yandex_user.login
        user.save(update_fields=["username"])
    return user
