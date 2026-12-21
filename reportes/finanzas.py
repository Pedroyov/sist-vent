"""Finanzas: la ganancia mes a mes (12 meses), el dinero que entró y salió, lo que viene en los próximos 30
días, cuánto vale el negocio hoy y los puntos críticos.

No guarda nada: usa lo que ya calculan `reportes.servicios.resumen` (vendido y ganancia bruta), `caja.servicios.gastos`
(fijos, variables, retiros), `reportes.flujo.por_dia` (el dinero que entró y salió), las deudas de clientes, cuotas,
pedidos y proveedores. Solo para quien ve costos."""
import calendar
from datetime import date, timedelta
from decimal import Decimal

from django.utils import timezone

CERO = Decimal("0")
LARGOS = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "setiembre", "octubre", "noviembre", "diciembre"]
MESES = ["Ene", "Feb", "Mar", "Abr", "May", "Jun", "Jul", "Ago", "Sep", "Oct", "Nov", "Dic"]


def _c(x):
    return (x or CERO).quantize(Decimal("0.01"))


def _pct(parte, total):
    return (parte / total * 100).quantize(Decimal("0.1")) if total else None


def meses(hoy, n=12):
    """[(desde, hasta)] de los últimos `n` meses, el actual al final (hasta hoy)."""
    salida, y, m = [], hoy.year, hoy.month
    for _ in range(n):
        ultimo = date(y, m, calendar.monthrange(y, m)[1])
        salida.append((date(y, m, 1), min(ultimo, hoy)))
        y, m = (y, m - 1) if m > 1 else (y - 1, 12)
    return list(reversed(salida))


def _un_anio_antes(d):
    try:
        return d.replace(year=d.year - 1)
    except ValueError:  # 29 de febrero
        return d.replace(year=d.year - 1, day=28)


def resultado_mensual(hoy=None, n=12):
    """Mes a mes: vendido (y el mismo mes del año pasado), costo de lo vendido, gastos fijos y variables, ganancia, margen,
    retiros del dueño y el dinero que entró y salió."""
    from caja.servicios import gastos

    from .flujo import por_dia
    from .servicios import _cifras, resumen

    hoy = hoy or timezone.localdate()
    rangos = meses(hoy, n)
    flujo = por_dia(rangos[0][0], hoy)["filas"]
    filas = []
    for desde, hasta in rangos:
        r = resumen(desde, hasta, comparar=False)
        g = gastos(desde, hasta)
        vendido, bruta = _c(r["total"]), _c(r["ganancia"])
        ganancia = bruta - _c(g["operativos"])
        dias_mes = [f for f in flujo if desde <= f["dia"] <= hasta]
        filas.append({
            "desde": desde, "hasta": hasta, "etiqueta": f"{MESES[desde.month - 1]} {desde:%y}", "en_curso": hasta == hoy and desde.month == hoy.month,
            "vendido": vendido, "costo": vendido - bruta, "fijos": _c(g["fijos"]), "variables": _c(g["variables"] + g["sin_tipo"]),
            "ganancia": ganancia, "margen": _pct(ganancia, vendido), "retiros": _c(g["retiros"]),
            "anio_pasado": _c(_cifras(_un_anio_antes(desde), _un_anio_antes(hasta))["total"]),
            "entro": _c(sum((f["entro"] for f in dias_mes), CERO)), "salio": _c(sum((f["salio"] for f in dias_mes), CERO)),
        })
    from .metas import metas_de

    metas = metas_de([(f["desde"].year, f["desde"].month) for f in filas])
    for f in filas:
        f["neto"] = f["entro"] - f["salio"]
        f["var_anio"] = _pct(f["vendido"] - f["anio_pasado"], f["anio_pasado"])
        f["meta"] = metas[(f["desde"].year, f["desde"].month)]
        f["cumplimiento"] = int(f["vendido"] * 100 / f["meta"]) if f["meta"] else None
    claves = ("vendido", "costo", "fijos", "variables", "ganancia", "retiros", "entro", "salio", "neto", "anio_pasado")
    total = {k: sum((f[k] for f in filas), CERO) for k in claves}
    total["margen"] = _pct(total["ganancia"], total["vendido"])
    return {"filas": filas, "total": total, "con_metas": any(f["meta"] for f in filas)}


def proximos(hoy=None, semanas=4):
    """Lo que va a entrar y salir semana a semana: cobros que vencen (fiado, cuotas, saldos de pedidos), facturas de
    proveedores que vencen, gastos fijos y variables y ventas como las de las últimas 4 semanas. Lo ya vencido va en la
    primera semana (hay que cobrarlo o pagarlo ya)."""
    from caja.servicios import gastos

    from .flujo import por_dia

    hoy = hoy or timezone.localdate()
    tramos = [(hoy + timedelta(days=7 * i), hoy + timedelta(days=7 * i + 6)) for i in range(semanas)]
    fin = tramos[-1][1]

    def tramo(d):
        d = max(d, hoy)
        return next((i for i, (a, b) in enumerate(tramos) if a <= d <= b), None)

    sem = [{"desde": a, "hasta": b, "etiqueta": f"{a:%d/%m} al {b:%d/%m}", "ventas": CERO, "cobros": CERO, "proveedores": CERO, "compras": CERO,
            "gastos": CERO} for a, b in tramos]
    # ventas al contado, compras al contado y gastos: como el promedio diario de las últimas 4 semanas
    from compras.models import Compra
    from django.db.models import Sum

    from .servicios import _cifras

    atras, ayer = hoy - timedelta(days=28), hoy - timedelta(days=1)
    fiado_vendido = por_dia(atras, ayer)["total"]["fiado"]
    venta_dia = max(CERO, _cifras(atras, ayer, con_cuotas=False)["total"] - fiado_vendido) / 28  # las cuotas van por su vencimiento
    gasto_dia = gastos(atras, ayer)["operativos"] / 28
    compra_dia = (Compra.objects.filter(anulada=False, vence__isnull=True, fecha__gte=atras, fecha__lte=ayer)
                  .aggregate(t=Sum("total"))["t"] or CERO) / 28
    for s in sem:
        s["ventas"], s["gastos"], s["compras"] = _c(venta_dia * 7), _c(gasto_dia * 7), _c(compra_dia * 7)
    detalle = {"fiado": CERO, "cuotas": CERO, "pedidos": CERO, "proveedores": CERO, "vencido_cobrar": CERO, "vencido_pagar": CERO}
    # fiado que vence (lo que no tiene fecha no se cuenta: no se sabe cuándo)
    from clientes.models import Cliente
    from clientes.servicios import _deudas_lote, con_saldo

    from django.db.models import F

    deudores = list(con_saldo(Cliente.objects.all()).filter(fiado__gt=F("abonado")))
    for filas in _deudas_lote(deudores, hoy).values():
        for f in filas:
            if f["pendiente"] > 0 and f["vence"] and f["vence"] <= fin:
                sem[tramo(f["vence"])]["cobros"] += f["pendiente"]
                detalle["fiado"] += f["pendiente"]
                if f["vence"] < hoy:
                    detalle["vencido_cobrar"] += f["pendiente"]
    # cuotas de Cobranzas
    try:
        from cobranzas.servicios import por_vencer, vencidas

        for q in list(vencidas(hoy)) + list(por_vencer(hoy, (fin - hoy).days)):
            sem[tramo(q.vence)]["cobros"] += q.falta
            detalle["cuotas"] += q.falta
            if q.vence < hoy:
                detalle["vencido_cobrar"] += q.falta
    except LookupError:
        pass
    # saldo de pedidos y órdenes que se entregan
    from encargos.models import Encargo
    from encargos.servicios import con_adelantado

    for e in con_adelantado(Encargo.objects.filter(estado__in=(Encargo.Estado.PENDIENTE, Encargo.Estado.PROCESO, Encargo.Estado.LISTO),
                                                   fecha_entrega__lte=fin).exclude(tipo=Encargo.Tipo.COTIZACION)):
        if e.saldo > 0:
            sem[tramo(e.fecha_entrega)]["cobros"] += e.saldo
            detalle["pedidos"] += e.saldo
    # facturas de proveedores que vencen
    from compras.servicios import con_saldo as compras_con_saldo

    for c in compras_con_saldo().filter(vence__isnull=False, vence__lte=fin):
        sem[tramo(c.vence)]["proveedores"] += c.saldo
        detalle["proveedores"] += c.saldo
        if c.vence < hoy:
            detalle["vencido_pagar"] += c.saldo
    saldo = CERO
    for s in sem:
        s["entra"] = s["ventas"] + s["cobros"]
        s["sale"] = s["proveedores"] + s["compras"] + s["gastos"]
        s["neto"] = s["entra"] - s["sale"]
        saldo += s["neto"]
        s["acumulado"] = saldo
    return {"semanas": sem, "detalle": detalle, "venta_dia": _c(venta_dia), "gasto_dia": _c(gasto_dia)}


def valor_hoy():
    """Lo que tiene el negocio menos lo que debe: efectivo en las cajas, mercadería a costo, lo que le deben y sus equipos
    (función «Bienes del negocio», lo que valen hoy), menos lo que se debe a proveedores. No sabe lo que hay en el banco."""
    from caja.models import SesionCaja
    from caja.servicios import calcular
    from clientes.servicios import total_por_cobrar
    from compras.servicios import con_saldo as compras_con_saldo

    from .servicios import inventario

    hoy = timezone.localdate()
    efectivo = CERO
    abiertas = list(SesionCaja.objects.filter(estado=SesionCaja.Estado.ABIERTA))
    for s in abiertas:
        efectivo += calcular(s)["esperado"]
    if not abiertas:  # todo cerrado: lo que quedó en cada cajón al cerrar
        vistos = set()
        for s in SesionCaja.objects.filter(estado=SesionCaja.Estado.CERRADA, queda__isnull=False).order_by("-cerrada_en")[:50]:
            k = s.punto_id or f"u{s.usuario_id}"
            if k not in vistos:
                vistos.add(k)
                efectivo += s.queda
    mercaderia = inventario(hoy, hoy)["valor"]
    fiado = total_por_cobrar()
    cuotas = CERO
    try:
        from cobranzas.servicios import vencidas

        cuotas = sum((q.falta for q in vencidas(hoy)), CERO)
    except LookupError:
        pass
    proveedores = sum((c.saldo for c in compras_con_saldo()), CERO)
    from core.models import Ajustes

    con_bienes = Ajustes.cargar().usa_bienes
    if con_bienes:
        from caja.bienes import total as total_bienes

        bienes = total_bienes(hoy)
    else:
        bienes = CERO
    tiene = _c(efectivo) + _c(mercaderia) + _c(fiado) + _c(cuotas) + _c(bienes)
    return {"efectivo": _c(efectivo), "mercaderia": _c(mercaderia), "por_cobrar": _c(fiado + cuotas), "por_pagar": _c(proveedores),
            "bienes": _c(bienes), "con_bienes": con_bienes, "tiene": tiene, "valor": tiene - _c(proveedores)}


def puntos_criticos(res, prox, valor, hoy=None):
    """Lo que el dueño debería mirar ya: [(nivel, texto)], nivel danger/warning. Sale de los mismos números de la pantalla."""
    hoy = hoy or timezone.localdate()
    avisos = []
    filas = res["filas"]
    cerrados = [f for f in filas if not f["en_curso"]]
    actual = filas[-1]
    # el mes en curso, proyectado al mes completo, frente al mismo mes del año pasado
    dias_mes = calendar.monthrange(hoy.year, hoy.month)[1]
    if actual["anio_pasado"] and hoy.day >= 7:
        proyectado = actual["vendido"] / hoy.day * dias_mes
        completo = _cifras_mes_anio_pasado(hoy)
        if completo and proyectado < completo * Decimal("0.9"):
            avisos.append(("warning", f"A este ritmo cerrarás el mes con S/ {proyectado:,.0f}. En {LARGOS[hoy.month - 1]} "
                                      f"del año pasado vendiste S/ {completo:,.0f}."))
    if cerrados and cerrados[-1]["vendido"] and cerrados[-1]["ganancia"] < 0:
        f = cerrados[-1]
        avisos.append(("danger", f"{LARGOS[f['desde'].month - 1].capitalize()} cerró con una pérdida de S/ {-f['ganancia']:,.2f}."))
    ultimos = cerrados[-3:]
    gano, saco = sum((f["ganancia"] for f in ultimos), CERO), sum((f["retiros"] for f in ultimos), CERO)
    if ultimos and saco > max(gano, CERO):
        resultado = f"S/ {gano:,.2f} de ganancia" if gano >= 0 else f"una pérdida de S/ {-gano:,.2f}"
        avisos.append(("danger", f"Retiraste más de lo que ganó el negocio: S/ {saco:,.2f} en retiros contra {resultado} "
                                 f"en los últimos {len(ultimos)} meses."))
    margenes = [f["margen"] for f in ultimos if f["margen"] is not None]
    if len(margenes) == 3 and margenes[0] > margenes[1] > margenes[2]:
        avisos.append(("warning", f"El margen bajó 3 meses seguidos: {margenes[0]} % → {margenes[1]} % → {margenes[2]} %."))
    if len(cerrados) >= 4:
        fijos_prom = sum((f["fijos"] for f in cerrados[-4:-1]), CERO) / 3
        if fijos_prom and cerrados[-1]["fijos"] > fijos_prom * Decimal("1.15"):
            avisos.append(("warning", f"Los gastos fijos de {LARGOS[cerrados[-1]['desde'].month - 1]} (S/ {cerrados[-1]['fijos']:,.2f}) subieron más de "
                                      "15 % frente a los meses anteriores."))
    for s in prox["semanas"]:
        if s["acumulado"] < 0:
            avisos.append(("danger", f"Semana del {s['etiqueta']}: podrías quedarte corto por S/ {-s['acumulado']:,.2f}."))
            break
    d = prox["detalle"]
    if d["vencido_cobrar"] > 0:
        avisos.append(("warning", f"Tienes S/ {d['vencido_cobrar']:,.2f} por cobrar vencido."))
    if d["vencido_pagar"] > 0:
        avisos.append(("danger", f"Tienes S/ {d['vencido_pagar']:,.2f} por pagar vencido a proveedores."))
    return avisos


def _cifras_mes_anio_pasado(hoy):
    from .servicios import _cifras

    a = _un_anio_antes(hoy.replace(day=1))
    return _cifras(a, a.replace(day=calendar.monthrange(a.year, a.month)[1]))["total"]


def todo(hoy=None, n=12):
    """Todo Finanzas. Con `n` menor (la portada de Reportes) calcula menos meses: los avisos miran solo los últimos 5."""
    hoy = hoy or timezone.localdate()
    res, prox, valor = resultado_mensual(hoy, n), proximos(hoy), valor_hoy()
    avisos = sorted(puntos_criticos(res, prox, valor, hoy), key=lambda a: a[0] != "danger")  # lo más grave primero
    from cobranzas.models import Pago

    con_cuotas = Pago.objects.filter(anulado=False).exists()  # academias: «Ingresos» (ventas + cuotas) en vez de «Vendido»
    return {"res": res, "prox": prox, "valor": valor, "avisos": avisos, "hoy": hoy, "con_cuotas": con_cuotas}
