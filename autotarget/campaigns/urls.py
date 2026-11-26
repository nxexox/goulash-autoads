from django.urls import path

from . import views

urlpatterns = [
    path("b/<int:pk>/create/", views.create, name="business_create"),
    path("b/<int:pk>/rewrite/status/", views.rewrite_status, name="business_rewrite_status"),
    path("b/<int:pk>/rewrite/<str:kind>/", views.rewrite, name="business_rewrite"),
    path("b/<int:pk>/campaign/", views.campaign, name="business_campaign"),
    path("b/<int:pk>/ads/", views.ads_page, name="business_ads"),
    path("b/<int:pk>/settings/", views.settings_page, name="business_settings"),
    path("b/<int:pk>/journal/", views.journal_page, name="business_journal"),
    path("b/<int:pk>/campaign/action-status/", views.action_status, name="business_action_status"),
    path("b/<int:pk>/campaign/settings/", views.save_settings, name="business_save_settings"),
    path("b/<int:pk>/campaign/ads/", views.save_ads, name="business_save_ads"),
    path("b/<int:pk>/campaign/<str:name>/", views.action, name="business_action"),
]
