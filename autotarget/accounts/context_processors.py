def reconnect(request):
    """Ad accounts whose access Yandex revoked — shown as a banner on every screen."""
    if not getattr(request, "user", None) or not request.user.is_authenticated:
        return {}
    return {"reconnect_accounts": list(request.user.ad_accounts.filter(needs_reconnect=True))}


def accounts_menu(request):
    """The account switcher in the top bar."""
    if not getattr(request, "user", None) or not request.user.is_authenticated:
        return {}
    from .services import current_account

    accounts = list(request.user.ad_accounts.order_by("connected_at"))
    current = current_account(request)
    return {
        "menu_accounts": accounts,
        "current_account": current,
        # the account shown in the sidebar with its balance: the picked one, or the only one there is
        "side_account": current or (accounts[0] if len(accounts) == 1 else None),
    }
