"""Costo por receta: cada producto puede tener su receta (insumos y cuánto lleva de cada uno). El costo por unidad
(receta ÷ lo que rinde) pasa a ser el costo del producto y se recalcula solo cuando cambia el costo de un insumo.
Primera etapa: solo calcula el costo; vender no saca insumos (eso lo hace la producción, productos/produccion.py)."""
from decimal import Decimal, InvalidOperation

from django.db import transaction

from .models import CERO, Producto, RecetaItem

DOS = Decimal("0.01")
MARGEN_BAJO = Decimal("20")  # el mismo límite que el reporte de margen por producto


class RecetaInvalida(ValueError):
    pass


def leer_cantidad(texto):
    """«0.25», «0,25» o una fracción «1/250» (un balón de gas alcanza para 250 platos)."""
    t = str(texto or "").strip().replace(",", ".")
    try:
        if "/" in t:
            a, b = (Decimal(x.strip()) for x in t.split("/", 1))
            valor = a / b
        else:
            valor = Decimal(t)
    except (InvalidOperation, ZeroDivisionError, ValueError):
        raise RecetaInvalida("Escribe cuánto lleva: un número (0.25) o una fracción (1/250).")
    if not valor.is_finite() or valor <= 0:
        raise RecetaInvalida("La cantidad tiene que ser mayor que cero.")
    return valor.quantize(Decimal("0.000001"))


def costo_insumo(insumo):
    v = insumo.variantes.order_by("orden", "id").first()
    return v.costo_efectivo if v else insumo.costo


def calcular(producto):
    """{"lineas": [{"item", "costo", "subtotal"}], "total", "por_unidad", "faltan": [nombres sin costo]}."""
    lineas, total, faltan = [], CERO, []
    for i in producto.receta.select_related("insumo"):
        costo = costo_insumo(i.insumo)
        sub = (costo * i.cantidad) if costo is not None else None
        if sub is None:
            faltan.append(i.insumo.nombre)
        else:
            total += sub
        lineas.append({"item": i, "costo": costo, "subtotal": None if sub is None else sub.quantize(DOS)})
    rinde = producto.rinde or Decimal("1")
    return {"lineas": lineas, "total": total.quantize(DOS), "por_unidad": (total / rinde).quantize(DOS) if lineas else None,
            "faltan": faltan, "rinde": rinde}


def margen(precio, costo):
    if costo is None or not precio:
        return None
    return ((precio - costo) / precio * 100).quantize(Decimal("0.1"))


def aplicar_costo(producto):
    """Pone en el producto el costo que sale de su receta (si no le falta el costo a ningún insumo). Devuelve (antes, después)."""
    c = calcular(producto)
    if c["por_unidad"] is None or c["faltan"] or c["por_unidad"] == producto.costo:
        return producto.costo, producto.costo
    antes = producto.costo
    Producto.objects.filter(pk=producto.pk).update(costo=c["por_unidad"])
    producto.costo = c["por_unidad"]
    return antes, producto.costo


def recalcular_usando(insumo_ids, _visto=None):
    """Recalcula lo que lleva estos insumos (y lo que lleva a esos, si se usan como insumo: masa → pan). Sin la función, nada."""
    from core.models import Ajustes

    if not insumo_ids or not Ajustes.cargar().usa_recetas:
        return []
    visto = _visto or set()
    cambios = []
    for p in Producto.objects.filter(receta__insumo__in=insumo_ids).distinct():
        if p.pk in visto:
            continue
        visto.add(p.pk)
        antes, despues = aplicar_costo(p)
        if antes != despues:
            cambios.append((p, antes, despues))
            cambios += recalcular_usando([p.pk], visto)
    return cambios


def _lleva(producto, buscado, nivel=0):
    """¿`producto` lleva (directa o indirectamente) a `buscado`? Para no armar recetas en círculo."""
    if nivel > 6:
        return True
    for i in RecetaItem.objects.filter(producto=producto).values_list("insumo_id", flat=True):
        if i == buscado.pk or _lleva(Producto(pk=i), buscado, nivel + 1):
            return True
    return False


def agregar(producto, insumo, cantidad):
    cantidad = leer_cantidad(cantidad)
    if insumo.pk == producto.pk or _lleva(insumo, producto):
        raise RecetaInvalida(f"{insumo.nombre} no puede ir en esta receta: ya lleva a {producto.nombre}.")
    with transaction.atomic():
        item, nuevo = RecetaItem.objects.get_or_create(producto=producto, insumo=insumo,
                                                       defaults={"cantidad": cantidad, "orden": producto.receta.count()})
        if not nuevo:
            item.cantidad = cantidad
            item.save(update_fields=["cantidad"])
        aplicar_costo(producto)
        recalcular_usando([producto.pk])
    return item


def quitar(item):
    producto = item.producto
    with transaction.atomic():
        item.delete()
        aplicar_costo(producto)
        recalcular_usando([producto.pk])


def cambiar_rinde(producto, rinde):
    rinde = leer_cantidad(rinde)
    with transaction.atomic():
        Producto.objects.filter(pk=producto.pk).update(rinde=rinde)
        producto.rinde = rinde
        aplicar_costo(producto)
        recalcular_usando([producto.pk])


def con_receta():
    """Los productos que tienen receta, con su costo, precio y margen (el margen más bajo primero)."""
    filas = []
    for p in Producto.objects.filter(receta__isnull=False, activo=True).distinct().select_related("categoria").prefetch_related("receta__insumo"):
        c = calcular(p)
        filas.append({"p": p, "costo": c["por_unidad"], "faltan": c["faltan"], "margen": None if c["faltan"] else margen(p.precio, c["por_unidad"]),
                      "n": len(c["lineas"])})
    filas.sort(key=lambda f: (f["margen"] is None, f["margen"] if f["margen"] is not None else 0, f["p"].nombre))
    return filas


def bajos():
    return [f for f in con_receta() if f["margen"] is not None and f["margen"] < MARGEN_BAJO]
