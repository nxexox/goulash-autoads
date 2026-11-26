from django.urls import path

from . import views

urlpatterns = [
    path("spend/", views.spend, name="spend"),
    path("b/<int:pk>/sim/status/", views.sim_status, name="sim_status"),
    path("b/<int:pk>/sim/stop/", views.sim_stop, name="sim_stop"),
    path("b/<int:pk>/simulate/", views.simulate, name="business_simulate"),
    path("b/<int:pk>/simulate/status/", views.simulate_status, name="business_simulate_status"),
    path("b/<int:pk>/results/", views.results, name="business_results"),
    path("b/<int:pk>/results/refresh/", views.refresh, name="business_results_refresh"),
    path("b/<int:pk>/results/sale/", views.add_sale, name="business_add_sale"),
]
