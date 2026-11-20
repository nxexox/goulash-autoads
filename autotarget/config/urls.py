from django.contrib import admin
from django.http import HttpResponse
from django.urls import include, path

urlpatterns = [
    path("admin/", admin.site.urls),
    path("healthz", lambda request: HttpResponse("ok"), name="healthz"),
    path("", include("autotarget.accounts.urls")),
    path("", include("autotarget.businesses.urls")),
    path("", include("autotarget.campaigns.urls")),
    path("", include("autotarget.stats.urls")),
]
