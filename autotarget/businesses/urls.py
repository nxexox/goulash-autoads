from django.urls import path

from . import site_views, views

urlpatterns = [
    path("", views.home, name="business_list"),
    path("todo/hide/", views.hide_todo, name="hide_todo"),
    path("new/", views.business_new, name="business_new"),
    path("regions/", views.region_search, name="region_search"),
    path("b/<int:pk>/", views.business_detail, name="business_detail"),
    path("b/<int:pk>/progress/", views.business_progress, name="business_progress"),
    path("b/<int:pk>/retry/", views.business_retry, name="business_retry"),
    path("b/<int:pk>/profile/", views.business_profile, name="business_profile"),
    path("b/<int:pk>/refresh/", views.business_refresh, name="business_refresh"),
    path("b/<int:pk>/stale/", views.business_stale, name="business_stale"),
    path("b/<int:pk>/history/<str:kind>/", views.history_panel, name="business_history"),
    path(
        "b/<int:pk>/history/<str:kind>/<int:version_id>/restore/",
        views.history_restore,
        name="business_history_restore",
    ),
    path("b/<int:pk>/params/", views.business_params, name="business_params"),
    path("b/<int:pk>/params/groups/", views.business_params_groups, name="business_params_groups"),
    path("b/<int:pk>/preview/", views.business_preview, name="business_preview"),
    path("b/<int:pk>/site-check/", site_views.site_check, name="business_site_check"),
    path("b/<int:pk>/site-check/home/<int:cluster_id>/", site_views.site_check_home, name="business_site_check_home"),
    path("b/<int:pk>/ads/status/", views.business_ads_status, name="business_ads_status"),
    path("b/<int:pk>/jobs/wait/", views.business_jobs_wait, name="business_jobs_wait"),
    path("b/<int:pk>/ads/write/", views.business_write_ads, name="business_write_ads"),
    path("b/<int:pk>/mode/", views.business_mode, name="business_mode"),
    path("b/<int:pk>/delete/", views.business_delete, name="business_delete"),
    path("b/<int:pk>/tracking/", views.business_tracking, name="business_tracking"),
    path("b/<int:pk>/advertiser/", views.business_advertiser, name="business_advertiser"),
]
