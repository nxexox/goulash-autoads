from django.urls import path

from . import views

urlpatterns = [
    path("b/<int:pk>/results/", views.results, name="business_results"),
    path("b/<int:pk>/results/refresh/", views.refresh, name="business_results_refresh"),
    path("b/<int:pk>/results/sale/", views.add_sale, name="business_add_sale"),
]
