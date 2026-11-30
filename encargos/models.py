"""Encargos: pedidos con fecha de entrega y adelanto (pastelería, confección, librería) y órdenes de servicio (taller,
servicio técnico, lavandería, costura).

Los dos funcionan igual: se toman con los productos o servicios acordados y su precio, se cobra un adelanto (entra a la
caja como cualquier cobro) y al entregar se registra la venta por el total, pagada en parte con lo adelantado
(método «Adelanto», que no vuelve a entrar a la caja) y el resto como se cobre. Nada se borra: cancelar deja el encargo
con su motivo.
"""
from decimal import Decimal

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models
from django.utils import timezone

CERO = Decimal("0")


class Encargo(models.Model):
    class Tipo(models.TextChoices):
        PEDIDO = "PED", "Pedido"
        SERVICIO = "SER", "Orden de servicio"

    class Estado(models.TextChoices):
        PENDIENTE = "PEN", "Recibido"
        PROCESO = "PRO", "En proceso"
        LISTO = "LIS", "Listo"
        ENTREGADO = "ENT", "Entregado"
        CANCELADO = "CAN", "Cancelado"

    tipo = models.CharField(max_length=3, choices=Tipo.choices, default=Tipo.PEDIDO)
    numero = models.PositiveIntegerField()
    estado = models.CharField(max_length=3, choices=Estado.choices, default=Estado.PENDIENTE, db_index=True)
    cliente = models.ForeignKey("clientes.Cliente", on_delete=models.PROTECT, null=True, blank=True, related_name="encargos")
    nombre = models.CharField("cliente", max_length=150)
    telefono = models.CharField("celular", max_length=20, blank=True)
    fecha_entrega = models.DateField("fecha de entrega", db_index=True)
    hora_entrega = models.TimeField("hora", null=True, blank=True)
    nota = models.CharField("nota", max_length=300, blank=True)
    # Orden de servicio: qué se recibe y en qué estado
    equipo = models.CharField("equipo o prenda", max_length=150, blank=True)
    detalle = models.TextField("cómo se recibe", max_length=1000, blank=True)
    tecnico = models.ForeignKey("personal.Persona", on_delete=models.SET_NULL, null=True, blank=True, related_name="encargos",
                                verbose_name="quién lo hace")
    total = models.DecimalField(max_digits=12, decimal_places=2, default=CERO)
    creado = models.DateTimeField(default=timezone.now)
    creado_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    listo_en = models.DateTimeField(null=True, blank=True)
    entregado_en = models.DateTimeField(null=True, blank=True)
    venta = models.ForeignKey("ventas.Venta", on_delete=models.PROTECT, null=True, blank=True, related_name="encargos")
    cancelado_en = models.DateTimeField(null=True, blank=True)
    cancelado_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    motivo_cancelacion = models.CharField(max_length=200, blank=True)
    adelanto_retenido = models.BooleanField(default=False, help_text="Al cancelar, el negocio se quedó con el adelanto.")

    class Meta:
        verbose_name = "encargo"
        verbose_name_plural = "encargos"
        ordering = ["fecha_entrega", "hora_entrega", "id"]
        constraints = [models.UniqueConstraint(fields=["tipo", "numero"], name="encargo_numero_unico")]

    def __str__(self):
        return f"{self.numero_str} · {self.nombre}"

    @property
    def prefijo(self):
        return "PE" if self.tipo == self.Tipo.PEDIDO else "OS"

    @property
    def numero_str(self):
        return f"{self.prefijo}-{self.numero:05d}"

    @property
    def es_servicio(self):
        return self.tipo == self.Tipo.SERVICIO

    @property
    def modulo(self):
        return "ordenes" if self.es_servicio else "pedidos"

    @property
    def abierto(self):
        return self.estado in (self.Estado.PENDIENTE, self.Estado.PROCESO, self.Estado.LISTO)

    @property
    def adelantado(self):
        if hasattr(self, "_adelantado"):
            return self._adelantado
        return sum((a.monto for a in self.adelantos.all() if not a.anulado), CERO)

    @property
    def saldo(self):
        return max(CERO, self.total - self.adelantado)

    def atrasado(self, hoy=None):
        return self.abierto and self.estado != self.Estado.LISTO and self.fecha_entrega < (hoy or timezone.localdate())


class EncargoItem(models.Model):
    encargo = models.ForeignKey(Encargo, on_delete=models.CASCADE, related_name="items")
    variante = models.ForeignKey("productos.Variante", on_delete=models.PROTECT, related_name="+")
    descripcion = models.CharField(max_length=200)
    detalle = models.CharField("detalle", max_length=150, blank=True, help_text="Dedicatoria, medidas, color…")
    cantidad = models.DecimalField(max_digits=10, decimal_places=3, validators=[MinValueValidator(Decimal("0.001"))])
    precio = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(CERO)])
    subtotal = models.DecimalField(max_digits=12, decimal_places=2)

    class Meta:
        verbose_name = "producto del encargo"
        verbose_name_plural = "productos del encargo"
        ordering = ["id"]


class Adelanto(models.Model):
    """Dinero que el cliente deja a cuenta. Entra a la caja abierta de quien lo cobra (como un pago de fiado)."""

    encargo = models.ForeignKey(Encargo, on_delete=models.PROTECT, related_name="adelantos")
    fecha = models.DateTimeField(default=timezone.now)
    monto = models.DecimalField(max_digits=12, decimal_places=2, validators=[MinValueValidator(Decimal("0.01"))])
    metodo = models.CharField("método", max_length=3)
    referencia = models.CharField(max_length=60, blank=True)
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    sesion_caja = models.ForeignKey("caja.SesionCaja", on_delete=models.PROTECT, null=True, blank=True, related_name="adelantos")
    anulado = models.BooleanField(default=False)
    anulado_en = models.DateTimeField(null=True, blank=True)
    anulado_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    motivo_anulacion = models.CharField(max_length=200, blank=True)

    class Meta:
        verbose_name = "adelanto"
        verbose_name_plural = "adelantos"
        ordering = ["fecha", "id"]
        indexes = [models.Index(fields=["fecha"])]

    def __str__(self):
        return f"Adelanto {self.numero} · {self.encargo}"

    @property
    def numero(self):
        return f"A-{self.pk:06d}"

    def get_metodo_display(self):
        from ventas.models import MetodoPago

        return dict(MetodoPago.choices).get(self.metodo, self.metodo)
