def reconnect(request):
    """Ad accounts whose access Yandex revoked — shown as a banner on every screen."""
    if not getattr(request, "user", None) or not request.user.is_authenticated:
        return {}
    return {"reconnect_accounts": list(request.user.ad_accounts.filter(needs_reconnect=True))}
