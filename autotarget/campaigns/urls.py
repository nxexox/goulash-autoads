from django.urls import path

from . import views

urlpatterns = [
    path("b/<int:pk>/create/", views.create, name="business_create"),
    path("b/<int:pk>/campaign/", views.campaign, name="business_campaign"),
    path("b/<int:pk>/campaign/<str:name>/", views.action, name="business_action"),
]
