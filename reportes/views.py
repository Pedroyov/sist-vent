from django.http import Http404, HttpResponse
from django.shortcuts import render
from django.utils import timezone
from django.utils.http import content_disposition_header

from core.permisos import modulo_activo, permiso_requerido, puede
from core.utils import dias

from . import servicios as s


def _comparar(request, desde, hasta, atajo):
    """Con qué se compara el periodo: ?comparar=anterior|anio|fechas (&c_desde, &c_hasta). En una fecha especial, por
    defecto con la del año pasado."""
    from datetime import date

    modo = request.GET.get("comparar") or ("anio" if atajo.startswith("esp:") else "anterior")
    if modo not in dict(s.COMPARAR):
        modo = "anterior"
    try:
        c_desde, c_hasta = date.fromisoformat(request.GET.get("c_desde", "")), date.fromisoformat(request.GET.get("c_hasta", ""))
    except ValueError:
        c_desde = c_hasta = None
        if modo == "fechas":
            modo = "anterior"
    d0, d1 = s.rango_comparado(desde, hasta, modo, c_desde, c_hasta)
    return modo, d0, d1


# Cada reporte del periodo es una página propia (Reportes muestra la lista). (clave, título, ícono, de qué trata).
SECCIONES = [
    ("finanzas", "Finanzas", "bi-graph-up-arrow", "Ganancia por mes, entradas y salidas, y lo que viene"),
    ("comparacion", "Comparación", "bi-arrow-left-right", "Frente al periodo anterior o al año pasado, qué subió y qué preparar"),
    ("tiempo", "Días y horas", "bi-calendar3", "Ventas por día o mes, horas punta y día de la semana"),
    ("productos", "Productos", "bi-trophy", "Lo más vendido, por categoría, lo que no se vende y los adicionales"),
    ("ganancia", "Gastos y ganancia", "bi-piggy-bank", "Costo de los productos vendidos, gastos fijos y variables, y lo que queda"),
    ("compras", "Compras", "bi-truck", "Por proveedor, registro de compras y lo que se debe"),
    ("personal", "Personal", "bi-person-vcard", "Quién cobró, vendió o atendió, comisiones y pagos"),
    ("mesas", "Mesas y delivery", "bi-grid-3x3-gap", "Por mesa, platos quitados y repartidores"),
    ("inventario", "Inventario", "bi-box-seam", "Lo que vale el stock y las salidas"),
    ("clientes", "Clientes y deudas", "bi-journal-text", "Mejores clientes, nuevos y los que volvieron, y quién debe y desde cuándo"),
    ("control", "Control", "bi-shield-check", "Diferencias de caja, anuladas, cortesías y bancos"),
    ("impuestos", "IGV y adelantos", "bi-receipt-cutoff", "IGV del periodo y adelantos de pedidos por entregar"),
]
CLAVES = [c[0] for c in SECCIONES]


def _finanzas():
    """Los números del dueño (12 meses, próximos 30 días, valor de hoy, puntos críticos) con sus gráficas."""
    from . import finanzas
    from .graficas import barras, valores

    f = finanzas.todo()
    meses, sem = f["res"]["filas"], f["prox"]["semanas"]
    et = [m["etiqueta"] for m in meses]
    f["g_ventas"] = barras(et, [("Vendido", valores(meses, "vendido"), "azul"), ("Mismo mes del año pasado", valores(meses, "anio_pasado"), "gris")],
                           ("Ganancia", valores(meses, "ganancia"), "verde"))
    f["g_dinero"] = barras(et, [("Entradas", valores(meses, "entro"), "verde"), ("Salidas", valores(meses, "salio"), "rojo")],
                           ("Retiros", valores(meses, "retiros"), "ambar"))
    f["g_proximos"] = barras([x["etiqueta"] for x in sem], [("Ingresos", valores(sem, "entra"), "verde"), ("Pagos", valores(sem, "sale"), "rojo")],
                             ("Saldo", valores(sem, "acumulado"), "azul"), alto=220)
    return f


def _visibles(request, d):
    """Las secciones que tienen sentido con los módulos encendidos."""
    u = request.user
    from compras.models import Compra

    ver = {"finanzas": d["ver_costos"], "comparacion": True, "tiempo": True, "personal": True, "control": True,
           "productos": d["con_productos"], "inventario": d["con_productos"], "ganancia": d["con_caja"] or d["ver_costos"],
           # con Compras apagado, el historial se sigue viendo (en cualquier periodo, sin 404 al cambiar de fechas)
           "compras": modulo_activo(u, "compras") or Compra.objects.exists(),
           "mesas": d["con_mesas"] or d["con_delivery"], "clientes": d["con_clientes"] or d["con_cobranzas"],
           "impuestos": any(modulo_activo(u, m) for m in ("facturacion", "pedidos", "ordenes"))}
    return [x for x in SECCIONES if ver[x[0]]]


def _datos(request, solo=None):
    """Los datos del periodo. `solo` = las secciones que se van a mostrar (None = todas: Excel completo y hoja A4)."""
    quiere = (lambda k: True) if solo is None else (lambda k: k in solo)
    desde, hasta, atajo = s.periodo(request)
    modo, d0, d1 = _comparar(request, desde, hasta, atajo)
    hoy = timezone.localdate()
    d = {
        "desde": desde, "hasta": hasta, "atajo": atajo, "atajos": s.ATAJOS,
        "especiales": [(k, n, s.especial_cercana(k, hoy)) for k, n in s.FECHAS_ESPECIALES],
        "comparar": modo, "opciones_comparar": s.COMPARAR, "r": s.resumen(desde, hasta, d0, d1),
        "ver_costos": puede(request.user, "productos.costos"),
        "con_mesas": modulo_activo(request.user, "mesas"), "con_clientes": modulo_activo(request.user, "clientes"),
        "con_productos": modulo_activo(request.user, "productos"), "con_delivery": modulo_activo(request.user, "delivery"),
        "con_citas": modulo_activo(request.user, "citas"), "con_caja": modulo_activo(request.user, "caja"),
        "con_cobranzas": modulo_activo(request.user, "cobranzas"),
    }
    fin = hasta
    if atajo == "mes":  # «Este mes» llega hasta hoy: la proyección es al último día del mes
        import calendar

        fin = hoy.replace(day=calendar.monthrange(hoy.year, hoy.month)[1])
    d["proyeccion"] = s.proyeccion(desde, fin, d["r"]["total"], hoy)
    d["futuro"] = desde > hoy  # una fecha especial que todavía no llega: sirve para preparar
    if quiere("finanzas") and d["ver_costos"]:
        d["fin"] = _finanzas()
    if quiere("comparacion"):
        d["cmp"] = s.comparacion(desde, hasta, d0, d1)
    if quiere("tiempo"):
        d["fechas"], d["mensual"] = s.por_fecha(desde, hasta)
        d["horas"], d["semana"] = s.por_hora(desde, hasta), s.por_dia_semana(desde, hasta)
        from core.models import Ajustes

        if modulo_activo(request.user, "cobranzas") and Ajustes.cargar().usa_ingreso:
            d["ingresos_hora"] = s.ingresos_por_hora(desde, hasta)
    if quiere("productos") and d["con_productos"]:
        d["productos"] = s.productos(desde, hasta)
        d["categorias"] = s.categorias(desde, hasta, d["productos"])
        d["sin_ventas"], d["opciones"] = s.sin_ventas(desde, hasta), s.opciones(desde, hasta)
        d["opciones_ingreso"] = sum((f["ingreso"] for f in d["opciones"]), s.CERO)
        d["top"] = d["productos"][:20]
        from core.models import Ajustes

        if Ajustes.cargar().usa_temporadas:
            d["temporadas"] = s.temporadas(d["productos"])
        if d["ver_costos"]:
            d["margenes"] = s.margenes(d["productos"])
        d["menos"] = [p for p in reversed(d["productos"][20:])][:10] if len(d["productos"]) > 20 else []
    if quiere("ganancia") and (d["con_caja"] or d["ver_costos"]):
        from caja.servicios import gastos

        g = d["gastos"] = gastos(desde, hasta)
        # Ganancia real: lo vendido − su costo − los gastos (fijos, variables y sin tipo). Lo pagado a proveedores no se resta
        # otra vez: es mercadería, y su costo sale cuando se vende.
        g["costo_vendido"] = d["r"]["total"] - d["r"]["ganancia"]
        g["ganancia_real"] = d["r"]["ganancia"] - g["operativos"]
        if d["ver_costos"]:
            d["equilibrio"] = s.punto_equilibrio(d["r"]["total"], g["costo_vendido"], g["variables"], g["fijos"], desde, hasta)
    if quiere("compras"):
        from compras.models import Compra

        if modulo_activo(request.user, "compras") or Compra.objects.exists():
            from compras.servicios import por_proveedor, registro

            d["compras"] = por_proveedor(desde, hasta)
            d["compras"]["registro"] = registro(desde, hasta)
            d["ant_pagar"] = s.antiguedad_pagar()
    if quiere("personal"):
        from core.models import Ajustes
        from personal.reportes import de_negocio

        d["personal"] = de_negocio(desde, hasta)
        if Ajustes.cargar().usa_pagos:
            from personal.pagos import cuentas

            d["pagos"] = cuentas(desde, hasta)
    if quiere("mesas") and (d["con_mesas"] or d["con_delivery"]):
        d["mesas"] = s.mesas(desde, hasta)
    if quiere("inventario") and d["con_productos"]:
        d["inventario"] = s.inventario(desde, hasta)
    if quiere("clientes") and d["con_clientes"]:
        d["deudores"] = s.deudores()
        d["cli"] = s.clientes_periodo(desde, hasta)
    if quiere("clientes") and d["con_cobranzas"]:
        d["cuotas_vencidas"] = s.cuotas_vencidas()
    if quiere("clientes") and (d["con_clientes"] or d["con_cobranzas"]):
        d["ant_cobrar"] = s.antiguedad_cobrar()
    if quiere("control"):
        from django.db.models import F

        from mesas.models import Rendicion
        from ventas.conciliacion import para_reportes

        d["anuladas"], d["rebajas"], d["cajas"] = s.anuladas(desde, hasta), s.cortesias_descuentos(desde, hasta), s.cajas(desde, hasta)
        d["conciliacion"] = para_reportes(desde, hasta)
        d["rendiciones"] = list(Rendicion.objects.filter(**dias("fecha", desde, hasta)).exclude(efectivo_recibido=F("efectivo_esperado"))
                                .select_related("usuario").order_by("-fecha")[:30])
    if quiere("impuestos"):
        d["igv"] = s.igv(desde, hasta)
        if modulo_activo(request.user, "pedidos") or modulo_activo(request.user, "ordenes"):
            from encargos.servicios import por_entregar

            d["por_entregar"] = por_entregar()
    return d


def _query(request):
    query = request.GET.copy()
    for k in ("excel", "formato"):
        query.pop(k, None)
    return query


@permiso_requerido("reportes.ver")
def inicio(request):
    """La lista de reportes, con lo principal del periodo arriba. Excel completo y hoja A4 del periodo."""
    if request.GET.get("excel"):
        return _excel(_datos(request))
    if request.GET.get("formato") == "a4":  # resumen del periodo en hoja A4 (y PDF si el servidor puede)
        from core.documentos import documento
        from ventas.conciliacion import de_donde

        d = _datos(request, solo=set(CLAVES) - {"finanzas"})  # la hoja A4 no trae Finanzas: no se calcula
        d["dd"] = de_donde(d["desde"], d["hasta"])
        d["etiqueta_comparar"] = dict(s.COMPARAR).get(d["comparar"], "")
        return documento(request, "reportes/periodo_a4.html", d, f"Reporte {d['desde']:%d-%m-%Y} al {d['hasta']:%d-%m-%Y}")
    d = _datos(request, solo=set())
    d["secciones"], d["query"] = _visibles(request, d), _query(request)
    from .metas import avance

    d["meta"] = avance()
    return render(request, "reportes/inicio.html", d)


@permiso_requerido("productos.costos")
def capital(request):
    """Arriba de Reportes: cuánto vale el negocio y lo más urgente. Llega aparte (HTMX) para que la página no espere."""
    from . import finanzas

    if not puede(request.user, "reportes.ver"):
        raise Http404
    return render(request, "reportes/partials/capital.html", {"fin": finanzas.todo(n=5)})  # los avisos miran 5 meses


@permiso_requerido("reportes.ver")
def seccion(request, clave):
    """Un reporte del periodo: solo calcula lo suyo; su Excel trae solo sus hojas."""
    if clave not in CLAVES:
        raise Http404
    d = _datos(request, solo={clave})
    visibles = _visibles(request, d)
    if clave not in [x[0] for x in visibles]:
        raise Http404
    if request.GET.get("excel"):
        return _excel(d, solo={clave})
    d["secciones"], d["query"], d["clave"] = visibles, _query(request), clave
    d["titulo"], d["icono"] = next((t, i) for k, t, i, _ in SECCIONES if k == clave)
    return render(request, "reportes/seccion.html", d)


def _excel(d, solo=None):
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter

    from core.excel import a_bytes

    wb = Workbook()
    azul = PatternFill("solid", fgColor="0D6EFD")
    quiere = (lambda k: True) if solo is None else (lambda k: k in solo)
    hechas = []

    def hoja(titulo, encabezados, filas, primera=False):
        ws = wb.create_sheet() if hechas else wb.active
        hechas.append(titulo)
        ws.title = titulo[:31]
        ws.append(encabezados)
        for i, _ in enumerate(encabezados, start=1):
            celda = ws.cell(row=1, column=i)
            celda.font = Font(bold=True, color="FFFFFF")
            celda.fill = azul
            ws.column_dimensions[get_column_letter(i)].width = 14 if i > 1 else 32
        for f in filas:
            ws.append([float(x) if hasattr(x, "quantize") else x for x in f])
        ws.freeze_panes = "A2"
        return ws

    r = d["r"]
    if solo is None:
        _hoja_resumen(d, hoja)
    if quiere("impuestos") and d.get("igv"):
        g = d["igv"]
        hoja("IGV", ["Comprobantes", "Cantidad", "Op. gravada", "Op. exonerada", "Op. inafecta", "IGV", "Total"],
             [[f["nombre"], f["n"], f["signo"] * f["gravada"], f["signo"] * f["exonerada"], f["signo"] * f["inafecta"], f["signo"] * f["igv"],
               f["signo"] * f["total"]] for f in g["filas"]]
             + [["Total con comprobante", "", g["total"]["gravada"], g["total"]["exonerada"], g["total"]["inafecta"], g["total"]["igv"],
                 g["total"]["total"]], ["Notas de venta (sin comprobante)", g["sin_n"], "", "", "", "", g["sin_comprobante"]]]
             + ([[], ["Adelantos de pedidos por entregar (aún no es venta)", d["por_entregar"]["n"], "", "", "", "", d["por_entregar"]["total"]]]
                if d.get("por_entregar") else []))
    _hojas(d, hoja, quiere)
    if not hechas:
        _hoja_resumen(d, hoja)
    resp = HttpResponse(a_bytes(wb), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    resp["Content-Disposition"] = content_disposition_header(True, f"reporte{'_' + '_'.join(sorted(solo)) if solo else ''}_{d['desde']:%Y%m%d}_{d['hasta']:%Y%m%d}.xlsx")
    return resp


def _hoja_resumen(d, hoja):
    r = d["r"]
    filas = [["Periodo", f"{d['desde']:%d/%m/%Y} al {d['hasta']:%d/%m/%Y}"], ["Total vendido" if not r["cuotas"] else "Ingresos (ventas + cuotas)", r["total"]]]
    if r["cuotas"]:
        filas += [["Vendido", r["ventas"]], ["Cuotas cobradas", r["cuotas"]]]
    filas += [["Ventas" if not r["cuotas"] else "Operaciones", r["n"]],
             ["Ticket promedio", r["promedio"]], ["Promedio por día", r["por_dia"]], ["Descuentos", r["descuentos"]],
             ["Propinas", r["propinas"]], ["Anuladas (cantidad)", r["anuladas"]], ["Anuladas (monto)", r["anuladas_monto"]],
             [f"Comparado con ({r['anterior']['desde']:%d/%m/%Y} al {r['anterior']['hasta']:%d/%m/%Y})", r["anterior"]["total"]],
             ["Variación %", r["variacion"]]]
    if d.get("proyeccion"):
        filas.append(["Proyección al cierre del periodo", d["proyeccion"]["total"]])
    if d["ver_costos"]:
        filas.append(["Ganancia aproximada", r["ganancia"]])
    if d.get("gastos"):
        g = d["gastos"]
        filas += [["Gastos (sin proveedores)", g["operativos"]], ["Pagos a proveedores", g["proveedores"]], ["Retiros del dueño", g["retiros"]]]
        if g["bienes"]:
            filas.append(["Compra de equipos y muebles (no es gasto)", g["bienes"]])
        if d["ver_costos"]:
            filas.append(["Ganancia real", g["ganancia_real"]])
    filas += [[f"Cobrado con {m['metodo']}", m["total"]] for m in r["metodos"]]
    if d.get("por_entregar") and d["por_entregar"]["total"]:
        filas.append(["Adelantos de pedidos por entregar (aún no es venta)", d["por_entregar"]["total"]])
    hoja("Resumen", ["Concepto", "Valor"], filas)


def _hojas(d, hoja, quiere):
    if quiere("finanzas") and d.get("fin"):
        _hojas_finanzas(d, hoja)
    if quiere("tiempo"):
        _hojas_tiempo(d, hoja)
    if quiere("productos") and d.get("productos") is not None:
        _hojas_productos(d, hoja)
    if quiere("personal"):
        _hojas_personal(d, hoja)
    if quiere("compras") and d.get("compras"):
        _hojas_compras(d, hoja)
    if quiere("ganancia") and d.get("gastos"):
        _hojas_gastos(d, hoja)
    if quiere("mesas") and d.get("mesas") and d["con_mesas"]:
        _hojas_mesas(d, hoja)
    if quiere("inventario") and d.get("inventario"):
        _hojas_inventario(d, hoja)
    if quiere("clientes") and (d.get("deudores") or d.get("cuotas_vencidas") or d.get("cli")):
        _hojas_clientes(d, hoja)
    if quiere("control"):
        _hojas_control(d, hoja)
    if quiere("comparacion") and d.get("cmp"):
        _hojas_comparacion(d, hoja)


def _hojas_finanzas(d, hoja):
    f = d["fin"]
    hoja("Resumen por mes", ["Mes", "Ingresos" if f.get("con_cuotas") else "Vendido", "Mismo mes año pasado", "Meta", "Cumplimiento %",
                             "Costo de los productos vendidos", "Gastos fijos", "Gastos variables", "Ganancia", "Margen %", "Retiros", "Entradas", "Salidas"],
         [[m["etiqueta"], m["vendido"], m["anio_pasado"], m["meta"] or "", m["cumplimiento"] if m["cumplimiento"] is not None else "",
           m["costo"], m["fijos"], m["variables"], m["ganancia"], m["margen"], m["retiros"], m["entro"], m["salio"]] for m in f["res"]["filas"]])
    hoja("Próximas 4 semanas", ["Semana", "Ventas", "Cobros", "Ingresos", "Proveedores", "Compras al contado", "Gastos", "Pagos", "Saldo"],
         [[x["etiqueta"], x["ventas"], x["cobros"], x["entra"], x["proveedores"], x["compras"], x["gastos"], x["sale"], x["acumulado"]]
          for x in f["prox"]["semanas"]])
    v = f["valor"]
    hoja("Lo que tienes y lo que debes", ["Concepto", "S/"], [["Efectivo en las cajas", v["efectivo"]], ["Mercadería (a costo)", v["mercaderia"]],
                                           ["Te deben", v["por_cobrar"]]] +
         ([["Equipos y muebles (valen hoy)", v["bienes"]]] if v["con_bienes"] else []) +
         [["Debes a proveedores", -v["por_pagar"]], ["Capital", v["valor"]]])


def _hojas_tiempo(d, hoja):
    hoja("Por mes" if d["mensual"] else "Por día", ["Fecha", "Total", "Ventas"], [[f["etiqueta"], f["total"], f["n"]] for f in d["fechas"]])
    hoja("Por hora", ["Hora", "Total", "Ventas"], [[f["etiqueta"], f["total"], f["n"]] for f in d["horas"]])
    hoja("Por día de semana", ["Día", "Total", "Ventas"], [[f["etiqueta"], f["total"], f["n"]] for f in d["semana"]])
    if d.get("ingresos_hora"):
        hoja("Ingresos de socios", ["Hora", "Ingresos", "Promedio por día"], [[f["etiqueta"], f["n"], f["promedio"]] for f in d["ingresos_hora"]])


def _hojas_productos(d, hoja):
    cab = ["Producto", "Categoría", "Cantidad", "Total", "% del total", "Ventas"] + (["Costo", "Ganancia", "Margen %"] if d["ver_costos"] else [])
    hoja("Productos", cab, [[p["nombre"], p["categoria"], p["cantidad"], p["total"], p["participacion"], p["n_ventas"]]
                            + ([p["costo"], p["ganancia"], p["margen"]] if d["ver_costos"] else []) for p in d["productos"]])
    hoja("Categorías", ["Categoría", "Total", "% del total"] + (["Ganancia"] if d["ver_costos"] else []),
         [[f["etiqueta"], f["total"], f["participacion"]] + ([f["ganancia"]] if d["ver_costos"] else []) for f in d["categorias"]])
    if d.get("temporadas"):
        hoja("Temporadas", ["Temporada", "En venta", "Cantidad vendida", "Total", "Queda en stock", "% vendido"],
             [[f["etiqueta"], "Sí" if f["activa"] else "No", f["cantidad"], f["total"], f["queda"], f["vendido_pct"]] for f in d["temporadas"]])
    hoja("Opciones y adicionales", ["Opción", "Grupo", "Veces", "Cobrado aparte"],
         [[f["etiqueta"], f["grupo"], f["veces"], f["ingreso"]] for f in d["opciones"]])
    hoja("Sin ventas", ["Producto", "Categoría"], [[p.nombre, p.categoria.nombre if p.categoria else ""] for p in d["sin_ventas"]])


def _hojas_personal(d, hoja):
    pe = d["personal"]
    v = pe["ver"]
    cab = ["Persona", "Cobró en caja", "Ventas que cobró", "Ventas S/", "Ticket promedio"]
    if v["cuotas"]:
        cab += ["Cuotas cobradas", "Cuotas S/"]
    if v["deudas"]:
        cab += ["Pagos de deudas", "Deudas S/"]
    if v.get("adelantos"):
        cab += ["Adelantos", "Adelantos S/"]
    if v["atendio"]:
        cab += ["Ventas que atendió", "Atendió S/"]
    if v["propinas"]:
        cab += ["Propinas"]
    if v["servicios"]:
        cab += ["Servicios", "Servicios S/", "Clientes", "Sin cita", "No vino", "Horas atendiendo", "Ocupación %", "Lo que más hizo"]
    if v["entregas"]:
        cab += ["Entregas"]
    cab += ["Generó"]
    if v["comisiones"]:
        cab += ["Comisión %", "Comisión S/"]
    filas = []
    for f in pe["filas"]:
        x = [f["nombre"], f["cobro"], f["ventas_n"], f["ventas"], f["promedio"] or ""]
        if v["cuotas"]:
            x += [f["cuotas_n"], f["cuotas"]]
        if v["deudas"]:
            x += [f["deudas_n"], f["deudas"]]
        if v.get("adelantos"):
            x += [f["adelantos_n"], f["adelantos"]]
        if v["atendio"]:
            x += [f["atendio_n"], f["atendio"]]
        if v["propinas"]:
            x += [f["propinas"]]
        if v["servicios"]:
            x += [f["servicios"], f["servicios_total"], f["clientes"], f["sin_cita"], f["no_vino"], round(f["minutos"] / 60, 1),
                  f["ocupacion"] if f["ocupacion"] is not None else "", ", ".join(f"{n} ({k})" for n, k in f["top"])]
        if v["entregas"]:
            x += [f["entregas"]]
        x += [f["generado"]]
        if v["comisiones"]:
            x += [f["pct_comision"], f["comision"]]
        filas.append(x)
    hoja("Personal", cab, filas)
    if pe["tabla"]:
        hoja("Servicios por persona", ["Servicio"] + [p.nombre for p in pe["columnas"]] + ["Total"],
             [[f["servicio"]] + f["por"] + [f["total"]] for f in pe["tabla"]])
    if pe["tiempos"]:
        hoja("Tiempo real por servicio", ["Servicio", "Veces", "Real promedio (min)", "Mínimo (min)", "Máximo (min)", "Catálogo (min)", "Diferencia (min)"],
             [[t["servicio"], t["veces"], t["real"], t["minimo"], t["maximo"], t["catalogo"], t["diferencia"]] for t in pe["tiempos"]])
    if d.get("pagos"):
        hoja("Pagos al personal", ["Persona", "Sueldo", "Comisión", "Le toca", "Pagado", "Falta"],
             [[f["persona"].nombre, f["sueldo"], f["comision"], f["toca"], f["pagado"], f["falta"]] for f in d["pagos"]["filas"]])


def _hojas_compras(d, hoja):
    co = d["compras"]
    if d.get("ant_pagar") and d["ant_pagar"]["total"]:
        _hoja_antiguedad(hoja, "Antigüedad por pagar", "Proveedor", d["ant_pagar"])
    hoja("Compras por proveedor", ["Proveedor", "RUC", "Compras", "Total", "Se le debe hoy"],
         [[f["proveedor"].nombre, f["proveedor"].ruc, f["n"], f["total"], f["deuda"]] for f in co["filas"]])
    hoja("Registro de compras", ["Fecha", "Documento", "Serie", "Número", "RUC/DNI", "Proveedor", "Valor sin IGV", "IGV", "Total",
                                 "Forma de pago", "Vence", "Pagado", "Pendiente", "Estado"],
         [[c.fecha.strftime("%d/%m/%Y"), c.get_documento_display(), c.serie, c.numero, c.proveedor.ruc, c.proveedor.nombre,
           c.base if c.igv else "", c.igv if c.igv else "", c.total, "Crédito" if c.vence else "Contado",
           c.vence.strftime("%d/%m/%Y") if c.vence else "", c.pagado, c.saldo, c.estado] for c in co["registro"]])


def _hojas_gastos(d, hoja):
    from caja.models import MovimientoCaja

    g = d["gastos"]
    filas = []
    if d["ver_costos"]:
        filas += [["Vendido", "", "", d["r"]["ventas"]]] + ([["+ Cuotas cobradas", "", "", d["r"]["cuotas"]]] if d["r"]["cuotas"] else [])
        filas += [["− Costo de los productos vendidos", "Con sus insumos", "", g["costo_vendido"]]]
    filas += [[f["etiqueta"], f["clase_txt"], f["n"], f["total"]] for f in g["filas"]]
    filas += [[], ["Gastos fijos", "", "", g["fijos"]], ["Gastos variables", "", "", g["variables"]]]
    if g["sin_tipo"]:
        filas.append(["Sin tipo", "", "", g["sin_tipo"]])
    if d["ver_costos"]:
        filas.append(["Queda (ganancia real)", "", "", g["ganancia_real"]])
        pe = d.get("equilibrio")
        if pe and pe["alcanza"]:
            filas += [[], ["Punto de equilibrio (vender para cubrir los fijos)", "", "", pe["pe"]], ["Por día", "", "", pe["por_dia"]]]
    if g["proveedores"]:
        filas.append(["Pagos a proveedores (mercadería, no se restan)", "", "", g["proveedores"]])
    if g["bienes"]:
        filas.append(["Compra de equipos y muebles (no se restan: suman al capital)", "", "", g["bienes"]])
    hoja("Gastos", ["Concepto", "Fijo o variable", "Veces", "Total"], filas)
    hoja("Gastos (detalle)", ["Fecha", "Motivo", "Tipo de gasto", "Fijo o variable", "Detalle", "Persona", "Monto", "De dónde", "Registró"],
         [[timezone.localtime(m.fecha).strftime("%d/%m/%Y %H:%M"), m.motivo, m.tipo_gasto.nombre if m.tipo_gasto else "", m.clase_texto,
           m.concepto, m.persona.nombre if m.persona else "", m.monto,
           f"Caja {m.sesion.numero}" if m.sesion else "Fuera de caja", m.usuario.get_full_name() or m.usuario.username]
          for m in MovimientoCaja.objects.filter(tipo=MovimientoCaja.Tipo.EGRESO, **dias("fecha", d["desde"], d["hasta"]))
          .select_related("sesion", "usuario", "persona", "tipo_gasto").order_by("fecha") if m.es_gasto])


def _hojas_mesas(d, hoja):
    hoja("Platos quitados", ["Fecha", "Mesa", "Plato", "Cantidad", "Valor", "Motivo", "Mozo", "Quitó"],
         [[timezone.localtime(i.creado).strftime("%d/%m/%Y %H:%M"), i.cuenta.titulo, i.descripcion, i.cantidad, i.subtotal,
           i.motivo_anulacion, i.cuenta.mozo.get_full_name(), i.anulado_por.get_full_name() if i.anulado_por else ""]
          for i in d["mesas"]["quitados"]])


def _hojas_inventario(d, hoja):
    inv = d["inventario"]
    hoja("Inventario", ["Concepto", "Valor"], [["Valor del stock (al costo)", inv["valor"]], ["Productos con stock", inv["con_stock"]],
                                              ["Productos sin costo", inv["sin_costo"]]])
    if inv.get("tomas"):
        hoja("Tomas de inventario", ["Toma", "Nombre", "Aplicada", "Por", "Faltante (costo)", "Sobrante (costo)"],
             [[t.pk, t.nombre, timezone.localtime(t.cerrada_en).strftime("%d/%m/%Y %H:%M"), str(t.cerrada_por or ""), t.faltante, t.sobrante]
              for t in inv["tomas"]])


def _hoja_antiguedad(hoja, titulo, quien, a):
    from .servicios import TRAMOS

    hoja(titulo, [quien] + [t[0] for t in TRAMOS] + ["Total"],
         [[f["nombre"], *f["montos"], f["total"]] for f in a["filas"]] + [["Total", *[t["total"] for t in a["tramos"]], a["total"]]])


def _hojas_clientes(d, hoja):
    if d.get("cli"):
        cl = d["cli"]
        hoja("Clientes del periodo", ["Cliente", "Documento", "Compró S/", "Veces", "Promedio", "Última vez", "Nuevo"],
             [[f["cliente"].nombre, f["cliente"].documento, f["total"], f["n"], f["promedio"], timezone.localtime(f["ultima"]).strftime("%d/%m/%Y"),
               "Sí" if f["nuevo"] else ""] for f in cl["filas"]]
             + [[], ["Clientes nuevos", "", cl["nuevos"]["total"], cl["nuevos"]["n"]], ["Clientes que volvieron", "", cl["recurrentes"]["total"], cl["recurrentes"]["n"]],
                ["Ventas sin cliente", "", cl["sin_cliente"]["total"], cl["sin_cliente"]["n"]]])
    if d.get("ant_cobrar") and d["ant_cobrar"]["total"]:
        _hoja_antiguedad(hoja, "Antigüedad por cobrar", "Cliente", d["ant_cobrar"])
    if d.get("deudores"):
        hoja("Deudores", ["Cliente", "Documento", "Debe", "Vencido", "Días de atraso", "Días sin pagar", "Celular"],
             [[f["cliente"].nombre, f["cliente"].documento, f["saldo"], f["vencido"], f["dias_vencido"] or "", f["dias"], f["cliente"].telefono]
              for f in d["deudores"]["filas"]])
    if d.get("cuotas_vencidas"):
        hoja("Cuotas vencidas", ["Cliente", "Documento", "Debe", "Cuotas", "Días de atraso", "Celular"],
             [[f["nombre"], f["documento"], f["debe"], f["cuotas"], f["dias"], f["telefono"]] for f in d["cuotas_vencidas"]["filas"]])


def _hojas_control(d, hoja):
    hoja("Cajas", ["Cajero", "Cajas cerradas", "Con diferencia", "Faltante", "Sobrante"],
         [[f["etiqueta"], f["cajas"], f["con_diferencia"], f["faltante"], f["sobrante"]] for f in d["cajas"]["filas"]])
    if d["rendiciones"]:
        hoja("Repartidores", ["Fecha", "Repartidor", "Debía (efectivo)", "Entregó", "Diferencia", "Recibió", "Nota"],
             [[timezone.localtime(r.fecha).strftime("%d/%m/%Y %H:%M"), r.nombre, r.efectivo_esperado, r.efectivo_recibido,
               r.diferencia, str(r.usuario), r.nota] for r in d["rendiciones"]])
    if d["conciliacion"]["hay"]:
        hoja("Conciliación", ["Método", "Días conciliados", "Según el sistema", "Según el banco", "Diferencia"],
             [[f["nombre"], f["n"], f["sistema"], f["banco"], f["dif"]] for f in d["conciliacion"]["por_metodo"]])
        if d["conciliacion"]["por_cajero"]:
            hoja("No llegaron", ["Cobró", "Cobros", "Monto"], [[f["etiqueta"], f["n"], f["total"]] for f in d["conciliacion"]["por_cajero"]])
    hoja("Anuladas", ["N°", "Fecha", "Total", "Motivo", "Vendió", "Anuló"],
         [[v.numero_str, timezone.localtime(v.fecha).strftime("%d/%m/%Y %H:%M"), v.total, v.motivo_anulacion,
           v.usuario.get_full_name(), v.anulada_por.get_full_name() if v.anulada_por else ""] for v in d["anuladas"]])
    rb = d["rebajas"]
    if rb["cortesias"] or rb["descuentos"]:
        fecha = lambda f: timezone.localtime(f).strftime("%d/%m/%Y %H:%M")
        nom = lambda u: (u.get_full_name() or u.username) if u else ""
        hoja("Cortesías y descuentos", ["Fecha", "N°", "Tipo", "Detalle", "Valor", "Motivo", "Atendió", "Autorizó"],
             [[fecha(i.venta.fecha), i.venta.numero_str, "Cortesía", f"{i.cantidad:g} × {i.descripcion}", i.valor, i.cortesia_motivo,
               nom(i.venta.atendio or i.venta.usuario), nom(i.cortesia_por)] for i in rb["cortesias"]]
             + [[fecha(v.fecha), v.numero_str, "Descuento", f"Venta de {v.subtotal}", v.descuento, v.descuento_motivo,
                 nom(v.atendio or v.usuario), nom(v.descuento_por)] for v in rb["descuentos"]])


def _hojas_comparacion(d, hoja):
    cm = d["cmp"]
    hoja("Comparación", ["", f"{cm['ahora']['desde']:%d/%m/%Y} al {cm['ahora']['hasta']:%d/%m/%Y}",
                         f"{cm['antes']['desde']:%d/%m/%Y} al {cm['antes']['hasta']:%d/%m/%Y}", "Variación %"],
         [["Total vendido", cm["ahora"]["total"], cm["antes"]["total"], cm["ahora"]["var_total"]],
          ["Ventas", cm["ahora"]["n"], cm["antes"]["n"], cm["ahora"]["var_n"]],
          ["Ticket promedio", cm["ahora"]["promedio"], cm["antes"]["promedio"], cm["ahora"]["var_promedio"]],
          ["Venta por día", cm["ahora"]["por_dia"], cm["antes"]["por_dia"], cm["ahora"]["var_por_dia"]], [],
          ["Producto", "Vendido ahora", "Vendido antes", "Diferencia S/"]]
         + [[f["nombre"], f["total_ahora"], f["total_antes"], f["dif"]] for f in cm["subieron"] + cm["bajaron"]])


@permiso_requerido("reportes.ver")
def dinero(request):
    """Flujo de caja día por día: lo que entró, lo que salió y dónde quedó."""
    from .flujo import por_dia

    from ventas.conciliacion import de_donde

    desde, hasta, atajo = s.periodo(request)
    d = por_dia(desde, hasta)
    dd = de_donde(desde, hasta)
    if request.GET.get("excel"):
        from openpyxl import Workbook
        from openpyxl.styles import Font

        from core.excel import a_bytes

        wb = Workbook()
        ws = wb.active
        ws.title = "Dinero del día"
        ws.append(["Día", "Efectivo", *d["metodos"], "Otros ingresos", "Total entró", "Salió de cajas", "Salió fuera de caja",
                   "Comisión del banco o POS", "Total salió", "Neto", "Retirado (dueño)", "Quedó en cajones", "Diferencia de caja", "Diferencia con el banco",
                   "Fiado vendido (no es dinero)"])
        for c in ws[1]:
            c.font = Font(bold=True)

        def fila(etiqueta, f, metodos, quedo):
            return [etiqueta, f["efectivo"], *[m["total"] for m in metodos], f["ingresos"], f["entro"], f["salio_cajas"], f["salio_fuera"],
                    f["comision"], f["salio"], f["neto"], f["retirado"], quedo, f["dif_caja"], f["dif_conciliacion"], f["fiado"]]

        for f in reversed(d["filas"]):
            ws.append([float(x) if hasattr(x, "quantize") else x for x in fila(f["dia"].strftime("%d/%m/%Y"), f, f["metodos"], f["quedo"])])
        ws.append([float(x) if hasattr(x, "quantize") else x for x in fila("Total", d["total"], d["total"]["metodos"], None)])
        for c in ws[ws.max_row]:
            c.font = Font(bold=True)
        ws.freeze_panes = "B2"
        w2 = wb.create_sheet("De dónde entró")
        w2.append(["Origen", "Cobros", *[c[1] for c in dd["columnas"]], "Total"])
        for f in dd["filas"]:
            w2.append([f["nombre"], f["n"], *[float(v) for v in f["valores"]], float(f["total"])])
        w2.append(["Total", dd["n"], *[float(v) for v in dd["totales"]], float(dd["total"])])
        for c in w2[1] + w2[w2.max_row]:
            c.font = Font(bold=True)
        resp = HttpResponse(a_bytes(wb), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        resp["Content-Disposition"] = content_disposition_header(True, f"dinero_{desde:%Y%m%d}_{hasta:%Y%m%d}.xlsx")
        return resp
    if request.GET.get("formato") == "a4":
        from core.documentos import documento

        return documento(request, "reportes/dinero_a4.html", {**d, "dd": dd, "desde": desde, "hasta": hasta},
                         f"Dinero {desde:%d-%m-%Y} al {hasta:%d-%m-%Y}")
    query = request.GET.copy()
    query.pop("excel", None)
    return render(request, "reportes/dinero.html", {**d, "dd": dd, "desde": desde, "hasta": hasta, "atajo": atajo, "atajos": s.ATAJOS,
                                                    "query": query, "con_caja": modulo_activo(request.user, "caja"), "a4": True})


@permiso_requerido("reportes.ver")
def meta(request):
    """La meta de ventas del mes en curso (sigue para los meses siguientes hasta que se cambie)."""
    from decimal import Decimal

    from django import forms
    from django.contrib import messages
    from django.shortcuts import redirect
    from django.urls import reverse

    from . import metas

    hoy = timezone.localdate()

    class MetaForm(forms.Form):
        monto = forms.DecimalField(label=f"¿Cuánto quieres vender en {metas.MESES[hoy.month - 1]}?", min_value=Decimal("1"),
                                   max_digits=12, decimal_places=2,
                                   help_text="Ventas y cuotas cobradas del mes. Sigue igual los meses siguientes hasta que la cambies.",
                                   widget=forms.NumberInput(attrs={"step": "1", "inputmode": "decimal", "autofocus": True}))

    actual = metas.meta_de(hoy.year, hoy.month)
    form = MetaForm(request.POST or None, initial={"monto": actual})
    if request.method == "POST" and form.is_valid():
        metas.poner(hoy.year, hoy.month, form.cleaned_data["monto"], request.user)
        messages.success(request, "Meta guardada.")
        return redirect("reportes:inicio")
    return render(request, "core/form.html", {"form": form, "titulo": "Meta de ventas", "subtitulo": f"{metas.MESES[hoy.month - 1]} {hoy.year}",
                                              "cancelar": reverse("reportes:inicio"), "breadcrumb": [("Reportes", reverse("reportes:inicio"))]})
