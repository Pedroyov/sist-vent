"""Toma de inventario en bloque: varias personas cuentan a la vez y quien puede ajustar stock aplica las diferencias.

Cada conteo guarda lo que decía el sistema al contar. Al aplicar se ajusta solo la diferencia (contado − sistema al
contar): lo vendido mientras se contaba se respeta. Lo no contado no se toca, salvo que se pida dejarlo en 0."""
from decimal import Decimal

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from .models import CERO, ConteoInventario, MovimientoStock, TomaInventario, Variante

T = TomaInventario.Estado
DOS = Decimal("0.01")


class TomaInvalida(ValueError):
    pass


def contables():
    """Lo que se cuenta: variantes activas de productos activos que controlan stock."""
    return Variante.objects.filter(activa=True, producto__activo=True, producto__maneja_stock=True, producto__tipo="P")


def del_alcance(toma):
    qs = contables()
    if toma.seccion_id:
        qs = qs.filter(producto__ubicaciones=toma.seccion_id)
    elif toma.almacen_id:
        qs = qs.filter(producto__ubicaciones__almacen=toma.almacen_id)
    if toma.categoria_id:
        qs = qs.filter(producto__categoria=toma.categoria_id)
    return qs.distinct()


def crear(nombre, usuario, categoria=None, almacen=None, seccion=None):
    nombre = " ".join((nombre or "").split())[:80]
    if not nombre:
        raise TomaInvalida("Ponle un nombre a la toma (por ejemplo, «Inventario de diciembre»).")
    if seccion is not None:
        almacen = seccion.almacen
    return TomaInventario.objects.create(nombre=nombre, creada_por=usuario, categoria=categoria, almacen=almacen, seccion=seccion)


def buscar(texto, limite=15):
    """Por código exacto (lector) o por palabras del nombre. Devuelve (variantes, fue_por_codigo)."""
    texto = (texto or "").strip()
    if not texto:
        return [], False
    qs = contables().select_related("producto")
    exacto = list(qs.filter(codigo__iexact=texto)[:2])
    if len(exacto) == 1:
        return exacto, True
    for palabra in texto.split():
        qs = qs.filter(Q(producto__nombre__icontains=palabra) | Q(nombre__icontains=palabra) | Q(codigo__iexact=palabra))
    return list(qs.order_by("producto__nombre", "orden", "id")[:limite]), False


def _abierta(toma):
    t = TomaInventario.objects.select_for_update().get(pk=toma.pk)
    if not t.abierta:
        raise TomaInvalida(f"La toma ya está {t.get_estado_display().lower()}: no se puede cambiar.")
    return t


def _cantidad(valor):
    try:
        c = Decimal(str(valor).replace(",", ".").strip())
    except Exception:
        raise TomaInvalida("Escribe cuántos hay (un número).")
    if not c.is_finite() or c > Decimal("999999999"):
        raise TomaInvalida("Escribe cuántos hay (un número).")
    if c < 0:
        raise TomaInvalida("La cantidad no puede ser negativa.")
    return c.quantize(Decimal("0.001"))


def contar(toma, variante, cantidad, usuario, lugar=""):
    cantidad = _cantidad(cantidad)
    with transaction.atomic():
        t = _abierta(toma)
        v = contables().get(pk=variante.pk)
        return ConteoInventario.objects.create(toma=t, variante=v, cantidad=cantidad, sistema=v.stock, usuario=usuario,
                                               lugar=" ".join((lugar or "").split())[:60])


def puede_cambiar(conteo, usuario, ajusta):
    return ajusta or conteo.usuario_id == usuario.pk


def corregir(conteo, cantidad, usuario, ajusta=False):
    cantidad = _cantidad(cantidad)
    with transaction.atomic():
        _abierta(conteo.toma)
        if not puede_cambiar(conteo, usuario, ajusta):
            raise TomaInvalida("Solo quien lo contó (o quien aplica la toma) puede corregir este conteo.")
        conteo.cantidad = cantidad
        conteo.save(update_fields=["cantidad"])
    return conteo


def quitar(conteo, usuario, ajusta=False):
    with transaction.atomic():
        _abierta(conteo.toma)
        if not puede_cambiar(conteo, usuario, ajusta):
            raise TomaInvalida("Solo quien lo contó (o quien aplica la toma) puede quitar este conteo.")
        conteo.delete()


def resumen(toma, no_contados_a_cero=None):
    """Filas por variante: lo que decía el sistema (al primer conteo), lo contado, la diferencia y su valor al costo.
    Una toma aplicada devuelve lo que quedó guardado al aplicar."""
    if not toma.abierta and toma.estado == T.APLICADA:
        filas = toma.resultado or []
        return _totales(filas, aplicada=True)
    a_cero = toma.no_contados_a_cero if no_contados_a_cero is None else no_contados_a_cero
    conteos = {}
    for c in toma.conteos.order_by("fecha", "id").values("variante_id", "cantidad", "sistema"):
        f = conteos.setdefault(c["variante_id"], {"contado": CERO, "sistema": c["sistema"], "n": 0})
        f["contado"] += c["cantidad"]
        f["n"] += 1
    ids = set(conteos) | set(del_alcance(toma).values_list("pk", flat=True))
    filas = []
    for v in (Variante.objects.filter(pk__in=ids).select_related("producto__categoria")
              .order_by("producto__categoria__nombre", "producto__nombre", "orden", "id")):
        c = conteos.get(v.pk)
        costo = v.costo_efectivo
        if c:
            sistema, contado, dif = c["sistema"], c["contado"], c["contado"] - c["sistema"]
        else:
            sistema, contado = v.stock, None
            dif = -v.stock if a_cero and v.stock != 0 else None
        filas.append({"vid": v.pk, "pid": v.producto_id, "nombre": v.nombre_completo, "codigo": v.codigo,
                      "categoria": v.producto.categoria.nombre if v.producto.categoria else "Sin categoría",
                      "sistema": str(sistema), "contado": None if contado is None else str(contado), "n": c["n"] if c else 0,
                      "diferencia": None if dif is None else str(dif), "costo": None if costo is None else str(costo),
                      "valor": None if not dif or costo is None else str((dif * costo).quantize(DOS))})
    return _totales(filas)


def _totales(filas, aplicada=False):
    d = lambda x: Decimal(x) if x not in (None, "") else None
    out, falta, sobra, sin_costo = [], CERO, CERO, 0
    for f in filas:
        g = {**f, "sistema": d(f["sistema"]), "contado": d(f.get("contado")), "diferencia": d(f.get("diferencia")),
             "costo": d(f.get("costo")), "valor": d(f.get("valor"))}
        if g["valor"] is not None:
            if g["valor"] < 0:
                falta -= g["valor"]
            else:
                sobra += g["valor"]
        elif g["diferencia"]:
            sin_costo += 1
        out.append(g)
    contados = sum(1 for f in out if f["contado"] is not None)
    return {"filas": out, "contados": contados, "no_contados": len(out) - contados,
            "con_diferencia": sum(1 for f in out if f["diferencia"]), "faltante": falta, "sobrante": sobra,
            "neto": sobra - falta, "sin_costo": sin_costo, "aplicada": aplicada}


def aplicar(toma, usuario, no_contados_a_cero=False):
    """Ajusta el stock con las diferencias (solo la diferencia: lo vendido mientras se contaba se respeta).
    Deja fijo el resultado y cierra la toma. No se aplica dos veces."""
    from core.bitacora import anotar

    from .servicios import ajustar_a, mover_stock

    with transaction.atomic():
        t = _abierta(toma)
        if not t.conteos.exists():
            raise TomaInvalida("Todavía no se contó nada en esta toma.")
        r = resumen(t, no_contados_a_cero)
        ref = f"Toma {t.pk}"
        for f in r["filas"]:
            if not f["diferencia"]:
                continue
            v = Variante.objects.get(pk=f["vid"])
            if f["contado"] is None:  # no contado y se pidió dejarlo en 0: lo que haya ahora
                ajustar_a(v, 0, usuario, f"{ref}: no se contó (queda en 0)")
            else:
                mover_stock(v, f["diferencia"], MovimientoStock.Tipo.AJUSTE, usuario, f"{ref} · {t.nombre}", referencia=ref)
        guardar = lambda x: None if x is None else str(x)
        t.resultado = [{k: guardar(val) if k in ("sistema", "contado", "diferencia", "costo", "valor") else val for k, val in f.items()}
                       for f in r["filas"]]
        t.faltante, t.sobrante = r["faltante"], r["sobrante"]
        t.no_contados_a_cero = no_contados_a_cero
        t.estado, t.cerrada_en, t.cerrada_por = T.APLICADA, timezone.now(), usuario
        t.save()
        anotar("stock.toma", f"{t}: {r['con_diferencia']} productos con diferencia; faltante S/ {r['faltante']:.2f}, "
               f"sobrante S/ {r['sobrante']:.2f}", objeto=t, usuario=usuario,
               despues={"contados": r["contados"], "no_contados": r["no_contados"], "faltante": r["faltante"],
                        "sobrante": r["sobrante"], "no_contados_a_cero": no_contados_a_cero})
    return t


def cancelar(toma, usuario, motivo):
    from core.bitacora import anotar

    motivo = " ".join((motivo or "").split())[:200]
    if not motivo:
        raise TomaInvalida("Escribe por qué se cancela.")
    with transaction.atomic():
        t = _abierta(toma)
        t.estado, t.cerrada_en, t.cerrada_por, t.motivo = T.CANCELADA, timezone.now(), usuario, motivo
        t.save(update_fields=["estado", "cerrada_en", "cerrada_por", "motivo"])
        anotar("stock.toma_cancelada", f"{t} cancelada: {motivo}", objeto=t, usuario=usuario)
    return t


def en_periodo(desde, hasta):
    """Tomas aplicadas en el periodo (para el reporte de Inventario)."""
    from core.utils import dias

    return TomaInventario.objects.filter(estado=T.APLICADA, **dias("cerrada_en", desde, hasta)).order_by("-cerrada_en")
