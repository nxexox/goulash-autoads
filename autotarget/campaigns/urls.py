from django.urls import path

from . import views

urlpatterns = [
    path("b/<int:pk>/create/", views.create, name="business_create"),
    path("b/<int:pk>/campaign/", views.campaign, name="business_campaign"),
    path("b/<int:pk>/campaign/settings/", views.save_settings, name="business_save_settings"),
    path("b/<int:pk>/campaign/ads/", views.save_ads, name="business_save_ads"),
    path("b/<int:pk>/campaign/<str:name>/", views.action, name="business_action"),
]
