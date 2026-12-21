"""Cálculos de los reportes. Todo sale de las ventas, cajas, mesas y stock ya registrados (no hay tablas propias)."""
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from django.db.models import Count, DecimalField, ExpressionWrapper, F, Q, Sum
from django.db.models.functions import ExtractHour, ExtractWeekDay, TruncDate, TruncMonth
from django.utils import timezone

from core.utils import dias

CERO = Decimal("0")
DIAS = ["Lunes", "Martes", "Miércoles", "Jueves", "Viernes", "Sábado", "Domingo"]
MESES = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "set", "oct", "nov", "dic"]
DINERO = DecimalField(max_digits=14, decimal_places=2)


def c(valor):
    return Decimal(valor or 0).quantize(Decimal("0.01"))


# --- Periodo ---------------------------------------------------------------------

ATAJOS = [("hoy", "Hoy"), ("ayer", "Ayer"), ("7d", "7 días"), ("30d", "30 días"), ("mes", "Este mes"), ("mes_pasado", "Mes pasado")]


# Fechas especiales del Perú: (clave, nombre). Las fechas de cada año las da `fecha_especial`.
FECHAS_ESPECIALES = [("navidad", "Navidad"), ("anio_nuevo", "Año Nuevo"), ("madre", "Día de la Madre"),
                     ("padre", "Día del Padre"), ("patrias", "Fiestas Patrias")]
DIAS_PARA_PREPARAR = 45  # si la fecha especial viene en menos de esto, se muestra la que viene (para preparar)


def _domingo(anio, mes, n):
    """El n-ésimo domingo del mes (Día de la Madre: 2.º de mayo; del Padre: 3.º de junio)."""
    d = date(anio, mes, 1)
    d += timedelta(days=(6 - d.weekday()) % 7)
    return d + timedelta(weeks=n - 1)


def fecha_especial(clave, anio):
    """(desde, hasta) de la fecha especial en ese año: los días en que más se vende por ella."""
    if clave == "navidad":
        return date(anio, 12, 20), date(anio, 12, 25)
    if clave == "anio_nuevo":
        return date(anio, 12, 30), date(anio + 1, 1, 1)
    if clave == "madre":
        dom = _domingo(anio, 5, 2)
        return dom - timedelta(days=1), dom
    if clave == "padre":
        dom = _domingo(anio, 6, 3)
        return dom - timedelta(days=1), dom
    if clave == "patrias":
        return date(anio, 7, 27), date(anio, 7, 29)
    raise ValueError(clave)


def especial_cercana(clave, hoy=None):
    """La de este año si ya pasó o viene pronto (para preparar); si no, la del año pasado."""
    hoy = hoy or timezone.localdate()
    desde, hasta = fecha_especial(clave, hoy.year)
    if desde <= hoy + timedelta(days=DIAS_PARA_PREPARAR):
        return desde, hasta
    return fecha_especial(clave, hoy.year - 1)


def un_anio_antes(d):
    try:
        return d.replace(year=d.year - 1)
    except ValueError:  # 29 de febrero
        return d.replace(year=d.year - 1, day=28)


def periodo(request, defecto="7d"):
    """(desde, hasta, clave del atajo). Por defecto, los últimos 7 días (o «Este mes» con defecto="mes")."""
    hoy = timezone.localdate()
    p = request.GET.get("p", "")
    if p.startswith("esp:") and p[4:] in dict(FECHAS_ESPECIALES):
        desde, hasta = especial_cercana(p[4:], hoy)
        return desde, hasta, p
    if p == "hoy":
        return hoy, hoy, p
    if p == "ayer":
        return hoy - timedelta(days=1), hoy - timedelta(days=1), p
    if p == "30d":
        return hoy - timedelta(days=29), hoy, p
    if p == "mes":
        return hoy.replace(day=1), hoy, p
    if p == "mes_pasado":
        fin = hoy.replace(day=1) - timedelta(days=1)
        return fin.replace(day=1), fin, p
    try:
        desde = date.fromisoformat(request.GET.get("desde", ""))
        hasta = date.fromisoformat(request.GET.get("hasta", ""))
        if hasta < desde:
            desde, hasta = hasta, desde
        if (hasta - desde).days > 366 * 3:
            desde = hasta - timedelta(days=366 * 3)
        return desde, hasta, ""
    except ValueError:
        if defecto == "mes":
            return hoy.replace(day=1), hoy, "mes"
        return hoy - timedelta(days=6), hoy, "7d"


def anterior(desde, hasta):
    dias = (hasta - desde).days + 1
    return desde - timedelta(days=dias), desde - timedelta(days=1)


# --- Ventas ----------------------------------------------------------------------

def ventas(desde, hasta):
    from ventas.models import Venta

    return Venta.objects.filter(**dias("fecha", desde, hasta), estado=Venta.Estado.PAGADA)


def _con_cuotas(r, desde, hasta):
    """Suma lo cobrado en cuotas (academias y gimnasios: no son ventas) al total, la ganancia (no tienen costo), la cantidad
    de operaciones y los métodos. `r["ventas"]` y `r["cuotas"]` quedan separados para mostrarlos."""
    from cobranzas.servicios import cobrado
    from ventas.models import MetodoPago

    q = cobrado(desde, hasta)
    r["ventas"], r["ventas_n"], r["cuotas"], r["cuotas_n"] = r["total"], r["n"], c(q["total"]), q["n"]
    if q["n"]:
        r["total"] += r["cuotas"]
        r["ganancia"] += r["cuotas"]
        r["n"] += q["n"]
        r["promedio"] = c(r["total"] / r["n"]) if r["n"] else CERO
        nombres = dict(MetodoPago.choices)
        por = {m["codigo"]: m for m in r["metodos"]}
        for cod, x in q["metodos"].items():
            m = por.setdefault(cod, {"metodo": nombres.get(cod, cod), "codigo": cod, "total": CERO, "n": 0})
            m["total"] = c(m["total"] + x["total"])
            m["n"] += x["n"]
        r["metodos"] = sorted(por.values(), key=lambda m: -m["total"])
    return r


def _neto(desde, hasta, comparar=True):
    """Lo vendido en el periodo, menos devoluciones, más lo cobrado en cuotas: el ingreso del negocio."""
    from ventas.models import Venta
    from ventas.servicios import resumen as resumen_ventas

    from ventas.devoluciones import resumen_periodo

    todas = Venta.objects.filter(**dias("fecha", desde, hasta))
    r = resumen_ventas(todas)
    if comparar:
        r["anuladas_monto"] = c(todas.filter(estado=Venta.Estado.ANULADA).aggregate(t=Sum("total"))["t"])
    # vendido neto: las devoluciones restan el día que se hicieron (con su ganancia: lo devuelto menos el costo que volvió)
    dv = resumen_periodo(desde, hasta)
    r["bruto"], r["devuelto"], r["devoluciones_n"] = r["total"], dv["total"], dv["n"]
    r["total"] -= dv["total"]
    r["ganancia"] -= dv["ganancia"]
    return _con_cuotas(r, desde, hasta)


def resumen(desde, hasta, d0=None, d1=None, comparar=True):
    """El ingreso del periodo (ventas − devoluciones + cuotas cobradas), su ganancia, métodos y, con `comparar`, el periodo
    con que se compara y la variación."""
    r = _neto(desde, hasta, comparar)
    r["por_dia"] = c(r["total"] / ((hasta - desde).days + 1))
    if not comparar:
        return r
    if d0 is None:
        d0, d1 = anterior(desde, hasta)
    previo = _cifras(d0, d1)
    r["anterior"] = {"desde": d0, "hasta": d1, "total": previo["total"], "n": previo["n"]}
    r["variacion"] = ((r["total"] - previo["total"]) / previo["total"] * 100).quantize(Decimal("0.1")) if previo["total"] else None
    return r


# --- Comparar y proyectar ----------------------------------------------------------------

COMPARAR = [("anterior", "Periodo anterior"), ("anio", "Mismo periodo del año pasado"), ("fechas", "Otras fechas")]


def rango_comparado(desde, hasta, modo, c_desde=None, c_hasta=None):
    """Con qué se compara: el periodo de igual largo justo antes, las mismas fechas del año pasado u otras fechas."""
    if modo == "anio":
        return un_anio_antes(desde), un_anio_antes(hasta)
    if modo == "fechas" and c_desde and c_hasta:
        return (c_desde, c_hasta) if c_desde <= c_hasta else (c_hasta, c_desde)
    return anterior(desde, hasta)


def _cifras(desde, hasta, con_cuotas=True):
    """Total (con cuotas, sin devoluciones), operaciones, ticket y por día: lo que se compara entre periodos."""
    from django.db.models import Count

    from cobranzas.servicios import cobrado
    from ventas.models import Venta

    from ventas.devoluciones import resumen_periodo

    t = Venta.objects.filter(**dias("fecha", desde, hasta), estado=Venta.Estado.PAGADA).aggregate(t=Sum("total"), n=Count("id"))
    q = cobrado(desde, hasta) if con_cuotas else {"total": CERO, "n": 0}
    r = {"n": (t["n"] or 0) + q["n"]}
    total = c(t["t"]) - resumen_periodo(desde, hasta)["total"] + c(q["total"])
    dias_ = (hasta - desde).days + 1
    return {"desde": desde, "hasta": hasta, "total": total, "n": r["n"], "promedio": c(total / r["n"]) if r["n"] else CERO,
            "por_dia": c(total / dias_), "dias": dias_}


def _variacion(ahora, antes):
    return ((ahora - antes) / antes * 100).quantize(Decimal("0.1")) if antes else None


def comparacion(desde, hasta, d0, d1):
    """Las dos columnas lado a lado (total, ventas, ticket promedio, por día) y los productos que más subieron y bajaron.
    `preparar`: lo más vendido en el periodo comparado, con cantidades (para comprar o preparar a tiempo)."""
    a, b = _cifras(desde, hasta), _cifras(d0, d1)
    for k in ("total", "n", "promedio", "por_dia"):
        a["var_" + k] = _variacion(Decimal(a[k]), Decimal(b[k]))
    ahora = {f["id"]: f for f in productos(desde, hasta)}
    antes = {f["id"]: f for f in productos(d0, d1)}
    filas = []
    for pid in set(ahora) | set(antes):
        x, y = ahora.get(pid), antes.get(pid)
        f = x or y
        filas.append({"nombre": f["nombre"], "cant_ahora": x["cantidad"] if x else 0, "cant_antes": y["cantidad"] if y else 0,
                      "total_ahora": x["total"] if x else CERO, "total_antes": y["total"] if y else CERO})
    for f in filas:
        f["dif"] = f["total_ahora"] - f["total_antes"]
        f["var"] = _variacion(f["total_ahora"], f["total_antes"])
    subieron = sorted([f for f in filas if f["dif"] > 0], key=lambda f: -f["dif"])[:10]
    bajaron = sorted([f for f in filas if f["dif"] < 0], key=lambda f: f["dif"])[:10]
    preparar = sorted(antes.values(), key=lambda f: -f["cantidad"])[:15]
    return {"ahora": a, "antes": b, "subieron": subieron, "bajaron": bajaron, "preparar": preparar}


def proyeccion(desde, hasta, total, hoy=None):
    """Si el periodo todavía no termina: cuánto se cerraría si se sigue vendiendo al mismo ritmo (o None)."""
    hoy = hoy or timezone.localdate()
    if not (desde <= hoy < hasta):
        return None
    pasados, todos = (hoy - desde).days + 1, (hasta - desde).days + 1
    return {"total": c(total / pasados * todos), "pasados": pasados, "todos": todos}


def _con_barras(filas, campo="total"):
    maximo = max((f[campo] for f in filas), default=0) or 1
    for f in filas:
        f["pct"] = round(float(f[campo]) / float(maximo) * 100, 1)
    return filas


def por_fecha(desde, hasta):
    """Por día (o por mes si el periodo pasa de 3 meses), incluyendo los días sin ventas."""
    mensual = (hasta - desde).days > 92
    tz = timezone.get_current_timezone()
    trunc = TruncMonth("fecha", tzinfo=tz) if mensual else TruncDate("fecha", tzinfo=tz)
    datos = {}
    from cobranzas.models import Pago as PagoCuota

    for qs, campo in ((ventas(desde, hasta), "total"), (PagoCuota.objects.filter(anulado=False, **dias("fecha", desde, hasta)), "monto")):
        for r in qs.annotate(f=trunc).values("f").annotate(t=Sum(campo), n=Count("id")):  # ventas y cuotas cobradas
            x = datos.setdefault(r["f"].date() if hasattr(r["f"], "hour") else r["f"], {"total": CERO, "n": 0})
            x["total"] += r["t"] or CERO
            x["n"] += r["n"]
    filas = []
    if mensual:
        d = desde.replace(day=1)
        while d <= hasta:
            r = datos.get(d, {})
            filas.append({"etiqueta": f"{MESES[d.month - 1]} {d.year}", "fecha": d, "total": c(r.get("total")), "n": r.get("n", 0)})
            d = (d.replace(day=28) + timedelta(days=4)).replace(day=1)
    else:
        d = desde
        while d <= hasta:
            r = datos.get(d, {})
            filas.append({"etiqueta": f"{DIAS[d.weekday()][:3]} {d:%d/%m}", "fecha": d, "total": c(r.get("total")), "n": r.get("n", 0)})
            d += timedelta(days=1)
    return _con_barras(filas), mensual


def por_hora(desde, hasta):
    datos = {r["h"]: r for r in ventas(desde, hasta).annotate(h=ExtractHour("fecha")).values("h").annotate(total=Sum("total"), n=Count("id"))}
    if not datos:
        return []
    filas = [{"etiqueta": f"{h:02d}:00", "total": c(datos.get(h, {}).get("total")), "n": datos.get(h, {}).get("n", 0)}
             for h in range(min(datos), max(datos) + 1)]
    return _con_barras(filas)


def ingresos_por_hora(desde, hasta):
    """Gimnasios (control de ingreso): cuántos socios entraron en cada hora del periodo y el promedio por día."""
    from cobranzas.models import Asistencia

    datos = dict(Asistencia.objects.filter(**dias("fecha", desde, hasta)).annotate(h=ExtractHour("fecha")).values("h")
                 .annotate(n=Count("id")).values_list("h", "n"))
    if not datos:
        return []
    n_dias = (hasta - desde).days + 1
    filas = [{"etiqueta": f"{h:02d}:00", "n": datos.get(h, 0), "promedio": round(datos.get(h, 0) / n_dias, 1)}
             for h in range(min(datos), max(datos) + 1)]
    return _con_barras(filas, "n")


def por_dia_semana(desde, hasta):
    # ExtractWeekDay: 1 = domingo … 7 = sábado
    datos = {r["d"]: r for r in ventas(desde, hasta).annotate(d=ExtractWeekDay("fecha")).values("d").annotate(total=Sum("total"), n=Count("id"))}
    filas = []
    for i, nombre in enumerate(DIAS):
        r = datos.get((i + 1) % 7 + 1, {})
        filas.append({"etiqueta": nombre, "total": c(r.get("total")), "n": r.get("n", 0)})
    return _con_barras(filas)


def productos(desde, hasta, limite=None):
    """Por producto: cantidad, total cobrado, costo y ganancia. El descuento general de cada venta se reparte entre sus
    líneas según lo que pesa cada una, así la suma por producto cuadra con el total del periodo."""
    from django.db.models import Case, Q, When

    from ventas.models import VentaItem

    costo = ExpressionWrapper(F("cantidad") * F("costo_unitario"), output_field=DINERO)
    cobrado = Case(When(Q(venta__descuento__gt=0) & Q(venta__subtotal__gt=0),
                        then=ExpressionWrapper(F("subtotal") * F("venta__total") / F("venta__subtotal"), output_field=DINERO)),
                   default=F("subtotal"), output_field=DINERO)
    qs = (VentaItem.objects.filter(venta__in=ventas(desde, hasta))
          .values("variante__producto_id", "variante__producto__nombre", "variante__producto__categoria__nombre",
                  "variante__producto__categoria_id", "variante__producto__unidad", "variante__producto__tipo")
          .annotate(r_cant=Sum("cantidad"), r_total=Sum(cobrado), r_costo=Sum(costo), n_ventas=Count("venta", distinct=True))
          .order_by("-r_total"))
    filas = []
    total = CERO
    for r in qs:
        t = c(r["r_total"])
        total += t
        filas.append({"id": r["variante__producto_id"], "nombre": r["variante__producto__nombre"],
                      "categoria": r["variante__producto__categoria__nombre"] or "Sin categoría",
                      "categoria_id": r["variante__producto__categoria_id"], "cantidad": r["r_cant"].normalize(),
                      "total": t, "costo": c(r["r_costo"]) if r["r_costo"] is not None else None,
                      "ganancia": t - c(r["r_costo"]) if r["r_costo"] is not None else None, "n_ventas": r["n_ventas"],
                      "servicio": r["variante__producto__tipo"] == "S"})
    # devoluciones del periodo: restan cantidad, total y ganancia del producto
    from ventas.devoluciones import en_periodo
    from ventas.models import DevolucionItem

    por_id = {f["id"]: f for f in filas}
    for d in (DevolucionItem.objects.filter(devolucion__in=en_periodo(desde, hasta))
              .values("item__variante__producto_id", "cantidad", "importe", "costo_unitario", "al_stock")):
        f = por_id.get(d["item__variante__producto_id"])
        if f is None:
            continue
        f["cantidad"] = (f["cantidad"] - d["cantidad"]).normalize()
        f["total"] -= d["importe"]
        total -= d["importe"]
        if f["ganancia"] is not None:
            recupera = d["cantidad"] * d["costo_unitario"] if d["al_stock"] and d["costo_unitario"] is not None else CERO
            f["costo"] -= recupera
            f["ganancia"] -= d["importe"] - recupera
    filas.sort(key=lambda f: -f["total"])
    for f in filas:
        f["participacion"] = (f["total"] / total * 100).quantize(Decimal("0.1")) if total else CERO
        f["margen"] = (f["ganancia"] / f["total"] * 100).quantize(Decimal("0.1")) if f["ganancia"] is not None and f["total"] > 0 else None
    filas = _con_barras(filas)
    return filas[:limite] if limite else filas


def punto_equilibrio(vendido, costo_vendido, variables, fijos, desde, hasta):
    """Cuánto había que vender en el periodo para cubrir los gastos fijos: fijos ÷ margen de contribución
    (lo que queda de cada sol vendido después del costo de lo vendido y los gastos variables)."""
    if not fijos or vendido <= 0:
        return None
    contribucion = vendido - costo_vendido - variables
    por_sol = (contribucion / vendido).quantize(Decimal("0.01"))
    dias = (hasta - desde).days + 1
    if contribucion <= 0:
        return {"alcanza": False, "fijos": fijos, "por_sol": por_sol, "vendido": vendido}
    pe = (fijos / (contribucion / vendido)).quantize(Decimal("0.01"))
    return {"alcanza": True, "fijos": fijos, "por_sol": por_sol, "vendido": vendido, "pe": pe, "por_dia": (pe / dias).quantize(Decimal("0.01")),
            "dias": dias, "diferencia": vendido - pe, "falta": max(CERO, pe - vendido), "pct": min(100, int(vendido / pe * 100)) if pe else 100}


MARGEN_BAJO = Decimal("20")  # % de ganancia sobre lo cobrado: por debajo, conviene revisar precio o costo


def margenes(filas):
    """Margen por producto (ganancia ÷ lo cobrado), el más bajo primero, y los vendidos sin costo registrado.
    Los servicios no cuentan: su costo suele ser el tiempo de quien atiende."""
    con = sorted((f for f in filas if f["margen"] is not None and not f["servicio"]), key=lambda f: (f["margen"], -f["total"]))
    sin = [f for f in filas if f["margen"] is None and not f["servicio"] and f["total"] > 0]
    total = sum((f["total"] for f in con), CERO)
    ganancia = sum((f["ganancia"] for f in con), CERO)
    return {"filas": con, "bajos": [f for f in con if f["margen"] < MARGEN_BAJO], "sin_costo": sin, "limite": MARGEN_BAJO,
            "promedio": (ganancia / total * 100).quantize(Decimal("0.1")) if total else None}


def opciones(desde, hasta):
    """Opciones y adicionales elegidos: cuántas veces y cuánto se cobró por ellos."""
    from ventas.models import VentaItem

    agrupado = defaultdict(lambda: {"veces": Decimal(0), "ingreso": CERO})
    for item in VentaItem.objects.filter(venta__in=ventas(desde, hasta)).exclude(opciones=[]).values("opciones", "cantidad"):
        for o in item["opciones"] or []:
            if o.get("c"):  # lo que trae un combo no es una opción elegida
                continue
            g = agrupado[(o.get("g", ""), o.get("n", ""))]
            g["veces"] += item["cantidad"]
            g["ingreso"] += Decimal(o.get("p") or 0) * item["cantidad"]
    filas = [{"grupo": k[0], "etiqueta": k[1], "veces": v["veces"].normalize(), "ingreso": c(v["ingreso"]), "total": v["veces"]}
             for k, v in agrupado.items()]
    filas.sort(key=lambda f: (-f["ingreso"], -f["veces"]))
    return _con_barras(filas)


def categorias(desde, hasta, filas=None):
    """Por categoría, con las filas de `productos(...)` si ya se calcularon."""
    agrupado = defaultdict(lambda: {"total": CERO, "cantidad": Decimal(0), "ganancia": CERO, "productos": 0, "id": None})
    for p in (productos(desde, hasta) if filas is None else filas):
        g = agrupado[p["categoria"]]
        g["id"] = p.get("categoria_id")
        g["total"] += p["total"]
        g["cantidad"] += p["cantidad"]
        g["productos"] += 1
        if p["ganancia"] is not None:
            g["ganancia"] += p["ganancia"]
    total = sum((g["total"] for g in agrupado.values()), CERO)
    filas = [{"etiqueta": k, **v, "participacion": (v["total"] / total * 100).quantize(Decimal("0.1")) if total else CERO}
             for k, v in agrupado.items()]
    return _con_barras(sorted(filas, key=lambda f: -f["total"]))


def temporadas(filas):
    """Por temporada (función «temporadas»): lo vendido en el periodo (de `productos(...)`), el stock que queda y qué
    parte se vendió (vendido ÷ (vendido + lo que queda)). Para saber qué liquidar."""
    from django.db.models import Sum as S

    from productos.models import Temporada, Variante

    vendido = defaultdict(lambda: {"cantidad": Decimal(0), "total": CERO})
    de = dict(Variante.objects.filter(producto_id__in=[f["id"] for f in filas]).values_list("producto_id", "producto__temporada_id"))
    for f in filas:
        t = de.get(f["id"])
        if t:
            vendido[t]["cantidad"] += f["cantidad"]
            vendido[t]["total"] += f["total"]
    stock = dict(Variante.objects.filter(activa=True, producto__activo=True, producto__maneja_stock=True, producto__temporada__isnull=False)
                 .values("producto__temporada_id").annotate(q=S("stock")).values_list("producto__temporada_id", "q"))
    salida = []
    for t in Temporada.objects.all():
        v, q = vendido.get(t.pk, {"cantidad": Decimal(0), "total": CERO}), max(stock.get(t.pk) or Decimal(0), Decimal(0))
        if not (v["cantidad"] or q):
            continue
        base = v["cantidad"] + q
        salida.append({"etiqueta": t.nombre, "activa": t.activa, "pk": t.pk, "cantidad": v["cantidad"].normalize(), "total": v["total"],
                       "queda": q.normalize(), "vendido_pct": (v["cantidad"] / base * 100).quantize(Decimal("1")) if base else Decimal(0)})
    return salida


def sin_ventas(desde, hasta, limite=30):
    """Productos activos que no se vendieron en el periodo (candidatos a promoción o a dejar de comprar)."""
    from productos.models import Producto
    from ventas.models import VentaItem

    vendidos = VentaItem.objects.filter(venta__in=ventas(desde, hasta)).values("variante__producto_id")
    return list(Producto.objects.filter(activo=True, tipo="P", es_insumo=False).exclude(pk__in=vendidos).select_related("categoria").order_by("nombre")[:limite])


def por_usuario(desde, hasta, campo="usuario"):
    """Ventas por quien cobró (usuario) o por el mozo que atendió (atendio)."""
    qs = ventas(desde, hasta).exclude(**{f"{campo}__isnull": True}).values(campo, f"{campo}__first_name", f"{campo}__last_name", f"{campo}__username")
    filas = []
    for r in qs.annotate(total=Sum("total"), n=Count("id"), propinas=Sum("propina")).order_by("-total"):
        nombre = f"{r[f'{campo}__first_name']} {r[f'{campo}__last_name']}".strip() or r[f"{campo}__username"]
        filas.append({"etiqueta": nombre, "total": c(r["total"]), "n": r["n"], "promedio": c(r["total"] / r["n"]) if r["n"] else CERO,
                      "propinas": c(r["propinas"])})
    return _con_barras(filas)


# --- Restaurante ------------------------------------------------------------------

def mesas(desde, hasta):
    from mesas.models import Cuenta, ItemCuenta

    cuentas = list(Cuenta.objects.filter(estado=Cuenta.Estado.COBRADA, **dias("abierta_en", desde, hasta))
                   .prefetch_related("items"))
    con_mesa = [x for x in cuentas if x.mesa_id]
    personas = sum(x.personas for x in con_mesa)
    consumo = sum((i.subtotal for x in con_mesa for i in x.items.all() if not i.anulado), CERO)
    consumo_contado = sum((i.subtotal for x in con_mesa if x.personas for i in x.items.all() if not i.anulado), CERO)  # mesas con personas indicadas
    minutos = [int((x.cerrada_en - x.abierta_en).total_seconds() // 60) for x in con_mesa if x.cerrada_en]
    quitados = list(ItemCuenta.objects.filter(anulado=True, enviado_en__isnull=False, **dias("cuenta__abierta_en", desde, hasta))
                    .select_related("cuenta__mesa", "cuenta__mozo", "anulado_por").order_by("-creado"))
    por_mesa = defaultdict(lambda: {"cuentas": 0, "total": CERO})
    for x in con_mesa:
        m = por_mesa[x.mesa.nombre if x.mesa else "—"]
        m["cuentas"] += 1
        m["total"] += sum((i.subtotal for i in x.items.all() if not i.anulado), CERO)
    deliverys = [x for x in cuentas if x.tipo == Cuenta.Tipo.DELIVERY]
    por_repartidor = defaultdict(lambda: {"total": 0, "minutos": []})
    for x in deliverys:
        r = por_repartidor[x.repartidor or "Sin indicar"]
        r["total"] += 1
        if x.entregado_en:
            r["minutos"].append(int((x.entregado_en - x.abierta_en).total_seconds() // 60))
    entregas = [m for r in por_repartidor.values() for m in r["minutos"]]
    delivery = {
        "n": len(deliverys),
        "envios": c(sum((i.subtotal for x in deliverys for i in x.items.all() if i.es_envio and not i.anulado), CERO)),
        "consumo": c(sum((i.subtotal for x in deliverys for i in x.items.all() if not i.es_envio and not i.anulado), CERO)),
        "minutos_promedio": round(sum(entregas) / len(entregas)) if entregas else None,
        "repartidores": _con_barras(sorted([{"etiqueta": k, "total": v["total"],
                                             "minutos": round(sum(v["minutos"]) / len(v["minutos"])) if v["minutos"] else None}
                                            for k, v in por_repartidor.items()], key=lambda f: -f["total"])),
    }
    return {
        "delivery": delivery,
        "atenciones": len(con_mesa), "para_llevar": len(cuentas) - len(con_mesa) - len(deliverys), "personas": personas,
        "por_persona": c(consumo_contado / personas) if personas else CERO, "consumo": c(consumo),
        "minutos_promedio": round(sum(minutos) / len(minutos)) if minutos else None,
        "quitados": quitados, "quitados_valor": c(sum((i.subtotal for i in quitados), CERO)),
        "por_mesa": _con_barras(sorted([{"etiqueta": k, **v} for k, v in por_mesa.items()], key=lambda f: -f["total"])),
    }


# --- Inventario --------------------------------------------------------------------

def inventario(desde, hasta):
    from productos.models import MovimientoStock, Variante
    from productos.servicios import por_reponer

    valor, sin_costo, unidades = CERO, 0, 0
    for v in Variante.objects.filter(activa=True, producto__activo=True, producto__maneja_stock=True, stock__gt=0).select_related("producto"):
        unidades += 1
        if v.costo_efectivo is None:
            sin_costo += 1
        else:
            valor += v.stock * v.costo_efectivo
    salidas = []
    merma = CERO
    for m in (MovimientoStock.objects.filter(tipo=MovimientoStock.Tipo.SALIDA, **dias("fecha", desde, hasta))
              .select_related("variante__producto", "usuario").order_by("-fecha")):
        costo = m.variante.costo_efectivo
        m.valor = c(-m.cantidad * costo) if costo is not None else None
        merma += m.valor or CERO
        salidas.append(m)
    ajustes = MovimientoStock.objects.filter(tipo=MovimientoStock.Tipo.AJUSTE, **dias("fecha", desde, hasta))
    from productos.inventario import en_periodo

    tomas = list(en_periodo(desde, hasta).select_related("cerrada_por"))
    return {"valor": c(valor), "con_stock": unidades, "sin_costo": sin_costo,
            "por_reponer": por_reponer().values("producto_id").distinct().count(),
            "salidas": salidas[:30], "merma": c(merma), "ajustes": ajustes.count(), "tomas": tomas,
            "tomas_faltante": sum((t.faltante for t in tomas), CERO), "tomas_sobrante": sum((t.sobrante for t in tomas), CERO)}


# --- Clientes y caja --------------------------------------------------------------

def deudores(limite=20):
    """Quién debe fiado: todos en `filas` (el Excel), los primeros `limite` en `top` (la pantalla). Sin una consulta por cliente."""
    from django.db.models import Max, Min, OuterRef, Q, Subquery

    from clientes.models import Abono
    from clientes.servicios import con_saldo, total_por_cobrar, vencidos
    from ventas.models import MetodoPago, Venta

    hoy = timezone.localdate()
    filas = []
    fiado = Q(ventas__estado=Venta.Estado.PAGADA, ventas__pagos__metodo=MetodoPago.CREDITO)
    ult_abono = Abono.objects.filter(cliente=OuterRef("pk"), anulado=False).order_by("-fecha").values("fecha")[:1]
    deben = list(con_saldo().filter(fiado__gt=F("abonado"))
                 .annotate(u_pago=Subquery(ult_abono), u_fiado=Max("ventas__fecha", filter=fiado), p_fiado=Min("ventas__fecha", filter=fiado))
                 .order_by("-fiado"))
    atrasos = vencidos(deben)
    from core.models import Ajustes

    general = Ajustes.cargar().limite_fiado
    for cl in deben:
        saldo = c(cl.fiado - cl.abonado)
        ultimo_pago, ultimo_fiado = cl.u_pago, cl.u_fiado
        desde = ultimo_pago or cl.p_fiado
        dias = (hoy - timezone.localtime(desde).date()).days if desde else None
        filas.append({"cliente": cl, "saldo": saldo, "ultimo_pago": ultimo_pago, "ultimo_fiado": ultimo_fiado, "dias": dias,
                      "vencido": atrasos.get(cl.pk, {}).get("monto", CERO), "dias_vencido": atrasos.get(cl.pk, {}).get("dias", 0),
                      "excede": bool((cl.limite_credito or general) and saldo > (cl.limite_credito or general))})
    filas.sort(key=lambda f: -f["saldo"])
    from clientes.saldo import total_a_favor

    return {"total": total_por_cobrar(), "filas": filas, "top": filas[:limite], "n": len(filas), "a_favor": total_a_favor(),
            "antiguos": sum(1 for f in filas if f["dias"] is not None and f["dias"] > 30),
            "vencido": sum((f["vencido"] for f in filas), CERO)}


def clientes_periodo(desde, hasta, limite=20):
    """Quién compró en el periodo (ventas pagadas y cuotas cobradas), de mayor a menor: {filas (todos), top, nuevos,
    recurrentes, sin_cliente}. Nuevo = su primera compra o pago de cuota fue en este periodo."""
    from django.db.models import Max, Min

    from clientes.models import Cliente
    from cobranzas.models import Pago as PagoCuota

    por = defaultdict(lambda: {"total": CERO, "n": 0, "ultima": None})
    for qs, campo in ((ventas(desde, hasta).filter(cliente__isnull=False), "total"),
                      (PagoCuota.objects.filter(anulado=False, **dias("fecha", desde, hasta)), "monto")):
        for r in qs.values("cliente_id").annotate(t=Sum(campo), n=Count("id"), u=Max("fecha")):
            x = por[r["cliente_id"]]
            x["total"] += r["t"] or CERO
            x["n"] += r["n"]
            x["ultima"] = max(filter(None, [x["ultima"], r["u"]]))
    from ventas.models import Venta

    inicio = dias("fecha", desde, hasta)["fecha__gte"]
    clientes = {c.pk: c for c in Cliente.objects.filter(pk__in=list(por)).annotate(
        p_venta=Min("ventas__fecha", filter=Q(ventas__estado=Venta.Estado.PAGADA)))}
    primeros_pagos = dict(PagoCuota.objects.filter(anulado=False, cliente_id__in=list(por)).values("cliente_id")
                          .annotate(p=Min("fecha")).values_list("cliente_id", "p"))
    filas, nuevos, recurrentes = [], {"n": 0, "total": CERO}, {"n": 0, "total": CERO}
    for cid, x in por.items():
        cl = clientes[cid]
        primera = min(filter(None, [cl.p_venta, primeros_pagos.get(cid)]))
        es_nuevo = primera >= inicio
        g = nuevos if es_nuevo else recurrentes
        g["n"] += 1
        g["total"] += x["total"]
        filas.append({"cliente": cl, "total": c(x["total"]), "n": x["n"], "ultima": x["ultima"], "nuevo": es_nuevo,
                      "promedio": c(x["total"] / x["n"]) if x["n"] else CERO})
    filas.sort(key=lambda f: -f["total"])
    sin = ventas(desde, hasta).filter(cliente__isnull=True).aggregate(t=Sum("total"), n=Count("id"))
    return {"filas": _con_barras(filas), "top": filas[:limite], "n": len(filas), "nuevos": nuevos, "recurrentes": recurrentes,
            "sin_cliente": {"n": sin["n"] or 0, "total": c(sin["t"])}}


TRAMOS = [("0–30 días", 0, 30), ("31–60 días", 31, 60), ("61–90 días", 61, 90), ("Más de 90 días", 91, None)]


def _tramo(dias_):
    for i, (_, a, b) in enumerate(TRAMOS):
        if dias_ >= a and (b is None or dias_ <= b):
            return i
    return 0


def _por_tramos(items):
    """items: [(clave, nombre, días, monto, url_id)] → {tramos: [{etiqueta, total, n}], filas: [{nombre, montos[4], total}], total}."""
    tramos = [{"etiqueta": t[0], "total": CERO, "n": 0} for t in TRAMOS]
    filas = {}
    for clave, nombre, dias_, monto, extra in items:
        i = _tramo(max(dias_, 0))
        tramos[i]["total"] += monto
        tramos[i]["n"] += 1
        f = filas.setdefault(clave, {"nombre": nombre, "montos": [CERO] * len(TRAMOS), "total": CERO, "id": extra})
        f["montos"][i] += monto
        f["total"] += monto
    total = sum((t["total"] for t in tramos), CERO)
    for t in tramos:
        t["pct"] = round(float(t["total"]) * 100 / float(total)) if total else 0
    return {"tramos": tramos, "filas": sorted(filas.values(), key=lambda f: -f["total"]), "total": total}


def antiguedad_cobrar(hoy=None):
    """Lo que te deben por antigüedad: el fiado, por los días desde que se fió (los abonos pagan primero lo más antiguo), y
    las cuotas de Cobranzas, por los días desde que vencieron."""
    from django.db.models import F as F_

    from clientes.servicios import _deudas_lote, con_saldo

    hoy = hoy or timezone.localdate()
    items = []
    deben = {c.pk: c for c in con_saldo().filter(fiado__gt=F_("abonado"))}
    for cid, filas in _deudas_lote(list(deben.values()), hoy).items():
        for f in filas:
            if f["pendiente"] > 0:
                items.append((f"c{cid}", deben[cid].nombre, (hoy - timezone.localtime(f["venta"].fecha).date()).days, c(f["pendiente"]), cid))
    from cobranzas.servicios import vencidas

    for q in vencidas(hoy):
        cl = q.inscripcion.cliente
        items.append((f"c{cl.pk}", cl.nombre, (hoy - q.vence).days, c(q.falta), cl.pk))
    return _por_tramos(items)


def antiguedad_pagar(hoy=None):
    """Lo que debes a proveedores por antigüedad: días desde la fecha de cada compra con saldo."""
    from compras.servicios import con_saldo

    hoy = hoy or timezone.localdate()
    return _por_tramos([(f"p{x.proveedor_id}", x.proveedor.nombre, (hoy - x.fecha).days, c(x.saldo), x.proveedor_id)
                        for x in con_saldo().select_related("proveedor")])


def cuotas_vencidas(limite=20):
    """Cobranzas (academias y gimnasios): lo vencido por cliente, el más atrasado primero en cada monto. Todos en `filas`
    (el Excel), los primeros `limite` en `top` (la pantalla)."""
    from django.db.models import Min

    from cobranzas.servicios import vencidas

    hoy = timezone.localdate()
    filas = []
    for r in (vencidas(hoy).values("inscripcion__cliente_id", "inscripcion__cliente__nombre", "inscripcion__cliente__telefono",
                                   "inscripcion__cliente__numero_documento")
              .annotate(debe=Sum("falta"), cuotas=Count("id"), desde=Min("vence")).order_by("-debe")):
        filas.append({"cliente_id": r["inscripcion__cliente_id"], "nombre": r["inscripcion__cliente__nombre"],
                      "telefono": r["inscripcion__cliente__telefono"], "documento": r["inscripcion__cliente__numero_documento"],
                      "debe": c(r["debe"]), "cuotas": r["cuotas"], "dias": (hoy - r["desde"]).days})
    return {"total": sum((f["debe"] for f in filas), CERO), "n": len(filas), "filas": filas, "top": filas[:limite]}


def cajas(desde, hasta):
    from caja.models import SesionCaja

    cerradas = list(SesionCaja.objects.filter(estado=SesionCaja.Estado.CERRADA, **dias("cerrada_en", desde, hasta))
                    .select_related("usuario"))
    por_cajero = defaultdict(lambda: {"cajas": 0, "faltante": CERO, "sobrante": CERO, "con_diferencia": 0})
    for s in cerradas:
        p = por_cajero[s.usuario.get_full_name() or s.usuario.username]
        p["cajas"] += 1
        if s.diferencia:
            p["con_diferencia"] += 1
            if s.diferencia < 0:
                p["faltante"] += s.diferencia
            else:
                p["sobrante"] += s.diferencia
    filas = sorted([{"etiqueta": k, **v} for k, v in por_cajero.items()], key=lambda f: f["faltante"])
    return {"filas": filas, "n": len(cerradas), "faltante": sum((f["faltante"] for f in filas), CERO),
            "sobrante": sum((f["sobrante"] for f in filas), CERO)}


def anuladas(desde, hasta):
    from ventas.models import Venta

    return list(Venta.objects.filter(**dias("fecha", desde, hasta), estado=Venta.Estado.ANULADA)
                .select_related("usuario", "anulada_por").order_by("-fecha")[:30])


def cortesias_descuentos(desde, hasta):
    """Lo que se regaló o rebajó en ventas vigentes: con motivo, quién atendió y quién autorizó."""
    from ventas.models import Venta, VentaItem

    vigentes = dict(**dias("venta__fecha", desde, hasta), venta__estado=Venta.Estado.PAGADA)
    cortesias = list(VentaItem.objects.filter(cortesia=True, **vigentes)
                     .select_related("venta", "venta__usuario", "venta__atendio", "cortesia_por").order_by("-venta__fecha"))
    for i in cortesias:
        i.valor = c(i.precio_lista * i.cantidad)
    descuentos = list(Venta.objects.filter(**dias("fecha", desde, hasta), estado=Venta.Estado.PAGADA, descuento__gt=0)
                      .select_related("usuario", "atendio", "descuento_por").order_by("-fecha"))
    motivos = defaultdict(lambda: {"veces": 0, "valor": CERO})
    for i in cortesias:
        m = motivos[i.cortesia_motivo or "Sin motivo"]
        m["veces"] += 1
        m["valor"] += i.valor
    from productos.promociones import resumen as promos

    promociones = promos(desde, hasta)
    return {"cortesias": cortesias, "descuentos": descuentos, "promociones": promociones,
            "valor_promociones": sum((p["rebajado"] for p in promociones), CERO),
            "valor_cortesias": sum((i.valor for i in cortesias), CERO),
            "valor_descuentos": c(sum((v.descuento for v in descuentos), CERO)),
            "motivos": sorted([{"etiqueta": k, **v} for k, v in motivos.items()], key=lambda f: -f["valor"])}


# --- IGV del periodo (facturación electrónica) ------------------------------------------

def igv(desde, hasta):
    """Boletas y facturas del periodo con su base e IGV (las notas de crédito restan) y lo vendido sin comprobante
    (notas de venta). Para el contador y para saber cuánto IGV se cobró. None si no hay comprobantes ni facturación."""
    from django.db.models import Sum as S

    from core.permisos import modulos_activos

    try:
        from facturacion.models import Comprobante
    except LookupError:
        return None
    qs = Comprobante.objects.filter(fecha__gte=desde, fecha__lte=hasta).exclude(estado=Comprobante.Estado.RECHAZADO)
    if "facturacion" not in modulos_activos() and not qs.exists():
        return None
    filas = []
    tot = {k: CERO for k in ("gravada", "exonerada", "inafecta", "igv", "icbper", "total")}
    for tipo, nombre, signo in ((Comprobante.Tipo.BOLETA, "Boletas", 1), (Comprobante.Tipo.FACTURA, "Facturas", 1),
                                (Comprobante.Tipo.NOTA_CREDITO, "Notas de crédito", -1)):
        r = qs.filter(tipo=tipo).aggregate(n=Count("id"), gravada=S("gravada"), exonerada=S("exonerada"), inafecta=S("inafecta"),
                                           igv=S("igv"), icbper=S("icbper"), total=S("total"))
        if not r["n"]:
            continue
        fila = {"nombre": nombre, "n": r["n"], "signo": signo}
        for k in tot:
            fila[k] = c(r[k] or 0)
            tot[k] += signo * fila[k]
        filas.append(fila)
    from ventas.models import Venta

    sin = (Venta.objects.filter(estado=Venta.Estado.PAGADA, **dias("fecha", desde, hasta))
           .exclude(comprobantes__tipo__in=[Comprobante.Tipo.BOLETA, Comprobante.Tipo.FACTURA]).aggregate(t=S("total"), n=Count("id")))
    return {"filas": filas, "total": {k: c(v) for k, v in tot.items()}, "sin_comprobante": c(sin["t"] or 0), "sin_n": sin["n"]}
