from django.urls import path

from . import views

app_name = "reportes"

urlpatterns = [
    path("", views.inicio, name="inicio"),
    path("dinero/", views.dinero, name="dinero"),
    path("capital/", views.capital, name="capital"),
    path("meta/", views.meta, name="meta"),
    path("<slug:clave>/", views.seccion, name="seccion"),
]
