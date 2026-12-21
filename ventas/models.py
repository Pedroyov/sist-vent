from decimal import Decimal

from django.conf import settings
from django.db import models
from django.utils import timezone

CERO = Decimal("0")


class Correlativo(models.Model):
    """Contador para numerar documentos sin saltos ni repetidos (se bloquea la fila al usarlo)."""

    nombre = models.CharField(max_length=30, unique=True)
    ultimo = models.PositiveIntegerField(default=0)

    def __str__(self):
        return f"{self.nombre}: {self.ultimo}"

    @classmethod
    def siguiente(cls, nombre):
        """Debe llamarse dentro de transaction.atomic()."""
        c, _ = cls.objects.select_for_update().get_or_create(nombre=nombre)
        c.ultimo += 1
        c.save(update_fields=["ultimo"])
        return c.ultimo


class MetodoPago(models.TextChoices):
    EFECTIVO = "EFE", "Efectivo"
    YAPE = "YAP", "Yape"
    PLIN = "PLI", "Plin"
    TARJETA = "TAR", "Tarjeta"
    TRANSFERENCIA = "TRA", "Transferencia"
    CREDITO = "CRE", "Fiado"
    SALDO = "SAL", "Saldo a favor"  # dinero que el cliente ya dejó antes (clientes.saldo): no entra a la caja ni al banco
    ADELANTO = "ADE", "Adelanto"  # lo que dejó a cuenta de un pedido u orden (encargos): ya entró a la caja al recibirlo


NO_ES_DINERO = (MetodoPago.CREDITO, MetodoPago.SALDO, MetodoPago.ADELANTO)  # al vender, no entra dinero por estos métodos


class Venta(models.Model):
    class Estado(models.TextChoices):
        PAGADA = "PAG", "Pagada"
        ANULADA = "ANU", "Anulada"

    numero = models.PositiveIntegerField("número", unique=True)
    fecha = models.DateTimeField(default=timezone.now, db_index=True)
    estado = models.CharField(max_length=3, choices=Estado.choices, default=Estado.PAGADA)
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="ventas",
                                verbose_name="vendedor")
    atendio = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
                                verbose_name="mozo", help_text="Quien atendió la mesa (si no es quien cobró).")
    atendio_persona = models.ForeignKey("personal.Persona", on_delete=models.SET_NULL, null=True, blank=True, related_name="ventas_atendidas",
                                        verbose_name="atendió", help_text="Persona del personal que atendió al cliente (función «Quién atendió»).")
    sesion_caja = models.ForeignKey("caja.SesionCaja", on_delete=models.PROTECT, null=True, blank=True,
                                    related_name="ventas", verbose_name="caja")
    cliente = models.ForeignKey("clientes.Cliente", on_delete=models.PROTECT, null=True, blank=True, related_name="ventas")
    cliente_nombre = models.CharField("cliente", max_length=150, blank=True)
    cliente_documento = models.CharField("DNI / RUC", max_length=11, blank=True)
    subtotal = models.DecimalField(max_digits=12, decimal_places=2)
    descuento = models.DecimalField(max_digits=12, decimal_places=2, default=CERO)
    descuento_motivo = models.CharField("motivo del descuento", max_length=120, blank=True)
    descuento_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
                                      verbose_name="autorizó el descuento")
    total = models.DecimalField(max_digits=12, decimal_places=2)
    propina = models.DecimalField(max_digits=12, decimal_places=2, default=CERO,
                                  help_text="No es parte de la venta: se cobra aparte y va en los pagos.")
    recibido = models.DecimalField("efectivo recibido", max_digits=12, decimal_places=2, null=True, blank=True)
    vuelto = models.DecimalField(max_digits=12, decimal_places=2, default=CERO)
    nota = models.CharField(max_length=200, blank=True)
    token = models.CharField(max_length=40, unique=True, null=True, blank=True,
                             help_text="Evita registrar dos veces la misma venta si se pulsa dos veces «Cobrar».")
    anulada_en = models.DateTimeField(null=True, blank=True)
    anulada_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                    related_name="+")
    motivo_anulacion = models.CharField("motivo", max_length=200, blank=True)
    cliente_celular = models.CharField("celular del cliente", max_length=15, blank=True,
                                       help_text="Para mandarle su boleta o factura por WhatsApp.")
    # Boleta o factura que el negocio hace aparte (sin el módulo de facturación): la venta queda como nota de venta
    # y aquí se anota lo que pidió el cliente, hasta que se hace y se le envía.
    pide_comprobante = models.CharField("pidió", max_length=1, blank=True, choices=[("B", "Boleta"), ("F", "Factura")])
    cliente_direccion = models.CharField("dirección fiscal", max_length=200, blank=True)
    comprobante_aparte = models.CharField("N° del comprobante hecho aparte", max_length=30, blank=True)
    comprobante_aparte_en = models.DateTimeField(null=True, blank=True)
    comprobante_aparte_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                               related_name="+", verbose_name="lo hizo")
    comision_pct = models.DecimalField("comisión (%) de quien atendió", max_digits=5, decimal_places=2, null=True, blank=True,
                                       help_text="El % que tenía al vender: si luego cambia, las ventas pasadas no se recalculan.")

    class Meta:
        verbose_name = "venta"
        verbose_name_plural = "ventas"
        ordering = ["-fecha", "-numero"]

    def __str__(self):
        return f"Venta {self.numero_str}"

    def save(self, *args, **kwargs):
        """Guarda el % de comisión de quien atendió al crear la venta o al cambiar quién atendió (PE-02)."""
        campos = kwargs.get("update_fields")
        if (campos is None and self.pk is None) or (campos is not None and {"atendio", "atendio_persona"} & set(campos)):
            self.comision_pct = self._pct_de_quien_atendio()
            if campos is not None:
                kwargs["update_fields"] = [*campos, "comision_pct"]
        super().save(*args, **kwargs)

    def _pct_de_quien_atendio(self):
        from personal.models import Persona

        if self.atendio_persona_id:
            return Persona.objects.filter(pk=self.atendio_persona_id).values_list("comision", flat=True).first()
        if self.atendio_id:
            return Persona.objects.filter(usuario_id=self.atendio_id).values_list("comision", flat=True).first()
        return None

    @property
    def numero_str(self):
        return f"{self.numero:06d}"

    @property
    def comprobante_por_hacer(self):
        return bool(self.pide_comprobante) and not self.comprobante_aparte_en and not self.anulada

    @property
    def anulada(self):
        return self.estado == self.Estado.ANULADA

    @property
    def fiado(self):
        return sum((p.monto for p in self.pagos.all() if p.metodo == MetodoPago.CREDITO), CERO)

    @property
    def ganancia(self):
        return self.total - self.costo_total

    @property
    def costo_total(self):
        return sum((i.costo_unitario * i.cantidad for i in self.items.all() if i.costo_unitario is not None), CERO)


class VentaItem(models.Model):
    venta = models.ForeignKey(Venta, on_delete=models.CASCADE, related_name="items")
    variante = models.ForeignKey("productos.Variante", on_delete=models.PROTECT, related_name="ventas")
    descripcion = models.CharField(max_length=240, help_text="Nombre al momento de la venta (por si luego cambia).")
    cantidad = models.DecimalField(max_digits=12, decimal_places=3)
    precio_unitario = models.DecimalField(max_digits=10, decimal_places=2)
    precio_lista = models.DecimalField(max_digits=10, decimal_places=2, help_text="Precio del catálogo en ese momento.")
    precio_regla = models.CharField(max_length=60, blank=True, help_text="Por qué tuvo ese precio: «Precio por cantidad», «Precio Mayorista».")
    promo = models.ForeignKey("productos.Promocion", on_delete=models.PROTECT, null=True, blank=True, related_name="items_vendidos")
    promo_descuento = models.DecimalField("rebaja de la promoción", max_digits=12, decimal_places=2, default=Decimal("0"),
                                          help_text="Ya está restada del subtotal de la línea.")
    costo_unitario = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    subtotal = models.DecimalField(max_digits=12, decimal_places=2)
    opciones = models.JSONField(default=list, blank=True, help_text="Opciones elegidas (término, adicionales…) como estaban al vender.")
    cortesia = models.BooleanField("cortesía", default=False)
    cortesia_motivo = models.CharField(max_length=120, blank=True)
    cortesia_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")

    class Meta:
        verbose_name = "ítem de venta"
        verbose_name_plural = "ítems de venta"
        ordering = ["id"]

    def __str__(self):
        return f"{self.cantidad} × {self.descripcion}"

    @property
    def importe_bruto(self):
        """Antes de la promoción (para el ticket: la línea y debajo la rebaja)."""
        return self.subtotal + self.promo_descuento

    @property
    def precio_cambiado(self):
        return self.precio_unitario != self.precio_lista


class Pago(models.Model):
    venta = models.ForeignKey(Venta, on_delete=models.CASCADE, related_name="pagos")
    metodo = models.CharField("método", max_length=3, choices=MetodoPago.choices)
    monto = models.DecimalField(max_digits=12, decimal_places=2, help_text="Lo que se queda el negocio (sin el vuelto).")
    referencia = models.CharField(max_length=60, blank=True, help_text="N° de operación de Yape, voucher, etc.")

    class Meta:
        verbose_name = "pago"
        verbose_name_plural = "pagos"
        ordering = ["id"]

    def __str__(self):
        return f"{self.get_metodo_display()} {self.monto}"


class Conciliacion(models.Model):
    """Lo que el sistema dice que entró por un método electrónico en un día, frente a lo que muestra el banco o la app.
    La lógica está en ventas/conciliacion.py."""
    fecha = models.DateField(db_index=True)
    metodo = models.CharField("método", max_length=3, choices=MetodoPago.choices)
    sistema = models.DecimalField("según el sistema", max_digits=12, decimal_places=2)
    banco = models.DecimalField("según el banco", max_digits=12, decimal_places=2)
    diferencia = models.DecimalField(max_digits=12, decimal_places=2)
    nota = models.CharField(max_length=200, blank=True)
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", verbose_name="concilió")
    creado = models.DateTimeField(default=timezone.now)

    class Meta:
        verbose_name = "conciliación"
        verbose_name_plural = "conciliaciones"
        ordering = ["-fecha", "metodo"]
        constraints = [models.UniqueConstraint(fields=["fecha", "metodo"], name="una_conciliacion_por_dia_y_metodo")]

    def __str__(self):
        return f"{self.get_metodo_display()} {self.fecha:%d/%m/%Y}"


class NoLlego(models.Model):
    """Un cobro electrónico registrado que no aparece en el banco (captura falsa, se canceló, error de monto).
    Cuenta como faltante de quien lo cobró. No se borra la venta: se marca aquí."""
    class Tipo(models.TextChoices):
        VENTA = "venta", "Venta"
        ABONO = "abono", "Pago de fiado"
        CUOTA = "cuota", "Pago de cuotas"
        ADELANTO = "adela", "Adelanto de encargo"

    conciliacion = models.ForeignKey(Conciliacion, on_delete=models.PROTECT, related_name="no_llegaron")
    tipo = models.CharField(max_length=5, choices=Tipo.choices)
    objeto_id = models.PositiveIntegerField(help_text="Id del pago (ventas.Pago, clientes.Abono o cobranzas.Pago).")
    descripcion = models.CharField(max_length=120)
    monto = models.DecimalField(max_digits=12, decimal_places=2)
    cobro = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, related_name="+", verbose_name="cobró")
    marcado_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    marcado_en = models.DateTimeField(default=timezone.now)

    class Meta:
        verbose_name = "cobro que no llegó"
        verbose_name_plural = "cobros que no llegaron"
        constraints = [models.UniqueConstraint(fields=["tipo", "objeto_id"], name="no_llego_una_vez")]


class Devolucion(models.Model):
    """Productos que el cliente devuelve de una venta (una parte o todo lo que queda). La venta no se toca: lo devuelto
    vuelve al stock (o sale como merma), el dinero se devuelve y, si hubo boleta o factura, se emite nota de crédito
    parcial. La lógica está en ventas/devoluciones.py."""
    class Reembolso(models.TextChoices):
        CAJA = "CAJ", "Efectivo de mi caja"
        FUERA = "FUE", "Yape o transferencia (fuera de caja)"
        DEUDA = "DEU", "Se descuenta de su deuda (fiado)"
        SALDO = "SAL", "Queda como saldo a favor del cliente"

    venta = models.ForeignKey(Venta, on_delete=models.PROTECT, related_name="devoluciones")
    fecha = models.DateTimeField(default=timezone.now, db_index=True)
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", verbose_name="devolvió")
    autorizo = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    motivo = models.CharField(max_length=200)
    total = models.DecimalField(max_digits=12, decimal_places=2)
    reembolso = models.CharField("cómo se devolvió el dinero", max_length=3, choices=Reembolso.choices)
    movimiento = models.ForeignKey("caja.MovimientoCaja", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    abono = models.ForeignKey("clientes.Abono", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    nota_credito = models.ForeignKey("facturacion.Comprobante", on_delete=models.PROTECT, null=True, blank=True, related_name="devoluciones")

    class Meta:
        verbose_name = "devolución"
        verbose_name_plural = "devoluciones"
        ordering = ["-fecha", "-id"]

    def __str__(self):
        return f"Devolución {self.numero} de la venta {self.venta.numero_str}"

    @property
    def numero(self):
        return f"D-{self.pk:06d}"


class DevolucionItem(models.Model):
    devolucion = models.ForeignKey(Devolucion, on_delete=models.CASCADE, related_name="items")
    item = models.ForeignKey(VentaItem, on_delete=models.PROTECT, related_name="devoluciones")
    cantidad = models.DecimalField(max_digits=12, decimal_places=3)
    importe = models.DecimalField(max_digits=12, decimal_places=2, help_text="Lo que se devuelve por esta línea (con su parte del descuento).")
    costo_unitario = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    al_stock = models.BooleanField("vuelve al stock", default=True, help_text="Desmarcado: llegó dañado y sale como merma.")

    class Meta:
        verbose_name = "producto devuelto"
        verbose_name_plural = "productos devueltos"
        ordering = ["id"]


class PedidoCaja(models.Model):
    """Nota de pedido para caja (función «Vendedor envía a caja»): la vendedora arma la venta sin cobrar y la envía;
    la cajera la carga con su número (P-012) y la cobra. No mueve stock ni dinero: eso pasa al cobrarla."""

    class Estado(models.TextChoices):
        PENDIENTE = "PEN", "Por cobrar"
        COBRADO = "COB", "Cobrado"
        CANCELADO = "CAN", "Cancelado"

    fecha = models.DateField(default=timezone.localdate)
    numero = models.PositiveIntegerField()
    creado = models.DateTimeField(auto_now_add=True)
    vendedor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="pedidos_caja")
    items = models.JSONField(default=list, help_text="Las líneas como las arma Vender (producto, cantidad, opciones).")
    total = models.DecimalField(max_digits=12, decimal_places=2, default=0, help_text="Al enviarlo (en caja se vuelve a calcular).")
    nota = models.CharField(max_length=120, blank=True)
    estado = models.CharField(max_length=3, choices=Estado.choices, default=Estado.PENDIENTE)
    venta = models.OneToOneField(Venta, on_delete=models.SET_NULL, null=True, blank=True, related_name="pedido_caja")
    cerrado_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    cerrado_en = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = "pedido para caja"
        verbose_name_plural = "pedidos para caja"
        ordering = ["-fecha", "-numero"]
        constraints = [models.UniqueConstraint(fields=["fecha", "numero"], name="pedido_caja_numero_por_dia")]

    def __str__(self):
        return self.codigo

    @property
    def codigo(self):
        return f"P-{self.numero:03d}"

    @property
    def vencido(self):
        """Lo que nadie cobró el día que se envió ya no se cobra (el cliente se fue)."""
        return self.estado == self.Estado.PENDIENTE and self.fecha < timezone.localdate()

    @property
    def estado_texto(self):
        return "Vencido" if self.vencido else self.get_estado_display()
