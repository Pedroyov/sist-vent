from django.urls import path

from . import views

app_name = "encargos"

urlpatterns = [
    path("<int:pk>/", views.detalle, name="detalle"),
    path("<int:pk>/editar/", views.form, name="editar"),
    path("<int:pk>/adelanto/", views.adelanto, name="adelanto"),
    path("<int:pk>/estado/", views.estado, name="estado"),
    path("<int:pk>/entregar/", views.entregar, name="entregar"),
    path("<int:pk>/cancelar/", views.cancelar, name="cancelar"),
    path("<int:pk>/garantia/", views.garantia, name="garantia"),
    path("<int:pk>/a-pedido/", views.a_pedido, name="a_pedido"),
    path("<int:pk>/recepcion/", views.recepcion, name="recepcion"),
    path("adelantos/<int:pk>/anular/", views.anular_adelanto, name="anular_adelanto"),
    path("<str:clase>/", views.lista, name="lista"),
    path("<str:clase>/nuevo/", views.form, name="nuevo"),
]
