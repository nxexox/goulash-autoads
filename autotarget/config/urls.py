from django.conf import settings
from django.contrib import admin
from django.http import HttpResponse
from django.urls import include, path, re_path
from django.views.generic import TemplateView
from django.views.static import serve

urlpatterns = [
    path("admin/", admin.site.urls),
    path("healthz", lambda request: HttpResponse("ok"), name="healthz"),
    *(
        path(
            f"{page}/",
            TemplateView.as_view(template_name=f"site/{page}.html", extra_context={"page": page}),
            name=f"site_{page}",
        )
        for page in ("how", "budget", "faq")  # the public site's pages; the front page is businesses.views.home
    ),
    path("", include("autotarget.accounts.urls")),
    path("", include("autotarget.businesses.urls")),
    path("", include("autotarget.campaigns.urls")),
    path("", include("autotarget.stats.urls")),
    re_path(r"^media/(?P<path>.*)$", serve, {"document_root": settings.MEDIA_ROOT}),
]
