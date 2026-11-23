from django.urls import path

from . import views

urlpatterns = [
    path("", views.business_list, name="business_list"),
    path("new/", views.business_new, name="business_new"),
    path("regions/", views.region_search, name="region_search"),
    path("b/<int:pk>/", views.business_detail, name="business_detail"),
    path("b/<int:pk>/progress/", views.business_progress, name="business_progress"),
    path("b/<int:pk>/retry/", views.business_retry, name="business_retry"),
    path("b/<int:pk>/profile/", views.business_profile, name="business_profile"),
    path("b/<int:pk>/params/", views.business_params, name="business_params"),
    path("b/<int:pk>/params/groups/", views.business_params_groups, name="business_params_groups"),
    path("b/<int:pk>/preview/", views.business_preview, name="business_preview"),
    path("b/<int:pk>/quick/", views.business_quick, name="business_quick"),
    path("b/<int:pk>/tracking/", views.business_tracking, name="business_tracking"),
    path("b/<int:pk>/advertiser/", views.business_advertiser, name="business_advertiser"),
]
