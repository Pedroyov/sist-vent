from decimal import Decimal

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models


class MetaVenta(models.Model):
    """Lo que el negocio quiere vender en un mes (ventas y cuotas cobradas). Vale también para los meses siguientes hasta
    que se ponga otra. Lógica: reportes/metas.py."""

    anio = models.PositiveSmallIntegerField("año")
    mes = models.PositiveSmallIntegerField()
    monto = models.DecimalField(max_digits=12, decimal_places=2, validators=[MinValueValidator(Decimal("1"))])
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    actualizada = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "meta de ventas"
        verbose_name_plural = "metas de ventas"
        ordering = ["-anio", "-mes"]
        constraints = [models.UniqueConstraint(fields=["anio", "mes"], name="meta_unica_por_mes")]

    def __str__(self):
        return f"Meta {self.mes:02d}/{self.anio}: S/ {self.monto}"
