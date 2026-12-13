"""Costo por receta: cada producto puede tener su receta (insumos y cuánto lleva de cada uno). El costo por unidad
(receta ÷ lo que rinde) pasa a ser el costo del producto y se recalcula solo cuando cambia el costo de un insumo.

Receta por variante: un tamaño (torta grande) puede tener su receta propia (`RecetaItem.variante`, `Variante.rinde`);
su costo queda en `Variante.costo`. Un tamaño sin receta propia usa la de todos los tamaños (la del producto).
Vender no saca insumos (eso lo hace la producción, productos/produccion.py)."""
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


def items(producto, variante=None):
    """Los insumos de la receta de todos los tamaños (variante=None) o de la receta propia de una variante."""
    return producto.receta.filter(variante=variante).select_related("insumo")


def tiene_propia(variante):
    return RecetaItem.objects.filter(variante=variante).exists()


def receta_de(variante):
    """(items, rinde) que se usan para esa variante: su receta propia o, si no tiene, la de todos los tamaños."""
    propia = list(RecetaItem.objects.filter(variante=variante).select_related("insumo"))
    if propia:
        return propia, variante.rinde or Decimal("1")
    return list(items(variante.producto)), variante.producto.rinde or Decimal("1")


def costo_de(variante):
    """El costo por unidad de esa variante según su receta (propia o general), o None."""
    return calcular(variante.producto, variante if tiene_propia(variante) else None)["por_unidad"]


def calcular(producto, variante=None):
    """{"lineas": [{"item", "costo", "subtotal"}], "total", "por_unidad", "faltan": [nombres sin costo]}."""
    lineas, total, faltan = [], CERO, []
    for i in items(producto, variante):
        costo = costo_insumo(i.insumo)
        sub = (costo * i.cantidad) if costo is not None else None
        if sub is None:
            faltan.append(i.insumo.nombre)
        else:
            total += sub
        lineas.append({"item": i, "costo": costo, "subtotal": None if sub is None else sub.quantize(DOS)})
    rinde = (variante.rinde if variante else producto.rinde) or Decimal("1")
    return {"lineas": lineas, "total": total.quantize(DOS), "por_unidad": (total / rinde).quantize(DOS) if lineas else None,
            "faltan": faltan, "rinde": rinde}


def margen(precio, costo):
    if costo is None or not precio:
        return None
    return ((precio - costo) / precio * 100).quantize(Decimal("0.1"))


def aplicar_costo(producto, variante=None):
    """Pone el costo que sale de la receta (si no le falta el costo a ningún insumo): en el producto (receta de todos los
    tamaños) o en la variante (su receta propia). Devuelve (antes, después)."""
    from .models import Variante

    c = calcular(producto, variante)
    dueno = variante or producto
    if c["por_unidad"] is None or c["faltan"] or c["por_unidad"] == dueno.costo:
        return dueno.costo, dueno.costo
    antes = dueno.costo
    (Variante if variante else Producto).objects.filter(pk=dueno.pk).update(costo=c["por_unidad"])
    dueno.costo = c["por_unidad"]
    return antes, dueno.costo


def recalcular_usando(insumo_ids, _visto=None):
    """Recalcula lo que lleva estos insumos (y lo que lleva a esos, si se usan como insumo: masa → pan). Sin la función, nada."""
    from core.models import Ajustes

    if not insumo_ids or not Ajustes.cargar().usa_recetas:
        return []
    from .models import Variante

    visto = _visto or set()
    cambios = []
    pares = set(RecetaItem.objects.filter(insumo__in=insumo_ids).values_list("producto_id", "variante_id"))
    for producto_id, variante_id in sorted(pares, key=lambda x: (x[0], x[1] or 0)):
        if (producto_id, variante_id) in visto:
            continue
        visto.add((producto_id, variante_id))
        p = Producto.objects.get(pk=producto_id)
        v = Variante.objects.get(pk=variante_id) if variante_id else None
        antes, despues = aplicar_costo(p, v)
        if antes != despues:
            cambios.append((v or p, antes, despues))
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


def agregar(producto, insumo, cantidad, variante=None):
    cantidad = leer_cantidad(cantidad)
    if insumo.pk == producto.pk or _lleva(insumo, producto):
        raise RecetaInvalida(f"{insumo.nombre} no puede ir en esta receta: ya lleva a {producto.nombre}.")
    with transaction.atomic():
        item, nuevo = RecetaItem.objects.get_or_create(producto=producto, variante=variante, insumo=insumo,
                                                       defaults={"cantidad": cantidad, "orden": items(producto, variante).count()})
        if not nuevo:
            item.cantidad = cantidad
            item.save(update_fields=["cantidad"])
        aplicar_costo(producto, variante)
        recalcular_usando([producto.pk])
    return item


def quitar(item):
    producto, variante = item.producto, item.variante
    with transaction.atomic():
        item.delete()
        aplicar_costo(producto, variante)
        recalcular_usando([producto.pk])


def cambiar_rinde(producto, rinde, variante=None):
    from .models import Variante

    rinde = leer_cantidad(rinde)
    with transaction.atomic():
        (Variante if variante else Producto).objects.filter(pk=(variante or producto).pk).update(rinde=rinde)
        (variante or producto).rinde = rinde
        aplicar_costo(producto, variante)
        recalcular_usando([producto.pk])


def copiar(producto, origen, destino):
    """La receta de `origen` (una variante, o None = la de todos los tamaños) pasa a ser la receta propia de la variante
    `destino`, reemplazando la que tenía; también su rinde. Después se cambian las cantidades que difieran."""
    if destino is None or destino.producto_id != producto.pk or origen == destino:
        raise RecetaInvalida("Elige de qué receta copiar.")
    fuente = list(items(producto, origen))
    if not fuente:
        raise RecetaInvalida("Esa receta está vacía.")
    with transaction.atomic():
        RecetaItem.objects.filter(variante=destino).delete()
        RecetaItem.objects.bulk_create([RecetaItem(producto=producto, variante=destino, insumo=i.insumo, cantidad=i.cantidad, orden=n)
                                        for n, i in enumerate(fuente)])
        rinde = (origen.rinde if origen else producto.rinde) or Decimal("1")
        type(destino).objects.filter(pk=destino.pk).update(rinde=rinde)
        destino.rinde = rinde
        aplicar_costo(producto, destino)
        recalcular_usando([producto.pk])


def volver_a_general(variante):
    """La variante deja su receta propia y vuelve a usar la de todos los tamaños (su costo vuelve a ser el del producto)."""
    with transaction.atomic():
        RecetaItem.objects.filter(variante=variante).delete()
        type(variante).objects.filter(pk=variante.pk).update(rinde=None, costo=None)
        variante.rinde = variante.costo = None
        recalcular_usando([variante.producto_id])


def con_receta():
    """Los productos con receta (y cada tamaño con receta propia), con su costo, precio y margen (el más bajo primero)."""
    from .models import Variante

    filas = []
    for p in Producto.objects.filter(receta__isnull=False, activo=True).distinct().select_related("categoria"):
        if items(p).exists():
            c = calcular(p)
            filas.append({"p": p, "v": None, "nombre": p.nombre, "precio": p.precio, "costo": c["por_unidad"], "faltan": c["faltan"],
                          "margen": None if c["faltan"] else margen(p.precio, c["por_unidad"]), "n": len(c["lineas"])})
        for v in Variante.objects.filter(producto=p, activa=True, receta__isnull=False).distinct().order_by("orden", "id"):
            c = calcular(p, v)
            filas.append({"p": p, "v": v, "nombre": f"{p.nombre} ({v.nombre})", "precio": v.precio_venta, "costo": c["por_unidad"],
                          "faltan": c["faltan"], "margen": None if c["faltan"] else margen(v.precio_venta, c["por_unidad"]), "n": len(c["lineas"])})
    filas.sort(key=lambda f: (f["margen"] is None, f["margen"] if f["margen"] is not None else 0, f["nombre"]))
    return filas


def bajos():
    return [f for f in con_receta() if f["margen"] is not None and f["margen"] < MARGEN_BAJO]
