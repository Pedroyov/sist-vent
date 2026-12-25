from django.urls import path

from . import views

app_name = "citas"

urlpatterns = [
    path("", views.agenda, name="agenda"),
    path("nueva/", views.formulario, name="nueva"),
    path("horarios/", views.horarios, name="horarios"),
    path("mi-agenda/", views.mi_agenda, name="mi_agenda"),
    path("personal/<int:pk>/ausencia/", views.ausencia, name="ausencia"),
    path("ausencia/<int:pk>/borrar/", views.ausencia_borrar, name="ausencia_borrar"),
    path("configurar/", views.configurar, name="configurar"),
    path("recordar/", views.recordar, name="recordar"),
    path("ahora/", views.ahora, name="ahora"),
    path("ahora/atender/", views.ahora_atender, name="ahora_atender"),
    path("ahora/espera/", views.espera_anotar, name="espera_anotar"),
    path("ahora/espera/<int:pk>/quitar/", views.espera_quitar, name="espera_quitar"),
    path("registrar/", views.registrar, name="registrar"),
    path("por-cobrar/", views.por_cobrar, name="por_cobrar"),
    path("por-cobrar/ya-cobrado/", views.cobrada_aparte, name="cobrada_aparte"),
    path("por-cobrar/<int:pk>/paquete/", views.con_paquete, name="con_paquete"),
    path("por-cobrar/<int:cuenta>/", views.cuenta, name="cuenta"),
    path("por-cobrar/quitar/<int:pk>/", views.cuenta_quitar, name="cuenta_quitar"),
    path("<int:pk>/", views.detalle, name="detalle"),
    path("<int:pk>/editar/", views.formulario, name="editar"),
    path("<int:pk>/<str:accion>/", views.accion, name="accion"),
]
