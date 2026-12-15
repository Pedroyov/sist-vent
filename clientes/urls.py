from django.urls import path

from . import views

app_name = "clientes"

urlpatterns = [
    path("", views.lista, name="lista"),
    path("nuevo/", views.form, name="nuevo"),
    path("buscar/", views.buscar, name="buscar"),
    path("celular/", views.celular, name="celular"),
    path("sugerir/", views.sugerir, name="sugerir"),
    path("no-vuelven/", views.no_vuelven, name="no_vuelven"),
    path("cumpleanos/", views.cumpleanos, name="cumpleanos"),
    path("<int:pk>/saludar/", views.saludar, name="saludar"),
    path("<int:pk>/", views.detalle, name="detalle"),
    path("<int:pk>/editar/", views.form, name="editar"),
    path("<int:pk>/pagar/", views.abonar, name="abonar"),
    path("<int:pk>/incobrable/", views.incobrable, name="incobrable"),
    path("<int:pk>/saldo/devolver/", views.devolver_saldo, name="devolver_saldo"),
    path("<int:pk>/ficha/", views.ficha, name="ficha"),
    path("<int:pk>/imprimir/", views.imprimir, name="imprimir"),
    path("pagos/<int:pk>/anular/", views.anular, name="anular_abono"),
]
