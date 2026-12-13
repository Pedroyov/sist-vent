"""Producción del día: lo que se hizo (panes, tortas, porciones) entra al stock y, si tiene receta, salen los insumos
que controlan stock. Queda con su costo. Se anula con motivo y todo vuelve como estaba."""
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from .models import CERO, MovimientoStock, Produccion, ProduccionItem, Producto, Variante
from .recetas import costo_de
from .servicios import mover_stock

T = MovimientoStock.Tipo


class ProduccionInvalida(ValueError):
    pass


def producibles():
    """Lo que se puede producir: productos activos (no insumos ni servicios), los que tienen receta primero."""
    from django.db.models import Count

    return (Variante.objects.filter(activa=True, producto__activo=True, producto__es_insumo=False, producto__tipo=Producto.Tipo.PRODUCTO)
            .select_related("producto__categoria").annotate(n_receta=Count("producto__receta"))
            .order_by("-n_receta", "producto__categoria__orden", "producto__categoria__nombre", "producto__nombre", "orden"))


def insumos_para(lineas):
    """Lo que se necesita de cada insumo para producir esas cantidades: [{"insumo", "variante", "cantidad", "costo",
    "subtotal", "stock"}] y el costo total. `lineas` = [(variante, cantidad)]."""
    from .recetas import costo_insumo

    necesita = {}
    total, sin_costo = CERO, False
    from .recetas import receta_de

    for v, cant in lineas:
        receta, rinde = receta_de(v)  # la propia del tamaño o la de todos los tamaños
        for i in receta:
            n = necesita.setdefault(i.insumo_id, {"insumo": i.insumo, "cantidad": CERO})
            n["cantidad"] += i.cantidad * cant / rinde
    filas = []
    for n in necesita.values():
        costo = costo_insumo(n["insumo"])
        var = n["insumo"].variantes.order_by("orden", "id").first()
        sub = (costo * n["cantidad"]).quantize(Decimal("0.01")) if costo is not None else None
        if sub is None:
            sin_costo = True
        else:
            total += sub
        filas.append({**n, "cantidad": n["cantidad"].quantize(Decimal("0.001")), "variante": var, "costo": costo, "subtotal": sub,
                      "stock": var.stock if var and n["insumo"].maneja_stock else None})
    filas.sort(key=lambda f: f["insumo"].nombre)
    return filas, total, sin_costo


def leer(datos):
    """{"c<variante_id>": "12"} → [(variante, cantidad)] con lo que tiene cantidad > 0."""
    lineas = []
    for k, val in datos.items():
        if not (k.startswith("c") and k[1:].isdigit()) or not str(val).strip():
            continue
        try:
            cant = Decimal(str(val).replace(",", ".").strip())
        except Exception:
            raise ProduccionInvalida("Escribe cantidades en números.")
        if not cant.is_finite() or cant < 0 or cant > Decimal("100000"):
            raise ProduccionInvalida("Revisa las cantidades.")
        if cant == 0:
            continue
        v = producibles().filter(pk=k[1:]).first()
        if v is None:
            raise ProduccionInvalida("Uno de los productos ya no se puede producir.")
        lineas.append((v, cant.quantize(Decimal("0.001"))))
    return lineas


def registrar(lineas, usuario, nota=""):
    if not lineas:
        raise ProduccionInvalida("Escribe cuánto se produjo de al menos un producto.")
    from core.bitacora import anotar
    from core.models import Ajustes

    con_receta = Ajustes.cargar().usa_recetas
    insumos, _, _ = insumos_para(lineas) if con_receta else ([], CERO, False)
    with transaction.atomic():
        p = Produccion.objects.create(usuario=usuario, nota=" ".join((nota or "").split())[:120])
        ref = f"Producción {p.pk}"
        costo_total, con_costo = CERO, True
        for v, cant in lineas:
            c = costo_de(v) if con_receta and v.producto.receta.exists() else None
            costo_u = c if c is not None else v.costo_efectivo
            ProduccionItem.objects.create(produccion=p, variante=v, cantidad=cant, costo_unitario=costo_u)
            if costo_u is None:
                con_costo = False
            else:
                costo_total += costo_u * cant
            if v.producto.maneja_stock:
                mover_stock(v, cant, T.PRODUCCION, usuario, nota=ref, costo_unitario=costo_u, referencia=ref)
        salieron = []
        for f in insumos:
            if f["stock"] is not None and f["variante"] is not None:
                mover_stock(f["variante"], -f["cantidad"], T.PRODUCCION, usuario, nota=f"{ref}: insumo", referencia=ref)
                salieron.append({"vid": f["variante"].pk, "nombre": f["insumo"].nombre, "cantidad": str(f["cantidad"])})
        p.costo = costo_total.quantize(Decimal("0.01")) if con_costo else None
        p.insumos = salieron
        p.save(update_fields=["costo", "insumos"])
        anotar("stock.produccion", f"{ref}: " + ", ".join(f"{cant.normalize():f} {v.nombre_completo}" for v, cant in lineas),
               objeto=p, usuario=usuario, despues={"costo": p.costo, "insumos": len(salieron)})
    return p


def anular(produccion, usuario, motivo):
    from core.bitacora import anotar

    motivo = " ".join((motivo or "").split())[:200]
    if not motivo:
        raise ProduccionInvalida("Escribe por qué se anula.")
    with transaction.atomic():
        p = Produccion.objects.select_for_update().get(pk=produccion.pk)
        if p.anulada:
            raise ProduccionInvalida("Esta producción ya está anulada.")
        ref = f"Anula producción {p.pk}"
        for i in p.items.select_related("variante__producto"):
            if i.variante.producto.maneja_stock:
                mover_stock(i.variante, -i.cantidad, T.PRODUCCION, usuario, nota=ref, referencia=ref)
        for x in p.insumos or []:
            v = Variante.objects.filter(pk=x["vid"]).first()
            if v:
                mover_stock(v, Decimal(x["cantidad"]), T.PRODUCCION, usuario, nota=ref, referencia=ref)
        p.anulada, p.anulada_por, p.anulada_en, p.motivo = True, usuario, timezone.now(), motivo
        p.save(update_fields=["anulada", "anulada_por", "anulada_en", "motivo"])
        anotar("stock.produccion_anulada", f"Producción {p.pk} anulada: {motivo}", objeto=p, usuario=usuario)
    return p
