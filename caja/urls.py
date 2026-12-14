from django.urls import path

from . import views, views_bienes

app_name = "caja"

urlpatterns = [
    path("", views.mi_caja, name="mi_caja"),
    path("historial/", views.historial, name="historial"),
    path("gastos/", views.lista_gastos, name="gastos"),
    path("gastos/nuevo/", views.gasto_nuevo, name="gasto_nuevo"),
    path("gastos/<int:pk>/anular/", views.gasto_anular, name="gasto_anular"),
    path("gastos/<int:pk>/tipo/", views.gasto_tipo, name="gasto_tipo"),
    path("gastos/tipos/", views.tipos_gasto, name="tipos_gasto"),
    path("bienes/", views_bienes.lista, name="bienes"),
    path("bienes/nuevo/", views_bienes.nuevo, name="bien_nuevo"),
    path("bienes/<int:pk>/", views_bienes.detalle, name="bien"),
    path("bienes/<int:pk>/editar/", views_bienes.editar, name="bien_editar"),
    path("bienes/<int:pk>/mantenimiento/", views_bienes.mantenimiento, name="bien_mantenimiento"),
    path("bienes/<int:pk>/baja/", views_bienes.baja, name="bien_baja"),
    path("bienes/<int:pk>/anular/", views_bienes.anular, name="bien_anular"),
    path("cajas/", views.puntos, name="puntos"),
    path("cajas/<int:pk>/", views.punto_editar, name="punto_editar"),
    path("<int:pk>/", views.sesion, name="sesion"),
    path("<int:pk>/cerrar/", views.cerrar_caja, name="cerrar"),
    path("<int:pk>/corregir/", views.corregir, name="corregir"),
    path("<int:pk>/reabrir/", views.reabrir_caja, name="reabrir"),
    path("<int:pk>/salida-olvidada/", views.agregar_salida, name="salida_olvidada"),
    path("<int:pk>/imprimir/", views.imprimir, name="imprimir"),
    path("<int:pk>/ingreso/", views.nuevo_movimiento, {"tipo": "ingreso"}, name="ingreso"),
    path("<int:pk>/egreso/", views.nuevo_movimiento, {"tipo": "egreso"}, name="egreso"),
]
