"""Sign-in and ad-account logic, kept out of views so it is testable without HTTP."""

from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from autotarget.core.http import ApiError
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
            "needs_reconnect": False,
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


AUTH_ERROR_CODES = {"direct": {53}, "direct-live4": {53}, "direct-reports": {53}}


def is_auth_error(exc: Exception) -> bool:
    """Yandex no longer accepts the account's token: revoked consent, expired refresh, changed password."""
    if not isinstance(exc, ApiError):
        return False
    if exc.service == "yandex-oauth" and exc.code == "invalid_grant":
        return True
    if exc.status in (401, 403) and exc.service in ("metrika", "direct-reports", "yandex-oauth"):
        return True
    return exc.code in AUTH_ERROR_CODES.get(exc.service, set())


def mark_if_unauthorized(account_id: int | None, exc: Exception) -> None:
    if account_id and is_auth_error(exc):
        AdAccount.objects.filter(pk=account_id).update(needs_reconnect=True)


SESSION_ACCOUNT = "ad_account"


def current_account(request):
    """The Direct account the owner picked in the top bar (None = all accounts)."""
    pk = request.session.get(SESSION_ACCOUNT)
    return request.user.ad_accounts.filter(pk=pk).first() if pk else None


def refresh_balance(account: AdAccount) -> None:
    """Money on the account's Direct shared account (Live 4 AccountManagement — v5 has no balance); shown in the
    account menu and on the campaign screen. A failed read keeps the last known value."""
    from decimal import Decimal

    from autotarget import clients

    try:
        data = clients.live4_client(access_token(account, clients.oauth_client())).call(
            "AccountManagement", {"Action": "Get"}, safe=True
        )
    except ApiError:
        return
    amounts = [Decimal(str(a["Amount"])) for a in (data or {}).get("Accounts", []) if a.get("Amount") is not None]
    if amounts:
        account.balance, account.balance_at = sum(amounts), timezone.now()
        account.save(update_fields=["balance", "balance_at"])
