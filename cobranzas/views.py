from datetime import date, timedelta

from django.contrib import messages
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, F, Q, Sum
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import content_disposition_header
from django.views.decorators.http import require_POST

from clientes.models import Cliente
from clientes.servicios import ClienteError, resolver_cliente
from core.models import Ajustes
from core.permisos import permiso_requerido, puede
from core.utils import dias

from .forms import ConfigForm, EditarInscripcionForm, InscripcionForm, PlanForm
from .models import CERO, Asistencia, Config, Congelamiento, Cuota, Inscripcion, Pago, PagoCuota, Plan
from .servicios import (CobranzaError, adelantar, agrupar_por_cliente, al_dia, anular_pago, cambiar_precio, cobrar, codigo_carne,
                        congelar, dar_baja, descongelar, dias_congelados, enlace_whatsapp, estado_ingreso, exonerar, inscribir,
                        para_ingreso, pendientes, por_codigo, por_vencer, quitar_mora, reactivar, registrar_ingreso, resumen, usar_sesion,
                        vencidas, ya_no_vienen, baja_por_ausencia, entra_solo)

BC = ("Cobranzas", "cobranzas:inicio")


def _bc():
    return [(BC[0], reverse(BC[1]))]


def _excel(nombre, encabezados, filas):
    from openpyxl import Workbook
    from openpyxl.styles import Font

    from core.excel import a_bytes

    wb = Workbook()
    ws = wb.active
    ws.title = nombre[:30]
    ws.append(encabezados)
    for c in ws[1]:
        c.font = Font(bold=True)
    for f in filas:
        ws.append(f)
    resp = HttpResponse(a_bytes(wb), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    resp["Content-Disposition"] = content_disposition_header(True, f"{nombre.lower().replace(' ', '_')}_{timezone.localdate():%Y%m%d}.xlsx")
    return resp


# --- Inicio ---------------------------------------------------------------------------

@permiso_requerido("cobranzas.ver")
def inicio(request):
    al_dia()
    hoy = timezone.localdate()
    if not Plan.objects.exists() and puede(request.user, "cobranzas.gestionar"):
        messages.info(request, "Empieza creando tus planes (por ejemplo: «Mensual», «Curso de 6 meses»).")
        return redirect("cobranzas:planes")
    morosos = agrupar_por_cliente(vencidas(hoy), hoy)
    proximos = agrupar_por_cliente(por_vencer(hoy), hoy)
    for g in morosos[:8] + proximos[:8]:
        g["wa"] = enlace_whatsapp(g["cliente"], g["cuotas"], hoy)
    return render(request, "cobranzas/inicio.html", {
        "r": resumen(hoy), "morosos": morosos[:8], "n_morosos": len(morosos), "proximos": proximos[:8], "n_proximos": len(proximos),
        "ultimos": Pago.objects.filter(anulado=False).select_related("cliente", "usuario")[:8],
        "cfg": Config.cargar(), "hoy": hoy, "n_ausentes": len(ya_no_vienen(hoy)),
    })


@permiso_requerido("cobranzas.ver")
def buscar(request):
    """Buscador rápido: lleva a la cuenta del cliente (por nombre, DNI, celular o nombre del alumno)."""
    q = request.GET.get("q", "").strip()
    resultados = []
    if len(q) >= 2:
        qs = Inscripcion.objects.select_related("cliente", "plan")
        for palabra in q.split():
            qs = qs.filter(Q(cliente__nombre__icontains=palabra) | Q(alumno__icontains=palabra)
                           | Q(cliente__numero_documento__startswith=palabra) | Q(cliente__telefono__icontains=palabra))
        vistos = set()
        for i in qs.order_by("estado", "cliente__nombre")[:30]:
            if i.cliente_id in vistos:
                continue
            vistos.add(i.cliente_id)
            resultados.append(i)
    return render(request, "cobranzas/partials/buscar.html", {"resultados": resultados[:10], "q": q})


# --- Cuenta de un cliente: sus inscripciones, cuotas y el cobro ----------------------

@permiso_requerido("cobranzas.ver")
def cuenta(request, pk):
    c = get_object_or_404(Cliente, pk=pk)
    al_dia()
    hoy = timezone.localdate()
    inscripciones = list(c.inscripciones.select_related("plan").order_by("estado", "-inicio"))
    cuotas = list(Cuota.objects.filter(inscripcion__cliente=c).select_related("inscripcion__plan").order_by("vence", "numero"))
    por_insc = {}
    for q in cuotas:
        por_insc.setdefault(q.inscripcion_id, []).append(q)
    for i in inscripciones:
        lista = por_insc.get(i.pk, [])
        i.lista_cuotas = lista
        # las ya cerradas (pagadas o exoneradas) más antiguas se esconden: se ven las 3 últimas y todo lo pendiente
        cerradas = [q for q in lista if q.pendiente == 0]
        for q in cerradas[:-3]:
            q.oculta = True
        i.n_ocultas = max(0, len(cerradas) - 3)
        i.debe = sum((q.pendiente for q in lista), CERO)
        i.vencido = sum((q.pendiente for q in lista if q.vencida(hoy)), CERO)
    pend = list(pendientes(c))
    wa_cuotas = [q for q in pend if q.vence <= hoy + timedelta(days=Config.cargar().dias_aviso)] or pend[:3]
    from core.models import Ajustes
    from ventas.models import NO_ES_DINERO, MetodoPago

    aj = Ajustes.cargar()
    aceptados = aj.metodos_aceptados
    cfg = Config.cargar()
    if aj.usa_ingreso or cfg.congelar_dias or any(i.plan.clases for i in inscripciones):  # gimnasio o paquete: vigencia, ingresos, sesiones
        extra = {x.pk: x for x in para_ingreso(c.inscripciones.all())}
        for i in inscripciones:
            x = extra[i.pk]
            i.ingreso = estado_ingreso(x, hoy, cfg)
            i.congelamientos_lista = [g for g in x.congelamientos.all() if g.hasta >= hoy]
            i.ultimos_ingresos = list(x.asistencias.all()[:5])
            i.puede_congelar = (cfg.congelar_dias and i.estado != Inscripcion.Estado.BAJA
                                and not (i.plan.frecuencia == Plan.Frecuencia.UNICO and not i.plan.duracion_dias))
            i.congelo = dias_congelados(x, hoy.year)
            if aj.usa_ingreso and i.estado != Inscripcion.Estado.BAJA:
                i.carne = datos_carne(request, x, 120)
    from core.recibo import enlace
    from core.utils import enlace_whatsapp as wa

    from .servicios import texto_recibo

    pagos = list(c.pagos_cobranza.select_related("usuario").prefetch_related("detalles__cuota__inscripcion__plan", "comprobantes")[:30])
    for p in pagos:  # cada recibo se puede mandar por WhatsApp (al celular del cliente, o elegir a quién)
        t = texto_recibo(p, aj.nombre_mostrar, enlace(request, "c", p.pk))
        p.wa = wa(c.telefono, t) or wa(None, t)
    return render(request, "cobranzas/cuenta.html", {
        "cfg": cfg, "usa_ingreso": aj.usa_ingreso,
        "c": c, "inscripciones": inscripciones, "pendientes": pend, "hoy": hoy,
        "total": sum((q.falta for q in pend), CERO), "vencido": sum((q.falta for q in pend if q.vence < hoy), CERO),
        "pagos": pagos, "recien": request.GET.get("recibo", ""),
        "recien_pago": next((p for p in pagos if str(p.pk) == request.GET.get("recibo") and not p.anulado), None),
        "metodos": [(k, v) for k, v in MetodoPago.choices if k in aceptados and k not in NO_ES_DINERO],
        "wa": enlace_whatsapp(c, wa_cuotas, hoy) if wa_cuotas else "",
        "planes_activos": Plan.objects.filter(activo=True).exists(),
        **_comprobante_inicial(),
    })


def _comprobante_inicial():
    """Boleta o factura al cobrar cuotas: solo con el módulo de facturación; viene marcado lo que el negocio puso por defecto."""
    from facturacion.servicios import activo, propuesta

    return {"con_comprobante": activo(), "comp_inicial": propuesta()}


@permiso_requerido("cobranzas.cobrar")
@require_POST
def cobrar_vista(request, pk):
    from facturacion.servicios import ComprobanteError, activo, desde_formulario, enviar_seguro

    c = get_object_or_404(Cliente, pk=pk)
    try:
        sol = desde_formulario(request.POST) if activo() else None
        p = cobrar(c, request.POST.getlist("cuota"), request.POST.get("monto"), request.POST.get("metodo"), request.user,
                   request.POST.get("nota"), request.POST.get("referencia"), comprobante=sol)
        cp = enviar_seguro(getattr(p, "_comprobante", None))
        messages.success(request, f"Cobrado S/ {p.monto:.2f} ({f'{cp.get_tipo_display()} {cp.numero_str}' if cp else f'recibo {p.numero}'}).")
        return redirect(reverse("cobranzas:cuenta", args=[pk]) + f"?recibo={p.pk}")
    except (CobranzaError, ComprobanteError) as e:
        messages.error(request, str(e))
    return redirect("cobranzas:cuenta", pk=pk)


@permiso_requerido("cobranzas.ver")
def recibo_imagen(request, pk):
    """El recibo como imagen, para mandarlo como archivo por WhatsApp desde el menú Compartir del celular."""
    from core.models import Ajustes
    from core.recibo import respuesta_png

    from .servicios import lineas_recibo

    p = get_object_or_404(Pago.objects.prefetch_related("detalles__cuota__inscripcion__plan", "comprobantes"), pk=pk)
    aj = Ajustes.cargar()
    return respuesta_png(lineas_recibo(p, aj.nombre_mostrar), f"recibo-{p.numero}.png", "Sistema PyrSoft" if aj.ticket_pyrsoft else "")


@permiso_requerido("cobranzas.ver")
def recibo(request, pk):
    p = get_object_or_404(Pago.objects.select_related("cliente", "usuario"), pk=pk)
    from .servicios import pendientes as pend

    detalles = p.detalles.select_related("cuota__inscripcion__plan")
    queda = sum((q.falta for q in pend(p.cliente)), CERO)
    cp = next((x for x in p.comprobantes.all() if not x.es_nota), None)  # su boleta o factura, si se emitió
    return render(request, "impresion/recibo_cobranza.html", {"p": p, "detalles": detalles, "queda": queda, "cp": cp})


@permiso_requerido("cobranzas.gestionar")
@require_POST
def anular(request, pk):
    p = get_object_or_404(Pago, pk=pk)
    try:
        p = anular_pago(p, request.user, request.POST.get("motivo"))
        from facturacion.servicios import enviar_seguro

        notas = [enviar_seguro(n) for n in getattr(p, "_notas", None) or []]
        messages.success(request, f"Recibo {p.numero} anulado. Las cuotas vuelven a quedar pendientes."
                                  + "".join(f" Nota de crédito {n.numero_str}." for n in notas if n))
    except CobranzaError as e:
        messages.error(request, str(e))
    return redirect("cobranzas:cuenta", pk=p.cliente_id)


# --- Inscripciones -----------------------------------------------------------------

@permiso_requerido("cobranzas.ver")
def inscritos(request):
    al_dia()
    q = request.GET.get("q", "").strip()
    plan = request.GET.get("plan", "")
    estado = request.GET.get("estado", "ACT")
    qs = Inscripcion.objects.select_related("cliente", "plan")
    if estado in Inscripcion.Estado.values:
        qs = qs.filter(estado=estado)
    if plan.isdigit():
        qs = qs.filter(plan_id=plan)
    for palabra in q.split():
        qs = qs.filter(Q(cliente__nombre__icontains=palabra) | Q(alumno__icontains=palabra)
                       | Q(cliente__numero_documento__startswith=palabra) | Q(cliente__telefono__icontains=palabra))
    hoy = timezone.localdate()
    from .servicios import PENDIENTE

    deuda = {}
    for fila in (Cuota.objects.filter(inscripcion__in=qs, anulada=False).annotate(falta=PENDIENTE).filter(falta__gt=0)
                 .values("inscripcion_id").annotate(t=Sum("falta"), v=Sum("falta", filter=Q(vence__lt=hoy)))):
        deuda[fila["inscripcion_id"]] = fila
    # antigüedad, cuotas pagadas y lo pagado en cuotas (subconsultas: sin duplicar filas)
    from django.db.models import DecimalField, IntegerField, OuterRef, Subquery
    from django.db.models.functions import Coalesce

    pagadas = (Cuota.objects.filter(inscripcion=OuterRef("pk"), numero__gt=0, anulada=False, monto__gt=0, pagado__gte=F("monto"))
               .values("inscripcion").annotate(n=Count("id")).values("n"))
    pagado = (PagoCuota.objects.filter(cuota__inscripcion=OuterRef("pk"), pago__anulado=False)
              .values("cuota__inscripcion").annotate(t=Sum("monto")).values("t"))
    qs = qs.annotate(meses_pagados=Coalesce(Subquery(pagadas, output_field=IntegerField()), 0),
                     total_pagado=Coalesce(Subquery(pagado, output_field=DecimalField(max_digits=12, decimal_places=2)), CERO))
    orden = request.GET.get("orden", "")
    qs = qs.order_by(*{"antiguos": ("inicio", "cliente__nombre"), "meses": ("-meses_pagados", "inicio"),
                       "pagado": ("-total_pagado", "inicio")}.get(orden, ("cliente__nombre", "alumno")))
    if request.GET.get("excel"):
        return _excel("Inscritos", ["Cliente", "Documento", "Celular", "Alumno o socio", "Plan", "Precio", "Empezó", "Antigüedad",
                                    "Cuotas pagadas", "Pagado en cuotas", "Estado", "Debe", "Vencido"],
                      [[i.cliente.nombre, i.cliente.numero_documento, i.cliente.telefono, i.alumno, i.plan.nombre, float(i.precio),
                        i.inicio, antiguedad(i.inicio, hoy), i.meses_pagados, float(i.total_pagado), i.get_estado_display(),
                        float(deuda.get(i.pk, {}).get("t") or 0), float(deuda.get(i.pk, {}).get("v") or 0)]
                       for i in qs[:20000]])
    pagina = Paginator(qs, 40).get_page(request.GET.get("page"))
    for i in pagina.object_list:
        d = deuda.get(i.pk, {})
        i.debe, i.vencido = d.get("t") or CERO, d.get("v") or CERO
        i.antiguedad = antiguedad(i.inicio, hoy)
    query = request.GET.copy()
    query.pop("page", None)
    return render(request, "cobranzas/inscritos.html", {
        "pagina": pagina, "query": query, "f": {"q": q, "plan": plan, "estado": estado, "orden": orden},
        "ordenes": [("", "Por nombre"), ("antiguos", "Más antiguos"), ("meses", "Más cuotas pagadas"), ("pagado", "Más pagado")],
        "planes": Plan.objects.all(),
        "estados": [("ACT", "Activos"), ("TER", "Terminados"), ("BAJ", "De baja"), ("todos", "Todos")],
    })


def antiguedad(inicio, hoy):
    """«1 año y 4 meses», «5 meses», «3 semanas»: desde cuándo es socio."""
    if inicio > hoy:
        return "Aún no empieza"
    meses = (hoy.year - inicio.year) * 12 + hoy.month - inicio.month - (1 if hoy.day < inicio.day else 0)
    if meses < 1:
        dias_ = (hoy - inicio).days
        return "Desde hoy" if dias_ == 0 else (f"{dias_} día{'s' if dias_ != 1 else ''}" if dias_ < 14 else f"{dias_ // 7} semanas")
    a, m = divmod(meses, 12)
    partes = ([f"{a} año{'s' if a != 1 else ''}"] if a else []) + ([f"{m} mes{'es' if m != 1 else ''}"] if m else [])
    return " y ".join(partes)


@permiso_requerido("cobranzas.inscribir")
def nueva_inscripcion(request):
    planes = Plan.objects.filter(activo=True)
    if not planes.exists():
        messages.warning(request, "Primero crea un plan.")
        return redirect("cobranzas:planes" if puede(request.user, "cobranzas.gestionar") else "cobranzas:inicio")
    inicial = {}
    cliente = None
    if request.GET.get("cliente", "").isdigit():
        cliente = Cliente.objects.filter(pk=request.GET["cliente"]).first()
        if cliente:
            inicial = {"cliente_id": cliente.pk, "nombre": cliente.nombre, "documento": cliente.numero_documento, "telefono": cliente.telefono}
    f = InscripcionForm(request.POST or None, initial=inicial)
    if request.method == "POST" and f.is_valid():
        d = f.cleaned_data
        try:
            if d["precio"] not in (None, "") and d["precio"] != d["plan"].precio and not puede(request.user, "ventas.precio"):
                raise CobranzaError(f"El plan cuesta S/ {d['plan'].precio:.2f}. Un precio especial lo pone quien tiene permiso de "
                                    "cambiar precios (Administración).")
            cli = resolver_cliente(d["cliente_id"], d["nombre"], d["documento"])
            if cli and d["telefono"] and not cli.telefono:
                cli.telefono = d["telefono"]
                cli.save(update_fields=["telefono"])
            insc = inscribir(cli, d["plan"], request.user, d["inicio"], d["precio"], d["dia_pago"], d["alumno"], d["nota"],
                             d["cobrar_matricula"])
            promo = ""
            if insc.promo_pct:
                q = insc.cuotas.filter(numero=1).first()
                promo = (f" Con la promoción: {'gratis' if insc.promo_pct == 100 else f'{insc.promo_pct}% menos'} "
                         + ("la primera cuota" if insc.promo_meses == 1 else f"las primeras {insc.promo_meses} cuotas")
                         + (f" (S/ {q.monto:.2f})" if q and insc.promo_pct < 100 else "") + ".")
            messages.success(request, f"{insc.quien} inscrito en {insc.plan.nombre}." + promo
                             + (" Ya puedes cobrarle." if puede(request.user, "cobranzas.cobrar") and insc.cuotas.filter(monto__gt=0).exists() else ""))
            return redirect("cobranzas:cuenta", pk=cli.pk)
        except (ClienteError, CobranzaError) as e:
            f.add_error(None, str(e))
    return render(request, "cobranzas/inscribir.html", {"form": f, "planes": planes, "cliente": cliente, "breadcrumb": _bc()})


@permiso_requerido("cobranzas.inscribir")
def editar_inscripcion(request, pk):
    insc = get_object_or_404(Inscripcion.objects.select_related("cliente", "plan"), pk=pk)
    precio_antes = insc.precio
    f = EditarInscripcionForm(request.POST or None, instance=insc)
    if request.method == "POST" and f.is_valid() and f.cleaned_data["precio"] != precio_antes and not puede(request.user, "ventas.precio"):
        f.add_error("precio", "Cambiar el precio lo hace quien tiene permiso de cambiar precios (Administración).")
    if request.method == "POST" and f.is_valid():
        insc = f.save(commit=False)
        insc.precio = precio_antes
        insc.save()
        if f.cleaned_data["precio"] != precio_antes:
            n = cambiar_precio(insc, f.cleaned_data["precio"], request.user)
            messages.info(request, f"Precio nuevo: S/ {insc.precio:.2f}" + (f" ({n} cuota{'s' if n != 1 else ''} pendiente{'s' if n != 1 else ''} actualizada{'s' if n != 1 else ''})." if n else "."))
        messages.success(request, "Inscripción guardada.")
        return redirect("cobranzas:cuenta", pk=insc.cliente_id)
    return render(request, "core/form.html", {
        "form": f, "titulo": f"{insc.quien} · {insc.plan.nombre}", "cancelar": reverse("cobranzas:cuenta", args=[insc.cliente_id]),
        "breadcrumb": _bc() + [(insc.cliente.nombre, reverse("cobranzas:cuenta", args=[insc.cliente_id]))],
        "ayuda": "El precio nuevo se aplica a las cuotas que aún no vencen ni tienen pagos, y a las que vengan. El día de pago, a las cuotas que se generen desde ahora."})


@permiso_requerido("cobranzas.inscribir")
@require_POST
def accion_inscripcion(request, pk, accion):
    insc = get_object_or_404(Inscripcion, pk=pk)
    try:
        if accion == "baja":
            n = dar_baja(insc, request.user, request.POST.get("motivo"))
            messages.success(request, f"{insc.quien} quedó de baja." + (f" Se quitaron {n} cuota{'s' if n != 1 else ''} que aún no vencían." if n else ""))
        elif accion == "reactivar":
            reactivar(insc, request.user)
            messages.success(request, f"{insc.quien} vuelve a estar activo." + (
                f" Empieza de nuevo desde hoy a S/ {insc.precio:.2f}; no se le cobran los meses que no vino." if insc.plan.es_indefinido else ""))
        elif accion == "adelantar":
            n = adelantar(insc, request.POST.get("n") or 1)
            messages.success(request, f"Se agregaron {n} periodo{'s' if n != 1 else ''} para pagar por adelantado.")
    except CobranzaError as e:
        messages.error(request, str(e))
    return redirect("cobranzas:cuenta", pk=insc.cliente_id)


@permiso_requerido("cobranzas.gestionar")
@require_POST
def accion_cuota(request, pk, accion):
    cuota = get_object_or_404(Cuota.objects.select_related("inscripcion__plan"), pk=pk)
    try:
        if accion == "exonerar":
            exonerar(cuota, request.user, request.POST.get("motivo"))
            messages.success(request, f"{cuota.concepto} exonerada.")
        elif accion == "mora":
            quitar_mora(cuota, request.user, request.POST.get("motivo"))
            messages.success(request, f"Se quitó la mora de {cuota.concepto}.")
    except CobranzaError as e:
        messages.error(request, str(e))
    return redirect("cobranzas:cuenta", pk=cuota.inscripcion.cliente_id)


# --- Morosos y por vencer ------------------------------------------------------------

@permiso_requerido("cobranzas.ver")
def ausentes(request):
    """Los que ya no vienen: sugerencia de darlos de baja (lo hace quien puede exonerar, porque se exoneran sus cuotas)."""
    al_dia()
    hoy = timezone.localdate()
    if request.method == "POST":
        if not puede(request.user, "cobranzas.gestionar"):
            messages.error(request, "Solo Administración puede dar de baja desde esta lista.")
            return redirect("cobranzas:ausentes")
        lista = {a["insc"].pk: a["insc"] for a in ya_no_vienen(hoy)}
        ids = request.POST.getlist("insc")
        hechos, exoneradas = 0, 0
        for i in ids:
            insc = lista.get(int(i)) if str(i).isdigit() else None
            if insc is None:
                continue
            try:
                exoneradas += baja_por_ausencia(insc, request.user)
                hechos += 1
            except CobranzaError as e:
                messages.error(request, str(e))
        if hechos:
            messages.success(request, f"{hechos} dado{'s' if hechos != 1 else ''} de baja"
                             + (f"; se exoneraron {exoneradas} cuota{'s' if exoneradas != 1 else ''} de meses que no vino" if exoneradas else "")
                             + ". Si vuelven, se reactivan y empiezan de nuevo ese día.")
        return redirect("cobranzas:ausentes")
    from core.models import Ajustes

    return render(request, "cobranzas/ausentes.html", {"lista": ya_no_vienen(hoy), "cfg": Config.cargar(), "hoy": hoy,
                                                       "usa_ingreso": Ajustes.cargar().usa_ingreso})


@permiso_requerido("cobranzas.ver")
def morosos(request):
    al_dia()
    hoy = timezone.localdate()
    ver = "proximos" if request.GET.get("ver") == "proximos" else "vencidos"
    plan = request.GET.get("plan", "")
    cuotas = por_vencer(hoy) if ver == "proximos" else vencidas(hoy)
    if plan.isdigit():
        cuotas = cuotas.filter(inscripcion__plan_id=plan)
    grupos = agrupar_por_cliente(cuotas, hoy)
    if request.GET.get("excel"):
        return _excel("Morosos" if ver == "vencidos" else "Por vencer",
                      ["Cliente", "Documento", "Celular", "Alumno o socio", "Cuotas", "Debe", "Días de atraso"],
                      [[g["cliente"].nombre, g["cliente"].numero_documento, g["cliente"].telefono, ", ".join(g["quienes"]),
                        ", ".join(c.concepto for c in g["cuotas"]), float(g["total"]), g["atraso"] if ver == "vencidos" else 0]
                       for g in grupos])
    for g in grupos:
        g["wa"] = enlace_whatsapp(g["cliente"], g["cuotas"], hoy)
    return render(request, "cobranzas/morosos.html", {
        "grupos": grupos, "ver": ver, "plan": plan, "planes": Plan.objects.all(),
        "total": sum((g["total"] for g in grupos), CERO), "cfg": Config.cargar(), "es_vencidos": ver == "vencidos", "hoy": hoy,
    })


# --- Planes y configuración ----------------------------------------------------------

@permiso_requerido("cobranzas.gestionar")
def planes(request):
    lista = Plan.objects.annotate(activos=Count("inscripciones", filter=Q(inscripciones__estado=Inscripcion.Estado.ACTIVA)))
    return render(request, "cobranzas/planes.html", {"planes": lista, "cfg": Config.cargar()})


@permiso_requerido("cobranzas.gestionar")
def plan_form(request, pk=None):
    plan = get_object_or_404(Plan, pk=pk) if pk else None
    anterior = plan.precio if plan else None
    f = PlanForm(request.POST or None, instance=plan)
    if request.method == "POST" and f.is_valid():
        from core.bitacora import anotar

        from .servicios import aplicar_precio_plan

        with transaction.atomic():
            p = f.save()
            if plan and f.cleaned_data.get("aplicar_inscritos") and p.precio != anterior:
                avisos = aplicar_precio_plan(p, anterior)
                anotar("cobranza.precio_plan", f"{p.nombre}: de S/ {anterior:.2f} a S/ {p.precio:.2f} para {len(avisos)} inscrito{'s' if len(avisos) != 1 else ''}",
                       objeto=p, usuario=request.user)
                return render(request, "cobranzas/plan_avisos.html", {"plan": p, "anterior": anterior, "avisos": avisos})
        messages.success(request, f"Plan «{p.nombre}» guardado." + (" Los inscritos conservan su precio." if plan and p.precio != anterior else ""))
        return redirect("cobranzas:planes")
    return render(request, "core/form.html", {
        "form": f, "titulo": f"Editar {plan.nombre}" if plan else "Nuevo plan", "cancelar": reverse("cobranzas:planes"),
        "breadcrumb": _bc() + [("Planes", reverse("cobranzas:planes"))],
        "ayuda": "Mensual sin número de cuotas = cobra cada mes hasta que se dé de baja (gimnasio). Trimestral, semestral o anual = "
                 "se paga por adelantado cada 3, 6 o 12 meses. Con número de cuotas = un curso con duración fija. Pago único = una "
                 "sola vez (un taller); con días de vigencia sirve de pase diario o paquete (10 clases en 30 días)."})


@permiso_requerido("cobranzas.gestionar")
def configurar(request):
    cfg = Config.cargar()
    f = ConfigForm(request.POST or None, instance=cfg)
    if request.method == "POST" and f.is_valid():
        f.save()
        messages.success(request, "Configuración de cobranzas guardada.")
        return redirect("cobranzas:planes")
    return render(request, "core/form.html", {
        "form": f, "titulo": "Configuración de cobranzas", "cancelar": reverse("cobranzas:planes"),
        "breadcrumb": _bc() + [("Planes", reverse("cobranzas:planes"))],
        "ayuda": "La mora es opcional: un monto fijo que se suma a cada cuota atrasada pasados los días de gracia. "
                 "Se puede quitar en cada cuota."})


# --- Reporte -------------------------------------------------------------------------

@permiso_requerido("cobranzas.gestionar", "reportes.ver")
def reporte(request):
    hoy = timezone.localdate()
    try:
        anio, mes = (int(x) for x in request.GET.get("mes", "").split("-"))
        desde = date(anio, mes, 1)
    except (ValueError, TypeError):
        desde = hoy.replace(day=1)
    hasta = date(desde.year + desde.month // 12, desde.month % 12 + 1, 1)
    pagos = Pago.objects.filter(anulado=False, **dias("fecha", desde, antes_de=hasta)).select_related("cliente", "usuario")
    from ventas.models import MetodoPago

    nombres = dict(MetodoPago.choices)
    por_metodo = [{"metodo": nombres.get(m["metodo"], m["metodo"]), "t": m["t"], "n": m["n"]}
                  for m in pagos.values("metodo").annotate(t=Sum("monto"), n=Count("id")).order_by("-t")]
    por_plan = list(PagoCuota.objects.filter(pago__in=pagos).values("cuota__inscripcion__plan__nombre")
                    .annotate(t=Sum("monto")).order_by("-t"))
    por_usuario = list(pagos.values("usuario__first_name", "usuario__last_name", "usuario__username").annotate(t=Sum("monto"), n=Count("id")).order_by("-t"))
    cuotas_mes = Cuota.objects.filter(vence__gte=desde, vence__lt=hasta, anulada=False)
    emitido = cuotas_mes.aggregate(m=Sum("monto"), mo=Sum("mora"), p=Sum("pagado"))
    total_mes = (emitido["m"] or CERO) + (emitido["mo"] or CERO)
    # el color sale de lo que ya venció hasta hoy: el día 1 el mes en curso no debe salir en rojo por cuotas que aún no vencen
    ya = cuotas_mes.filter(vence__lte=hoy).aggregate(m=Sum("monto"), mo=Sum("mora"), p=Sum("pagado"))
    total_ya = (ya["m"] or CERO) + (ya["mo"] or CERO)
    pct_ya = round((ya["p"] or 0) * 100 / total_ya) if total_ya else None
    color_pct = "light border" if pct_ya is None else "success" if pct_ya >= 90 else "warning" if pct_ya >= 70 else "danger"
    nuevos = Inscripcion.objects.filter(inicio__gte=desde, inicio__lt=hasta).count()
    bajas = Inscripcion.objects.filter(estado=Inscripcion.Estado.BAJA, fin__gte=desde, fin__lt=hasta).count()
    if request.GET.get("excel"):
        return _excel(f"Cobros {desde:%Y-%m}", ["Recibo", "Fecha", "Cliente", "Documento", "Cuotas", "Método", "Monto", "Cobró"],
                      [[p.numero, timezone.localtime(p.fecha).replace(tzinfo=None), p.cliente.nombre, p.cliente.numero_documento,
                        ", ".join(f"{d.cuota.concepto} ({d.cuota.inscripcion.quien})" for d in p.detalles.all()),
                        p.get_metodo_display(), float(p.monto), p.usuario.get_full_name() or p.usuario.username]
                       for p in pagos.prefetch_related("detalles__cuota__inscripcion__cliente")])
    promo = [q for q in cuotas_mes.filter(nota__startswith="Promoción").select_related("inscripcion")]
    return render(request, "cobranzas/reporte.html", {
        "promo_n": len({q.inscripcion_id for q in promo}), "promo_monto": sum((q.inscripcion.precio - q.monto for q in promo), CERO),
        "desde": desde, "mes": f"{desde:%Y-%m}", "pagos": pagos[:300], "n_pagos": pagos.count(),
        "total": pagos.aggregate(t=Sum("monto"))["t"] or CERO, "por_metodo": por_metodo, "por_plan": por_plan, "por_usuario": por_usuario,
        "emitido": total_mes, "cobrado_emitido": emitido["p"] or CERO,
        "porcentaje": round((emitido["p"] or 0) * 100 / total_mes) if total_mes else None,
        "color_pct": color_pct, "pct_ya": pct_ya if total_ya != total_mes else None,  # solo si el mes aún tiene cuotas por vencer
        "nuevos": nuevos, "bajas": bajas,
        "se_achica": bajas > nuevos,  # más bajas que inscripciones: la tarjeta de bajas en amarillo
        "anulados": Pago.objects.filter(anulado=True, **dias("fecha", desde, antes_de=hasta)).select_related("cliente", "anulado_por"),
    })


# --- Gimnasios: control de ingreso, carné y congelar --------------------------------

def _ingreso_activo():
    from core.models import Ajustes

    return Ajustes.cargar().usa_ingreso


@permiso_requerido("cobranzas.ingreso")
def ingreso(request):
    """La puerta: se busca al socio (DNI, nombre, celular o el QR de su carné) y se ve si puede entrar."""
    if not _ingreso_activo():
        messages.info(request, "El control de ingreso se enciende en Datos del negocio → Funciones → Control de ingreso.")
        return redirect("cobranzas:inicio")
    al_dia()
    hoy = timezone.localdate()
    cfg = Config.cargar()
    q = request.GET.get("q", "").strip()
    encontrados, sonido = [], ""
    if q:
        insc = por_codigo(q)
        if insc:
            encontrados = list(para_ingreso(Inscripcion.objects.filter(pk=insc.pk)))
            e = estado_ingreso(encontrados[0], hoy, cfg)
            sonido = "" if e["puede"] else "debe"  # escaneó un carné que no puede entrar: otro pitido
            # carné escaneado y al día: entra sin pulsar nada (el código va firmado: no se puede inventar)
            if entra_solo(e, hoy) and puede(request.user, "cobranzas.ingreso"):
                try:
                    registrar_ingreso(encontrados[0], request.user)
                    request.session["entro"] = {"quien": insc.quien, "titulo": e["titulo"], "detalle": e["detalle"],
                                                "color": e["color"]}
                    return redirect("cobranzas:ingreso")
                except CobranzaError:
                    pass
        elif len(q) >= 2:
            qs = Inscripcion.objects.exclude(estado=Inscripcion.Estado.BAJA)
            for palabra in q.split():
                qs = qs.filter(Q(cliente__nombre__icontains=palabra) | Q(alumno__icontains=palabra)
                               | Q(cliente__numero_documento__startswith=palabra) | Q(cliente__telefono__icontains=palabra))
            encontrados = list(para_ingreso(qs.order_by("cliente__nombre", "alumno"))[:12])
        for i in encontrados:
            i.e = estado_ingreso(i, hoy, cfg)
    hoy_qs = Asistencia.objects.filter(**dias("fecha", hoy, hoy))
    entro = request.session.pop("entro", None) if not q else None
    # pase diario: el producto marcado «es un pase»; se cobra en Vender con el nombre del visitante
    pase = None
    if puede(request.user, "ventas.vender"):
        from productos.models import Variante

        pase = Variante.objects.filter(producto__da_ingreso=True, producto__activo=True, activa=True).select_related("producto").first()
    return render(request, "cobranzas/ingreso.html", {
        "entro": entro, "sonido": "ok" if entro else sonido, "pase": pase, "error": request.session.pop("ing_error", None),
        "q": q, "encontrados": encontrados, "hoy": hoy, "n_hoy": hoy_qs.count(),
        "ultimos": list(hoy_qs.select_related("inscripcion__cliente", "inscripcion__plan", "usuario")[:300]),
    })


def mi_carne(request, token):
    """«Mi carné»: la página pública (sin usuario) que el socio abre desde el enlace de WhatsApp y muestra en la puerta."""
    from django.http import Http404

    from .servicios import por_token_mi_carne

    insc = por_token_mi_carne(token)
    if insc is None or not _ingreso_activo():
        raise Http404
    insc = para_ingreso(Inscripcion.objects.filter(pk=insc.pk)).get()
    return render(request, "cobranzas/mi_carne.html", {**datos_carne(request, insc, 200), "negocio": Ajustes.cargar()})


@permiso_requerido("cobranzas.ingreso")
@require_POST
def ingreso_registrar(request, pk):
    if not _ingreso_activo():
        return redirect("cobranzas:inicio")
    insc = get_object_or_404(para_ingreso(Inscripcion.objects.all()), pk=pk)
    permitir = request.POST.get("permitir") == "1"
    # lo que pasó se muestra dentro de la pantalla (en la puerta se actualiza sin recargar)
    if permitir and not puede(request.user, "cobranzas.cobrar"):
        request.session["ing_error"] = "Solo quien cobra puede dejar pasar a alguien que no está al día."
        return redirect(reverse("cobranzas:ingreso") + f"?q={codigo_carne(insc)}")
    try:
        e = estado_ingreso(insc)
        registrar_ingreso(insc, request.user, permitir, request.POST.get("nota"))
        request.session["entro"] = {"quien": insc.quien, "titulo": "Entró sin estar al día" if permitir else e["titulo"],
                                    "detalle": e["detalle"], "color": "warning" if permitir else e["color"]}
        return redirect("cobranzas:ingreso")
    except CobranzaError as e:
        request.session["ing_error"] = str(e)
    return redirect(reverse("cobranzas:ingreso") + f"?q={codigo_carne(insc)}")


@permiso_requerido("cobranzas.ingreso")
@require_POST
def sesion(request, pk):
    """Paquete de sesiones (spa, terapias): descuenta una sesión sin pasar por la puerta ni por citas."""
    insc = get_object_or_404(para_ingreso(Inscripcion.objects.all()), pk=pk)
    try:
        usar_sesion(insc, request.user, request.POST.get("nota"))
        e = estado_ingreso(insc)
        messages.success(request, f"Sesión registrada. A {insc.quien} le queda{'' if e['quedan'] == 1 else 'n'} {e['quedan']}.")
    except CobranzaError as e:
        messages.error(request, str(e))
    return redirect("cobranzas:cuenta", pk=insc.cliente_id)


@permiso_requerido("cobranzas.ver")
def carne(request, pk):
    """El carné para imprimir (tamaño tarjeta, con logo y color del negocio) o mandar por WhatsApp."""
    insc = get_object_or_404(para_ingreso(Inscripcion.objects.all()), pk=pk)
    return render(request, "cobranzas/carne.html", datos_carne(request, insc))


def datos_carne(request, insc, tam=150):
    """Lo que muestra el carné (impreso, en la cuenta y en «Mi carné»): QR, estado de hoy, enlace y WhatsApp."""
    from core.utils import enlace_whatsapp as wa
    from core.utils import qr_svg

    from .servicios import token_mi_carne

    url = request.build_absolute_uri(reverse("mi_carne", args=[token_mi_carne(insc)]))
    texto = (f"Hola {insc.quien.split()[0]}, este es tu carné de {Ajustes.cargar().nombre_mostrar}: {url} "
             "Muéstralo al entrar. Puedes agregarlo a la pantalla de inicio de tu celular.")
    return {"i": insc, "qr": qr_svg(codigo_carne(insc), tam), "codigo": codigo_carne(insc), "e": estado_ingreso(insc),
            "url": url, "wa": wa(insc.cliente.telefono, texto) or wa(None, texto)}


@permiso_requerido("cobranzas.inscribir")
@require_POST
def congelar_vista(request, pk):
    insc = get_object_or_404(Inscripcion.objects.select_related("plan", "cliente"), pk=pk)
    try:
        desde = date.fromisoformat(request.POST.get("desde", ""))
    except ValueError:
        desde = None
    try:
        c = congelar(insc, desde, request.POST.get("dias"), request.POST.get("motivo"), request.user)
        messages.success(request, f"{insc.quien}: congelado del {c.desde:%d/%m} al {c.hasta:%d/%m}. Su vencimiento se corrió {c.dias} día{'s' if c.dias != 1 else ''}.")
    except CobranzaError as e:
        messages.error(request, str(e))
    return redirect("cobranzas:cuenta", pk=insc.cliente_id)


@permiso_requerido("cobranzas.inscribir")
@require_POST
def descongelar_vista(request, pk):
    c = get_object_or_404(Congelamiento.objects.select_related("inscripcion__plan", "inscripcion__cliente"), pk=pk)
    cliente = c.inscripcion.cliente_id
    try:
        n = descongelar(c, request.user)
        messages.success(request, f"Volvió antes: se devolvieron {n} día{'s' if n != 1 else ''} a su vencimiento.")
    except CobranzaError as e:
        messages.error(request, str(e))
    return redirect("cobranzas:cuenta", pk=cliente)
