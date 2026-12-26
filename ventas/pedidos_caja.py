"""Nota de pedido para caja (función «Vendedor envía a caja»): única puerta.

La vendedora arma la venta en Vender sin caja y la envía (`enviar`): queda un número del día (P-012). La cajera la busca
(`buscar`) o la elige en «Por cobrar en caja» (`pendientes`), se carga al carrito y la cobra como siempre: al registrar la
venta, `cobrado` la marca y deja a la vendedora como quien atendió. No mueve stock ni dinero hasta cobrarla.
Lo que nadie cobró ese día queda vencido (`PedidoCaja.vencido`): no se cobra otro día.
"""
import re

from django.db import transaction
from django.db.models import Max
from django.utils import timezone

from .models import PedidoCaja
from .servicios import VentaInvalida, armar_lineas

CODIGO = re.compile(r"^\s*(?:p\s*-?\s*)?0*(\d{1,4})\s*$", re.I)


def _limpias(items):
    """Lo que se guarda de cada línea: lo que Vender necesita para volver a armarla (txt y extra solo se muestran)."""
    salida = []
    for it in (items or [])[:300]:
        if not isinstance(it, dict):
            raise VentaInvalida("Producto no válido.")
        salida.append({"variante": it.get("variante"), "cantidad": str(it.get("cantidad") if it.get("cantidad") not in (None, "") else "1"),
                       "precio": it.get("precio") if it.get("precio") not in ("", None) else None,
                       "opciones": [str(o) for o in (it.get("opciones") or [])][:30],
                       "txt": str(it.get("txt") or "")[:200], "extra": int(it.get("extra") or 0)})
    return salida


def enviar(usuario, items, nota="", puede_cambiar_precio=False):
    """Crea el pedido con el número que sigue del día. Valida los productos como si se fuera a cobrar."""
    items = _limpias(items)
    if not puede_cambiar_precio:  # el precio a mano solo con permiso (igual que al cobrar)
        for it in items:
            it["precio"] = None
    _, total = armar_lineas(items, puede_cambiar_precio=puede_cambiar_precio)
    hoy = timezone.localdate()
    from .models import Correlativo

    with transaction.atomic():  # el número del día sale de un contador bloqueado: dos vendedoras a la vez no lo repiten
        numero = Correlativo.siguiente(f"pedido_caja:{hoy:%Y%m%d}")
        return PedidoCaja.objects.create(fecha=hoy, numero=numero, vendedor=usuario, items=items, total=total,
                                         nota=" ".join(str(nota or "").split())[:120])


def pendientes():
    """Los de hoy que esperan en caja, el más antiguo primero."""
    return PedidoCaja.objects.filter(fecha=timezone.localdate(), estado=PedidoCaja.Estado.PENDIENTE).select_related("vendedor").order_by("numero")


def buscar(texto):
    """Por su número (P-012, p12 o solo 12): el de hoy que sigue por cobrar, o None."""
    m = CODIGO.match(str(texto or ""))
    if not m:
        return None
    return pendientes().filter(numero=int(m.group(1))).first()


def cancelar(pedido, usuario):
    with transaction.atomic():  # bloqueado: si caja lo está cobrando en este momento, no queda «cancelado» con su venta
        pedido = PedidoCaja.objects.select_for_update().get(pk=pedido.pk)
        if pedido.estado != PedidoCaja.Estado.PENDIENTE:
            raise VentaInvalida(f"El pedido {pedido.codigo} ya está {pedido.get_estado_display().lower()}.")
        pedido.estado, pedido.cerrado_por, pedido.cerrado_en = PedidoCaja.Estado.CANCELADO, usuario, timezone.now()
        pedido.save(update_fields=["estado", "cerrado_por", "cerrado_en"])
    return pedido


def cobrado(pedido_id, venta, usuario):
    """Dentro de la transacción de la venta: marca el pedido y deja a la vendedora como quien atendió."""
    p = PedidoCaja.objects.select_for_update().filter(pk=pedido_id).first()
    if p is None:
        return None
    if p.estado != PedidoCaja.Estado.PENDIENTE or p.vencido:
        raise VentaInvalida(f"El pedido {p.codigo} ya no está por cobrar ({p.estado_texto.lower()}).")
    p.estado, p.venta, p.cerrado_por, p.cerrado_en = PedidoCaja.Estado.COBRADO, venta, usuario, timezone.now()
    p.save(update_fields=["estado", "venta", "cerrado_por", "cerrado_en"])
    campos = ["atendio"]
    venta.atendio = p.vendedor
    from personal.models import Persona

    persona = Persona.objects.filter(usuario=p.vendedor, activo=True).first()
    if persona and not venta.atendio_persona_id:
        venta.atendio_persona = persona
        campos.append("atendio_persona")
    venta.save(update_fields=campos)
    return p


def para_vender(pedido):
    """Las líneas del pedido como las usa el carrito de Vender."""
    return [{"vid": it["variante"], "ops": it.get("opciones") or [], "txt": it.get("txt") or "", "cant": float(it.get("cantidad") or 1),
             "extra": it.get("extra") or 0, "precio": it.get("precio")} for it in pedido.items]
