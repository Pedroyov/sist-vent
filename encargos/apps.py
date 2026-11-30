from django.apps import AppConfig


class EncargosConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "encargos"
    verbose_name = "Pedidos y órdenes de servicio"

    def ready(self):
        from ventas.senales import venta_anulada

        from .servicios import al_anular_venta

        venta_anulada.connect(al_anular_venta, dispatch_uid="encargos_venta_anulada")
