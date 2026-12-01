from django.urls import path

from . import views

urlpatterns = [
    path("login/", views.login_page, name="login"),
    path("logout/", views.logout_view, name="logout"),
    path("auth/yandex/", views.yandex_start, name="yandex_start"),
    path("auth/yandex/callback/", views.yandex_callback, name="yandex_callback"),
    path("accounts/", views.ad_accounts, name="ad_accounts"),
    path("accounts/select/<int:pk>/", views.select_account, name="select_account"),
    path("b/<int:business_pk>/goals/refresh/", views.refresh_goals, name="refresh_goals"),
    path("profile/", views.profile, name="profile"),
]
