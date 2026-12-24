from decimal import Decimal, InvalidOperation
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Count
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from core.permisos import acceso_total_requerido, permiso_requerido, puede
from core.utils import dias, entero, url_segura

from .forms import AbrirForm, CerrarForm, GastoForm, MovimientoForm, PuntoCajaForm
from .models import DENOMINACIONES, MovimientoCaja, PuntoCaja, SesionCaja
from .servicios import (CajaError, abrir, anular_gasto, calcular, cerrar, corregir_conteo, no_cuadra, por_que_no_reabrir, reabrir, salida_olvidada, gasto_fuera_de_caja, gastos, movimiento, resumen_guardado, sencillo_anterior,
                        total_conteo)

User = get_user_model()


def _puede_ver(user, sesion):
    return sesion.usuario_id == user.pk or puede(user, "caja.ver")


def _ciego(user, sesion):
    """Cierre ciego: mientras la caja está abierta, el cajero no ve cuánto efectivo debería haber (ni lo que suma lo vendido
    en efectivo); cuenta sin saberlo y la diferencia la calcula el sistema al cerrar. Quien supervisa (caja.ver) sí lo ve.
    Se apaga en Datos del negocio («cierre ciego para cajeros»): entonces el cajero ve la diferencia mientras cuenta."""
    if not sesion.abierta or puede(user, "caja.ver"):
        return False
    from core.models import Ajustes

    return Ajustes.cargar().cierre_ciego


@permiso_requerido("caja.usar", "caja.ver")
def mi_caja(request):
    sesion = SesionCaja.abierta_de(request.user)
    if sesion is None:
        if not puede(request.user, "caja.usar"):
            return redirect("caja:historial")
        ultima, dejado = sencillo_anterior(request.user)
        form = AbrirForm(request.POST or None, initial={"monto_inicial": dejado})
        if request.method == "POST" and form.is_valid():
            monto, nota = form.cleaned_data["monto_inicial"], form.cleaned_data["nota"]
            if dejado is not None and monto != dejado:  # no está lo que se dejó: queda anotado en la apertura
                nota = f"Se dejaron S/ {dejado:.2f} y se encontraron S/ {monto:.2f}. {nota}".strip()
            try:
                nueva = abrir(request.user, monto, nota, form.cleaned_data.get("punto"))
                if dejado is not None and monto != dejado:
                    from core.bitacora import anotar

                    anotar("caja.apertura", f"Caja {nueva.numero} abierta con S/ {monto:.2f}; en el último cierre se dejaron S/ {dejado:.2f}",
                           objeto=nueva, despues={"dejado": dejado, "encontrado": monto})
                messages.success(request, "Caja abierta. ¡Buenas ventas!")
            except CajaError as e:
                messages.error(request, str(e))
            return redirect(url_segura(request, request.GET.get("next"), reverse("caja:mi_caja")))
        return render(request, "caja/abrir.html", {"form": form, "ultima": ultima, "dejado": dejado})
    return redirect("caja:sesion", pk=sesion.pk)


@permiso_requerido("caja.usar", "caja.ver")
def sesion(request, pk):
    s = get_object_or_404(SesionCaja.objects.select_related("usuario", "cerrada_por"), pk=pk)
    if not _puede_ver(request.user, s):
        raise PermissionDenied
    r = calcular(s) if s.abierta else resumen_guardado(s)
    from ventas.conciliacion import de_donde

    return render(request, "caja/sesion.html", {
        "s": s, "r": r, "dd": de_donde(sesion=s), "url_ventas": reverse("ventas:lista") + f"?caja={s.pk}", "movimientos": s.movimientos.select_related("usuario", "persona"),
        "es_mia": s.usuario_id == request.user.pk,
        "puede_operar": s.abierta and (s.usuario_id == request.user.pk or puede(request.user, "caja.ver")),
        "conteo": [(d, s.conteo.get(d)) for d in DENOMINACIONES if s.conteo.get(d)], "ciego": _ciego(request.user, s),
        "no_reabrir": por_que_no_reabrir(s) if not s.abierta else "",
    })


@permiso_requerido("caja.usar", "caja.ver")
def imprimir(request, pk):
    s = get_object_or_404(SesionCaja.objects.select_related("usuario"), pk=pk)
    if not _puede_ver(request.user, s):
        raise PermissionDenied
    r = calcular(s) if s.abierta else resumen_guardado(s)
    ctx = {"s": s, "r": r, "movimientos": s.movimientos.select_related("usuario").order_by("fecha"), "ciego": _ciego(request.user, s),
           "conteo": [(d, s.conteo.get(d)) for d in DENOMINACIONES if s.conteo.get(d)]}
    if request.GET.get("formato") == "a4":  # hoja A4 con firmas (y PDF si el servidor puede)
        from decimal import Decimal

        from core.documentos import documento
        from ventas.conciliacion import de_donde

        ctx["conteo"] = [(d, n, Decimal(d) * int(n)) for d, n in ctx["conteo"]]
        ctx["dd"] = de_donde(sesion=s)
        return documento(request, "caja/cierre_a4.html", ctx, f"Caja {s.numero}")
    return render(request, "impresion/cierre_caja.html", ctx)


@permiso_requerido("caja.usar", "caja.ver")
def nuevo_movimiento(request, pk, tipo):
    s = get_object_or_404(SesionCaja, pk=pk, estado=SesionCaja.Estado.ABIERTA)
    if not (s.usuario_id == request.user.pk or puede(request.user, "caja.ver")):
        raise PermissionDenied
    tipo = MovimientoCaja.Tipo.INGRESO if tipo == "ingreso" else MovimientoCaja.Tipo.EGRESO
    form = MovimientoForm(request.POST or None, tipo=tipo, initial=_inicial(request))
    url = reverse("caja:sesion", args=[s.pk])
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        try:
            movimiento(s, tipo, d["monto"], d["concepto"], request.user, d["categoria"], persona=d.get("persona"),
                       tipo_gasto=d.get("tipo_gasto"), bien=d.get("bien"))
            messages.success(request, f"{MovimientoCaja.Tipo(tipo).label} de S/ {d['monto']:.2f} registrado.")
        except CajaError as e:
            messages.error(request, str(e))
        return redirect(url_segura(request, request.GET.get("next"), url))
    titulo = "Ingreso de dinero" if tipo == MovimientoCaja.Tipo.INGRESO else "Salida de dinero (egreso)"
    return render(request, "core/form.html", {"form": form, "titulo": titulo, "cancelar": url_segura(request, request.GET.get("next"), url),
                                              "breadcrumb": [("Caja", url)], "subtitulo": f"Caja {s.numero}"})


@permiso_requerido("caja.usar", "caja.ver")
def cerrar_caja(request, pk):
    s = get_object_or_404(SesionCaja.objects.select_related("usuario"), pk=pk)
    if not (s.usuario_id == request.user.pk or puede(request.user, "caja.ver")):
        raise PermissionDenied
    if not s.abierta:
        return redirect("caja:sesion", pk=pk)
    ciego = _ciego(request.user, s)
    r = calcular(s)
    form = CerrarForm(request.POST or None, initial={"queda": s.monto_inicial or None})
    if request.method == "POST" and form.is_valid():
        total, conteo = total_conteo({d: request.POST.get(f"d_{d}") for d in DENOMINACIONES})
        contado = form.cleaned_data["contado"]
        if conteo and total != contado:
            contado = total  # manda el conteo por billetes
        clave = f"reconteo_{s.pk}"
        if ciego and clave not in request.session and no_cuadra(s, contado):
            # cierre ciego: se pide volver a contar una vez, sin decir cuánto falta o sobra
            request.session[clave] = str(contado)
            return render(request, "caja/cerrar.html", {"s": s, "r": r, "form": CerrarForm(initial={"queda": form.cleaned_data["queda"],
                          "nota": form.cleaned_data["nota"]}), "denominaciones": DENOMINACIONES, "ciego": ciego, "reconteo": True})
        primer = request.session.get(clave)
        try:
            s = cerrar(s, contado, request.user, conteo, form.cleaned_data["nota"], form.cleaned_data["queda"],
                       primer_conteo=Decimal(primer) if primer else None)
            request.session.pop(clave, None)
        except CajaError as e:
            messages.error(request, str(e))
            return redirect("caja:cerrar", pk=pk)
        retiro = f" Retiras S/ {s.retirado:.2f} y dejas S/ {s.queda:.2f} en el cajón." if s.retirado else ""
        if ciego:
            messages.success(request, f"Caja cerrada. Contaste S/ {s.contado:.2f}.{retiro}")
        elif s.diferencia == 0:
            messages.success(request, f"Caja cerrada. ¡Cuadró exacto!{retiro}")
        else:
            messages.warning(request, f"Caja cerrada con {'sobrante' if s.diferencia > 0 else 'faltante'} de S/ {abs(s.diferencia):.2f}.{retiro}")
        from impresion.servicios import encolar

        encolar("CIE", reverse("caja:imprimir", args=[pk]), f"Cierre de caja · {s.usuario.get_full_name() or s.usuario.username}", request.user)
        return redirect("caja:sesion", pk=pk)
    return render(request, "caja/cerrar.html", {"s": s, "r": r, "form": form, "denominaciones": DENOMINACIONES, "ciego": ciego})


@permiso_requerido("caja.ver")
def historial(request):
    cajas = SesionCaja.objects.select_related("usuario", "punto")
    usuario = entero(request.GET.get("usuario"))
    if usuario:
        cajas = cajas.filter(usuario_id=usuario)
    if request.GET.get("estado") in SesionCaja.Estado.values:
        cajas = cajas.filter(estado=request.GET["estado"])
    if request.GET.get("excel"):
        from core.excel import descargar
        from core.templatetags.sis import nombre

        filas = []
        for s in cajas.order_by("-abierta_en")[:5000]:
            r = calcular(s) if s.abierta else resumen_guardado(s)
            filas.append([timezone.localtime(s.abierta_en).strftime("%d/%m/%Y %H:%M"),
                          timezone.localtime(s.cerrada_en).strftime("%d/%m/%Y %H:%M") if s.cerrada_en else "",
                          nombre(s.usuario), str(s.punto or ""), s.get_estado_display(), s.monto_inicial,
                          r.get("total_ventas"), r.get("n_ventas"), r.get("esperado"), s.contado, s.diferencia, s.queda])
        return descargar("cajas", [("Cajas", ["Apertura", "Cierre", "Cajero", "Caja", "Estado", "Sencillo inicial", "Ventas",
                                              "N° ventas", "Esperado", "Contado", "Diferencia", "Dejado en el cajón"], filas)])
    pagina = Paginator(cajas, 30).get_page(request.GET.get("page"))
    for s in pagina.object_list:
        s.r = calcular(s) if s.abierta else resumen_guardado(s)
    query = request.GET.copy()
    query.pop("page", None)
    return render(request, "caja/historial.html", {
        "pagina": pagina, "query": query, "usuario": usuario, "estado": request.GET.get("estado", ""),
        "usuarios": User.objects.filter(cajas__isnull=False).distinct().order_by("first_name"),
        "abiertas": SesionCaja.objects.filter(estado=SesionCaja.Estado.ABIERTA).select_related("usuario", "punto"),
        "hoy": timezone.localdate(),
    })


def _inicial(request):
    """Datos que llegan por la URL (desde «Pagos al personal»: a quién, cuánto y por qué)."""
    g = request.GET
    return {k: g[k] for k in ("categoria", "persona", "monto", "concepto") if g.get(k)}


# --- Gastos: todo lo que salió (de las cajas y fuera de caja) -------------------------------

@permiso_requerido("caja.ver")
def lista_gastos(request):
    from reportes.servicios import ATAJOS, periodo

    desde, hasta, atajo = periodo(request, defecto="mes")
    C = MovimientoCaja.Categoria
    qs = (MovimientoCaja.objects.filter(tipo=MovimientoCaja.Tipo.EGRESO, **dias("fecha", desde, hasta))
          .select_related("sesion", "usuario", "persona", "anulado_por", "tipo_gasto", "bien"))
    motivo = request.GET.get("motivo", "")
    if motivo in C.values:
        qs = qs.filter(categoria=motivo)
    tipo = request.GET.get("tipo", "")
    if tipo == "0":
        qs = qs.filter(tipo_gasto__isnull=True)
    elif entero(tipo):
        qs = qs.filter(tipo_gasto_id=entero(tipo))
    persona = entero(request.GET.get("persona"))
    if persona:
        qs = qs.filter(persona_id=persona)
    if request.GET.get("excel"):
        from core.excel import descargar
        from core.templatetags.sis import nombre

        filas = [[timezone.localtime(m.fecha).strftime("%d/%m/%Y %H:%M"), m.concepto, m.get_categoria_display(),
                  m.tipo_gasto.nombre if m.tipo_gasto_id else "", m.clase_texto,
                  m.persona.nombre if m.persona_id else "", m.bien.nombre if m.bien_id else "",
                  "De una caja" if m.sesion_id else "Fuera de caja", nombre(m.usuario),
                  m.monto, "Anulado: " + m.motivo_anulacion if m.anulado else ""] for m in qs.order_by("fecha")[:20000]]
        return descargar("gastos", [("Gastos", ["Fecha", "Detalle", "Motivo", "Tipo de gasto", "Fijo o variable", "Persona", "Equipo",
                                                "De dónde salió", "Registró", "Monto", "Anulado"], filas)])
    query = request.GET.copy()
    query.pop("page", None)
    filtro = {k: v for k, v in query.items() if k in ("p", "desde", "hasta")}
    from .models import TipoGasto
    from .servicios import CON_TIPO

    comisiones = None
    if motivo == "comisiones":  # no son salidas registradas: se calculan con el % de cada método sobre lo cobrado
        from ventas.conciliacion import comisiones as calcular_comisiones
        from ventas.models import MetodoPago

        c = calcular_comisiones(desde, hasta)
        comisiones = {"total": c["total"], "metodos": [{"nombre": MetodoPago(m).label, **d} for m, d in c["por_metodo"].items()]}
    return render(request, "caja/gastos.html", {
        "comisiones": comisiones, "filtro_qs": urlencode(filtro),
        "desde": desde, "hasta": hasta, "atajo": atajo, "atajos": ATAJOS, "g": gastos(desde, hasta),
        "pagina": Paginator(qs, 50).get_page(request.GET.get("page")), "query": query, "motivo": motivo, "tipo": tipo,
        "motivos": [(c.value, c.label.split(" (")[0]) for c in C], "persona": persona, "filtro": filtro,
        "tipos": TipoGasto.objects.filter(activo=True), "con_tipo": [c.value for c in CON_TIPO],
        "mi_caja": SesionCaja.abierta_de(request.user),  # para «Gasto de mi caja»: sale del cajón y cuenta en su cuadre
    })


@permiso_requerido("caja.ver")
@require_POST
def gasto_tipo(request, pk):
    """Ponerle (o cambiarle) el tipo a un gasto ya registrado: solo clasifica, no toca el dinero."""
    from .models import TipoGasto
    from .servicios import cambiar_tipo_gasto

    m = get_object_or_404(MovimientoCaja, pk=pk)
    t = entero(request.POST.get("tipo_gasto"))
    try:
        cambiar_tipo_gasto(m, get_object_or_404(TipoGasto, pk=t) if t else None, request.user)
    except CajaError as e:
        messages.error(request, str(e))
    return redirect(url_segura(request, request.POST.get("next"), reverse("caja:gastos")))


@permiso_requerido("caja.ver")
def tipos_gasto(request):
    """La lista de tipos de gasto del negocio: agregar, renombrar, cambiar fijo/variable o dejar de usar (no se borran)."""
    from .forms import TipoGastoForm
    from .models import TipoGasto

    editar = get_object_or_404(TipoGasto, pk=entero(request.GET.get("editar"))) if entero(request.GET.get("editar")) else None
    form = TipoGastoForm(request.POST or None, instance=editar)
    if request.method == "POST" and form.is_valid():
        t = form.save()
        messages.success(request, f"Tipo de gasto «{t.nombre}» guardado.")
        return redirect("caja:tipos_gasto")
    tipos = TipoGasto.objects.annotate(veces=Count("gastos")).order_by("-activo", "clase", "orden", "nombre")
    return render(request, "caja/tipos_gasto.html", {"form": form, "editar": editar, "tipos": tipos})


@permiso_requerido("caja.ver")
def gasto_nuevo(request):
    form = GastoForm(request.POST or None, initial={"dia": timezone.localdate(), **_inicial(request)})
    volver = url_segura(request, request.GET.get("next"), reverse("caja:gastos"))
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        try:
            gasto_fuera_de_caja(d["monto"], d["concepto"], request.user, d["categoria"], d["dia"], d.get("persona"),
                                tipo_gasto=d.get("tipo_gasto"), bien=d.get("bien"))
            messages.success(request, f"Gasto de S/ {d['monto']:.2f} registrado (fuera de caja).")
            return redirect(volver)
        except CajaError as e:
            form.add_error(None, str(e))
    return render(request, "core/form.html", {"form": form, "titulo": "Gasto fuera de caja", "cancelar": volver,
                                              "breadcrumb": [("Gastos", reverse("caja:gastos"))],
                                              "ayuda": "Lo que no salió del cajón: pagado por transferencia, Yape o con dinero de la casa (alquiler, sueldos, compras de la semana). Cuenta en la ganancia, pero no cambia el cuadre de ninguna caja."})


@permiso_requerido("caja.ver")
def gasto_anular(request, pk):
    """Solo los de fuera de caja: los de una caja quedan en su cierre."""
    m = get_object_or_404(MovimientoCaja, pk=pk, sesion__isnull=True)
    if request.method == "POST":
        try:
            anular_gasto(m, request.user, request.POST.get("motivo"))
            messages.success(request, f"Se anuló el gasto «{m.concepto}».")
        except CajaError as e:
            messages.error(request, str(e))
    return redirect(url_segura(request, request.POST.get("next"), reverse("caja:gastos")))


# --- Cajas (puntos de cobro) y sus series -------------------------------------------------

@permiso_requerido("config.negocio")
def puntos(request):
    from facturacion.models import Config

    form = PuntoCajaForm(request.POST or None, initial={"activo": True})
    if request.method == "POST" and form.is_valid():
        p = form.save(commit=False)
        p.orden = (PuntoCaja.objects.count() + 1) * 10
        p.save()
        messages.success(request, f"Caja «{p.nombre}» creada.")
        return redirect("caja:puntos")
    config = Config.cargar()
    lista = list(PuntoCaja.objects.all())
    for p in lista:
        p.series = [(nombre, p.serie(campo, config), bool(getattr(p, campo))) for nombre, campo in
                    [("Boletas", "serie_boleta"), ("Facturas", "serie_factura"), ("NC boletas", "serie_nc_boleta"), ("NC facturas", "serie_nc_factura")]]
        p.abierta_por = [s.usuario.first_name or s.usuario.username for s in p.sesiones.filter(estado=SesionCaja.Estado.ABIERTA).select_related("usuario")]
    return render(request, "caja/puntos.html", {"form": form, "puntos": lista, "config": config})


@permiso_requerido("config.negocio")
def punto_editar(request, pk):
    p = get_object_or_404(PuntoCaja, pk=pk)
    form = PuntoCajaForm(request.POST or None, instance=p)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Caja guardada.")
        return redirect("caja:puntos")
    return render(request, "core/form.html", {
        "form": form, "titulo": f"Caja {p.nombre}", "cancelar": reverse("caja:puntos"),
        "breadcrumb": [("Caja", reverse("caja:historial")), ("Cajas y series", reverse("caja:puntos"))],
        "ayuda": "Las series vacías usan las generales de Facturación. Las series nuevas también hay que registrarlas en tu proveedor (Nubefact).",
    })


@acceso_total_requerido
def corregir(request, pk):
    s = get_object_or_404(SesionCaja, pk=pk)
    if request.method == "POST":
        try:
            contado = Decimal(request.POST.get("contado", "").replace(",", ".")).quantize(Decimal("0.01"))
        except (InvalidOperation, ValueError):
            contado = None
        try:
            s = corregir_conteo(s, contado, request.user, request.POST.get("motivo"))
            messages.success(request, f"Conteo corregido. {'Cuadra exacto.' if s.diferencia == 0 else ('Sobrante' if s.diferencia > 0 else 'Faltante') + f' de S/ {abs(s.diferencia):.2f}.'}")
        except CajaError as e:
            messages.error(request, str(e))
    return redirect("caja:sesion", pk=pk)


@acceso_total_requerido
def reabrir_caja(request, pk):
    s = get_object_or_404(SesionCaja, pk=pk)
    if request.method == "POST":
        try:
            reabrir(s, request.user, request.POST.get("motivo"))
            messages.success(request, f"Caja {s.numero} reabierta. Cuando esté lista, ciérrala de nuevo.")
        except CajaError as e:
            messages.error(request, str(e))
    return redirect("caja:sesion", pk=pk)


@acceso_total_requerido
def agregar_salida(request, pk):
    s = get_object_or_404(SesionCaja, pk=pk, estado=SesionCaja.Estado.CERRADA)
    url = reverse("caja:sesion", args=[s.pk])
    form = MovimientoForm(request.POST or None, tipo=MovimientoCaja.Tipo.EGRESO)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        try:
            s = salida_olvidada(s, d["monto"], d["concepto"], request.user, d["categoria"], d.get("persona"), d.get("tipo_gasto"))
            messages.success(request, f"Salida agregada a la caja {s.numero}. " + ("Ahora cuadra exacto." if s.diferencia == 0 else
                             f"{'Sobrante' if s.diferencia > 0 else 'Faltante'} de S/ {abs(s.diferencia):.2f}."))
            return redirect(url)
        except CajaError as e:
            messages.error(request, str(e))
    return render(request, "core/form.html", {
        "form": form, "titulo": "Salida olvidada", "cancelar": url, "breadcrumb": [("Caja", url)],
        "subtitulo": f"Caja {s.numero}",
        "ayuda": f"Turno de {s.usuario.get_full_name() or s.usuario.username}, cerrado el {timezone.localtime(s.cerrada_en):%d/%m/%Y %H:%M}. "
                 "La salida queda en ese turno: lo que debía haber y la diferencia se recalculan. Lo contado no cambia y queda en la bitácora.",
    })
