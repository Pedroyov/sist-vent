from django.urls import path

from . import views
from . import views_clases as vc

app_name = "cobranzas"

urlpatterns = [
    path("", views.inicio, name="inicio"),
    path("buscar/", views.buscar, name="buscar"),
    path("inscritos/", views.inscritos, name="inscritos"),
    path("inscribir/", views.nueva_inscripcion, name="inscribir"),
    path("inscripcion/<int:pk>/editar/", views.editar_inscripcion, name="editar_inscripcion"),
    path("inscripcion/<int:pk>/carne/", views.carne, name="carne"),
    path("inscripcion/<int:pk>/congelar/", views.congelar_vista, name="congelar"),
    path("inscripcion/<int:pk>/<str:accion>/", views.accion_inscripcion, name="accion_inscripcion"),
    path("cuota/<int:pk>/<str:accion>/", views.accion_cuota, name="accion_cuota"),
    path("cliente/<int:pk>/", views.cuenta, name="cuenta"),
    path("cliente/<int:pk>/cobrar/", views.cobrar_vista, name="cobrar"),
    path("recibo/<int:pk>/", views.recibo, name="recibo"),
    path("recibo/<int:pk>/imagen/", views.recibo_imagen, name="recibo_imagen"),
    path("recibo/<int:pk>/anular/", views.anular, name="anular"),
    path("morosos/", views.morosos, name="morosos"),
    path("ya-no-vienen/", views.ausentes, name="ausentes"),
    path("planes/", views.planes, name="planes"),
    path("planes/nuevo/", views.plan_form, name="plan_nuevo"),
    path("planes/<int:pk>/", views.plan_form, name="plan_editar"),
    path("configurar/", views.configurar, name="configurar"),
    path("reporte/", views.reporte, name="reporte"),
    path("ingreso/", views.ingreso, name="ingreso"),
    path("ingreso/<int:pk>/", views.ingreso_registrar, name="ingreso_registrar"),
    path("clases/", vc.lista, name="clases"),
    path("clases/nueva/", vc.form, name="clase_nueva"),
    path("clases/<int:pk>/", vc.clase, name="clase"),
    path("clases/<int:pk>/editar/", vc.form, name="clase_editar"),
    path("sesion/<int:pk>/", views.sesion, name="sesion"),
    path("congelamiento/<int:pk>/terminar/", views.descongelar_vista, name="descongelar"),
]
