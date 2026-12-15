"""Devolver mercadería al proveedor (vencida, fallada, llegó de más). Única puerta.

- Sale del stock (kardex «Devolución a proveedor»), del lote de esa compra si lo tiene; el costo promedio no cambia.
- Lo devuelto se valora al costo de la compra y vuelve de una de tres formas: se descuenta de lo que se le debe (baja el
  saldo de la compra), entra como dinero a la caja de quien registra, o vuelve fuera de caja (transferencia, Yape).
- Anular: el stock vuelve; lo descontado vuelve a deberse; lo que entró a una caja queda en su cierre.
"""
from decimal import Decimal

from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from .models import CERO, Compra, DevolucionCompra, DevolucionItem
from .servicios import C2, CompraError, _dec


def ya_devuelto(item):
    return item.devoluciones.filter(devolucion__anulada=False).aggregate(t=Sum("cantidad"))["t"] or CERO


def se_puede(compra):
    """Las líneas con producto y lo que aún se puede devolver de cada una: [(item, máximo)]."""
    if compra.anulada:
        return []
    filas = []
    for i in compra.items.select_related("variante__producto").filter(variante__isnull=False):
        maximo = i.cantidad - ya_devuelto(i)
        if maximo > 0:
            filas.append((i, maximo))
    return filas


def _lote_de(compra, variante):
    from productos.models import Lote

    return Lote.objects.filter(movimiento__referencia=compra.referencia, movimiento__variante=variante, cantidad__gt=0).first()


def devolver(compra, usuario, cantidades, motivo, como, detalle=""):
    """`cantidades`: {item_id: cantidad}. Devuelve la devolución creada."""
    from caja.models import MovimientoCaja, SesionCaja
    from caja.servicios import CajaError, movimiento
    from productos.models import MovimientoStock
    from productos.servicios import mover_stock

    if motivo not in DevolucionCompra.Motivo.values:
        raise CompraError("Indica por qué se devuelve.")
    if como not in DevolucionCompra.Como.values:
        raise CompraError("Indica qué pasa con lo devuelto.")
    with transaction.atomic():
        c = Compra.objects.select_for_update().select_related("proveedor").get(pk=compra.pk)
        if c.anulada:
            raise CompraError("Esa compra está anulada.")
        maximos = dict((i.pk, (i, m)) for i, m in se_puede(c))
        lineas = []
        for pk, cant in cantidades.items():
            cant = _dec(cant or 0, "Cantidad")
            if cant <= 0:
                continue
            if int(pk) not in maximos:
                raise CompraError("Esa línea no se puede devolver.")
            item, maximo = maximos[int(pk)]
            if cant > maximo:
                raise CompraError(f"De {item.descripcion} solo se pueden devolver {maximo.normalize():f}.")
            lineas.append((item, cant, (cant * item.costo_unitario).quantize(C2)))
        if not lineas:
            raise CompraError("Indica cuánto devuelves de al menos un producto.")
        total = sum((l[2] for l in lineas), CERO)
        if como == DevolucionCompra.Como.DESCONTAR and total > c.saldo:
            raise CompraError(f"De esa compra solo se debe S/ {c.saldo:.2f}: elige que te devolvió el dinero.")
        d = DevolucionCompra.objects.create(compra=c, motivo=motivo, como=como, total=total, usuario=usuario,
                                            detalle=" ".join(str(detalle or "").split())[:150])
        for item, cant, sub in lineas:
            DevolucionItem.objects.create(devolucion=d, item=item, cantidad=cant, subtotal=sub)
            mover_stock(item.variante, -cant, MovimientoStock.Tipo.DEVOLUCION_PROVEEDOR, usuario,
                        nota=f"A {c.proveedor}: {d.get_motivo_display()}"[:200], referencia=c.referencia, de_lote=_lote_de(c, item.variante))
        if como == DevolucionCompra.Como.CAJA:
            sesion = SesionCaja.abierta_de(usuario)
            if sesion is None:
                raise CompraError("No tienes una caja abierta. Ábrela o elige otra opción.")
            try:
                d.movimiento = movimiento(sesion, MovimientoCaja.Tipo.INGRESO, total, f"Devolución {c.documento_str} · {c.proveedor}",
                                          usuario, MovimientoCaja.Categoria.PROVEEDOR)  # sin `compra`: no es un pago
            except CajaError as e:
                raise CompraError(str(e))
            d.save(update_fields=["movimiento"])
        from core.bitacora import anotar

        anotar("compra.devolucion", f"Devolución a {c.proveedor} de {c.documento_str} por S/ {total:.2f} ({d.get_como_display().lower()})",
               objeto=c, usuario=usuario)
    return d


def anular(devolucion, usuario, motivo):
    from productos.models import MovimientoStock
    from productos.servicios import mover_stock

    motivo = " ".join(str(motivo or "").split())[:200]
    if not motivo:
        raise CompraError("Indica el motivo.")
    with transaction.atomic():
        d = DevolucionCompra.objects.select_for_update().select_related("compra__proveedor").get(pk=devolucion.pk)
        if d.anulada:
            raise CompraError("Esa devolución ya estaba anulada.")
        c = d.compra
        for di in d.items.select_related("item__variante"):
            mover_stock(di.item.variante, di.cantidad, MovimientoStock.Tipo.DEVOLUCION_PROVEEDOR, usuario,
                        nota=f"Anulación de la devolución: {motivo}"[:200], referencia=c.referencia)
        d.anulada, d.anulada_en, d.anulada_por, d.motivo_anulacion = True, timezone.now(), usuario, motivo
        d.save(update_fields=["anulada", "anulada_en", "anulada_por", "motivo_anulacion"])
        from core.bitacora import anotar

        anotar("compra.devolucion_anulada", f"Devolución a {c.proveedor} de {c.documento_str} por S/ {d.total:.2f} anulada: {motivo}",
               objeto=c, usuario=usuario)
    return d
