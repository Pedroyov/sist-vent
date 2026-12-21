"""Metas de venta por mes: la meta vigente, el avance y el ritmo que falta. Única puerta.

La meta de un mes es la que se puso para ese mes o, si no se puso, la última de antes (se arrastra). Lo vendido es el ingreso
del mes: ventas − devoluciones + cuotas cobradas (`reportes.servicios._cifras`)."""
import calendar
from decimal import ROUND_HALF_UP, Decimal

from django.db.models import Q
from django.utils import timezone

CERO = Decimal("0")
CENT = Decimal("0.01")
MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "setiembre", "octubre", "noviembre", "diciembre"]


def meta_de(anio, mes):
    """El monto de la meta vigente para ese mes (o None)."""
    from .models import MetaVenta

    m = MetaVenta.objects.filter(Q(anio__lt=anio) | Q(anio=anio, mes__lte=mes)).order_by("-anio", "-mes").first()
    return m.monto if m else None


def metas_de(meses):
    """{(año, mes): monto} para varios meses [(año, mes)], con una sola consulta."""
    from .models import MetaVenta

    todas = list(MetaVenta.objects.order_by("anio", "mes").values_list("anio", "mes", "monto"))
    resultado = {}
    for a, m in meses:
        vigente = None
        for x_a, x_m, monto in todas:
            if (x_a, x_m) <= (a, m):
                vigente = monto
        resultado[(a, m)] = vigente
    return resultado


def poner(anio, mes, monto, usuario):
    from core.bitacora import anotar

    from .models import MetaVenta

    m, _ = MetaVenta.objects.update_or_create(anio=anio, mes=mes, defaults={"monto": monto, "usuario": usuario})
    anotar("meta.cambio", f"Meta de ventas de {MESES[mes - 1]} {anio}: S/ {monto:,.2f}", objeto=m, usuario=usuario)
    return m


def avance(hoy=None):
    """El mes en curso frente a su meta, o None si no hay meta: {meta, vendido, pct, falta, dias_quedan, por_dia, proyeccion,
    va_bien, mes}. `por_dia` es lo que hay que vender cada día que queda (contando hoy) para llegar."""
    from .servicios import _cifras

    hoy = hoy or timezone.localdate()
    meta = meta_de(hoy.year, hoy.month)
    if not meta:
        return None
    vendido = _cifras(hoy.replace(day=1), hoy)["total"]
    dias_mes = calendar.monthrange(hoy.year, hoy.month)[1]
    quedan = dias_mes - hoy.day + 1
    falta = max(CERO, meta - vendido)
    proyeccion = (vendido / hoy.day * dias_mes).quantize(CENT, ROUND_HALF_UP)
    return {"meta": meta, "vendido": vendido, "pct": int(vendido * 100 / meta) if meta else 0, "falta": falta,
            "dias_quedan": quedan, "por_dia": (falta / quedan).quantize(CENT, ROUND_HALF_UP) if quedan else falta,
            "proyeccion": proyeccion, "va_bien": proyeccion >= meta, "mes": MESES[hoy.month - 1], "cumplida": vendido >= meta}
