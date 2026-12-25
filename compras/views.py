import json
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import F, Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from core.permisos import modulo_activo, permiso_requerido, puede
from core.utils import entero, url_segura

from . import servicios as s
from .forms import CompraForm, PagoForm, ProveedorForm
from .models import CERO, Compra, Proveedor

BC = ("Compras", "compras:lista")


def _caja_abierta(user):
    """La caja abierta de quien paga, si puede pagar de su caja (módulo Caja activo y permiso caja.usar)."""
    from caja.models import SesionCaja

    if not (modulo_activo(user, "caja") and puede(user, "caja.usar")):
        return None
    return SesionCaja.abierta_de(user)


@permiso_requerido("compras.ver")
def lista(request):
    from reportes.servicios import ATAJOS, periodo

    desde, hasta, atajo = periodo(request, defecto="mes")
    qs = s.con_pagado(Compra.objects.filter(fecha__gte=desde, fecha__lte=hasta)).select_related("proveedor")
    proveedor = entero(request.GET.get("proveedor"))
    if proveedor:
        qs = qs.filter(proveedor_id=proveedor)
    estado = request.GET.get("estado", "")
    hoy = timezone.localdate()
    if estado == "anuladas":
        qs = qs.filter(anulada=True)
    else:
        qs = qs.filter(anulada=False)
        if estado == "pagadas":
            qs = qs.filter(total__lte=F("_cubierto"))
        elif estado == "por_pagar":
            qs = qs.filter(total__gt=F("_cubierto"))
        elif estado == "vencidas":
            qs = qs.filter(total__gt=F("_cubierto"), vence__lt=hoy)
    if request.GET.get("excel"):
        from core.excel import descargar

        filas = [[c.fecha, str(c.proveedor), c.proveedor.ruc, c.documento_str, c.base, c.igv, c.total, c.pagado, c.saldo,
                  c.vence or "", "Anulada: " + c.motivo_anulacion if c.anulada else ""] for c in qs.order_by("fecha", "id")[:20000]]
        return descargar("compras", [("Compras", ["Fecha", "Proveedor", "RUC", "Documento", "Valor sin IGV", "IGV", "Total", "Pagado",
                                                  "Falta pagar", "Vence", "Anulada"], filas)])
    if request.GET.get("formato") == "a4":  # registro de compras en hoja A4 (y PDF si el servidor puede)
        from core.documentos import documento

        compras = list(qs.order_by("fecha", "id")[:2000])
        vig = [c for c in compras if not c.anulada]
        return documento(request, "compras/registro_a4.html", {
            "compras": compras, "desde": desde, "hasta": hasta, "estado": estado,
            "proveedor": Proveedor.objects.filter(pk=proveedor).first() if proveedor else None,
            "tot": {k: sum((getattr(c, k) for c in vig), CERO) for k in ("base", "igv", "total", "pagado", "saldo")}},
            f"Compras {desde:%d-%m-%Y} al {hasta:%d-%m-%Y}")
    vigentes = Compra.objects.filter(fecha__gte=desde, fecha__lte=hasta, anulada=False)
    query = request.GET.copy()
    query.pop("page", None)
    return render(request, "compras/lista.html", {
        "pagina": Paginator(qs.order_by("-fecha", "-id"), 50).get_page(request.GET.get("page")), "query": query, "desde": desde, "hasta": hasta,
        "atajo": atajo, "atajos": ATAJOS, "estado": estado, "proveedor": proveedor,
        "proveedores": Proveedor.objects.filter(compras__isnull=False).distinct(),
        "comprado": vigentes.aggregate(t=Sum("total"))["t"] or CERO, "n": vigentes.count(),
        "deuda": sum((c.saldo for c in s.con_saldo()), CERO), "vencen": len(s.vencen_pronto()), "a4": True,
    })


def _catalogo():
    """Productos que se pueden comprar (controlan stock), para buscarlos en la pantalla. «v»: se vence (pide lote y fecha)."""
    from core.models import Ajustes
    from productos.models import Variante

    usa_lotes = Ajustes.cargar().usa_lotes
    vs = (Variante.objects.filter(activa=True, producto__activo=True, producto__maneja_stock=True)
          .exclude(producto__tipo="C").select_related("producto").order_by("producto__nombre", "orden"))
    return [{"id": v.pk, "n": v.nombre_completo, "c": v.codigo or "", "k": str(v.costo_efectivo) if v.costo_efectivo is not None else "",
             "f": v.producto.fraccionable, "v": usa_lotes and v.producto.vence} for v in vs]


@permiso_requerido("compras.registrar")
def nueva(request):
    caja = _caja_abierta(request.user)
    hoy = timezone.localdate()
    inicial = {"fecha": hoy, "pago": "caja" if caja else "fuera", "proveedor": entero(request.GET.get("proveedor"))}
    form = CompraForm(request.POST or None, puede_caja=caja is not None, initial=inicial)
    error = ""
    previos = request.POST.get("items") or _reponer(request.GET.get("reponer"))
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        try:
            items = json.loads(d["items"] or "[]")
            if not isinstance(items, list):
                raise ValueError
        except ValueError:
            items = None
        if items is None:
            error = "Las líneas no llegaron bien. Recarga la página."
        else:
            try:
                c = s.registrar_compra(request.user, d["proveedor"], items, d["documento"], d["serie"], d["numero"], d["fecha"],
                                       credito=d["pago"] == "credito", vence=d["vence"],
                                       pago=None if d["pago"] == "credito" else d["pago"], nota=d["nota"], token=d["token"] or None)
                messages.success(request, f"Compra registrada: {c.documento_str} por S/ {c.total:.2f}.")
                return redirect("compras:detalle", pk=c.pk)
            except s.CompraError as e:
                error = str(e)
    return render(request, "compras/nueva.html", {
        "form": form, "error": error, "catalogo": _catalogo(), "caja": caja, "items_previos": previos,
        "bc": BC,
    })


def _reponer(clave):
    """Líneas iniciales para «Armar compra» desde Reponer: lo que está en su mínimo de ese proveedor ("sin" = sin compras
    anteriores), con la cantidad y el costo de la última compra."""
    if not clave:
        return "[]"
    for g in s.reposicion():
        if (g["proveedor"].pk if g["proveedor"] else "sin") == (entero(clave) if clave != "sin" else "sin"):
            return json.dumps([{"variante": x["variante"].pk,
                                "cantidad": f"{x['ultima'].cantidad.normalize():f}" if x["ultima"] else "1",
                                "costo": f"{x['ultima'].costo_unitario.normalize():f}" if x["ultima"]
                                else (str(x["variante"].costo_efectivo) if x["variante"].costo_efectivo is not None else "")}
                               for x in g["items"]])
    return "[]"


@permiso_requerido("compras.ver")
def reponer(request):
    grupos = s.reposicion()
    if request.GET.get("excel"):
        from core.excel import descargar

        filas = [[str(g["proveedor"] or "Sin proveedor"), x["variante"].nombre_completo, x["variante"].codigo, x["stock"], x["minimo"],
                  x["ultima"].cantidad if x["ultima"] else "", x["ultima"].costo_unitario if x["ultima"] else "",
                  x["ultima"].compra.fecha if x["ultima"] else ""] for g in grupos for x in g["items"]]
        return descargar("por_reponer", [("Por reponer", ["Proveedor", "Producto", "Código", "Stock", "Mínimo", "Última cantidad comprada",
                                                          "Último costo", "Última compra"], filas)])
    return render(request, "compras/reponer.html", {"grupos": grupos})


@permiso_requerido("compras.ver")
def detalle(request, pk):
    c = get_object_or_404(Compra.objects.select_related("proveedor", "usuario", "anulada_por"), pk=pk)
    caja = _caja_abierta(request.user)
    form = None
    if puede(request.user, "compras.pagar") and c.saldo:
        form = PagoForm(puede_caja=caja is not None, initial={"monto": c.saldo, "origen": "caja" if caja else "fuera",
                                                              "dia": timezone.localdate()})
    revisar = s.precios_a_revisar(c) if puede(request.user, "productos.editar") and not c.anulada else []
    from .devoluciones import se_puede

    return render(request, "compras/detalle.html", {
        "c": c, "items": c.items.select_related("variante__producto"), "form": form, "caja": caja, "revisar": revisar,
        "pagos": c.pagos.filter(tipo="EGR").select_related("sesion", "usuario", "anulado_por").order_by("fecha"),
        "devoluciones": c.devoluciones.select_related("usuario", "anulada_por", "movimiento__sesion").prefetch_related("items__item"),
        "puede_devolver": puede(request.user, "compras.registrar") and bool(se_puede(c)),
    })


@permiso_requerido("compras.registrar")
def devolver(request, pk):
    """Devolver mercadería de esta compra al proveedor."""
    from .devoluciones import devolver as registrar, se_puede
    from .models import DevolucionCompra

    c = get_object_or_404(Compra.objects.select_related("proveedor"), pk=pk)
    filas = se_puede(c)
    if not filas:
        messages.error(request, "De esta compra no queda nada que devolver.")
        return redirect("compras:detalle", pk=pk)
    caja = _caja_abierta(request.user)
    comos = [(k, v) for k, v in DevolucionCompra.Como.choices
             if (k != DevolucionCompra.Como.DESCONTAR or c.saldo) and (k != DevolucionCompra.Como.CAJA or caja)]
    datos = {"motivo": "", "como": comos[0][0], "detalle": ""}
    if request.method == "POST":
        datos = {k: request.POST.get(k, "") for k in datos}
        try:
            registrar(c, request.user, {i.pk: request.POST.get(f"cant_{i.pk}") for i, _ in filas}, datos["motivo"], datos["como"],
                      datos["detalle"])
            messages.success(request, "Devolución registrada: salió del stock.")
            return redirect("compras:detalle", pk=pk)
        except s.CompraError as e:
            messages.error(request, str(e))
    return render(request, "compras/devolver.html", {"c": c, "filas": filas, "motivos": DevolucionCompra.Motivo.choices,
                                                     "comos": comos, "datos": datos, "post": request.POST})


@permiso_requerido("compras.anular")
@require_POST
def devolucion_anular(request, pk):
    from .devoluciones import anular as anular_dev
    from .models import DevolucionCompra

    d = get_object_or_404(DevolucionCompra, pk=pk)
    try:
        anular_dev(d, request.user, request.POST.get("motivo"))
        messages.success(request, "Devolución anulada: el stock volvió." + (
            " El dinero que entró a la caja queda en su cierre: si hay que devolverlo, usa «Sacar dinero»." if d.movimiento_id else ""))
    except s.CompraError as e:
        messages.error(request, str(e))
    return redirect("compras:detalle", pk=d.compra_id)


def _pagar(request, pagar_fn, volver):
    caja = _caja_abierta(request.user)
    form = PagoForm(request.POST, puede_caja=caja is not None)
    if form.is_valid():
        d = form.cleaned_data
        try:
            pagar_fn(d["monto"], d["origen"], d["dia"] if d["origen"] == "fuera" else None)
            messages.success(request, f"Pago de S/ {d['monto']:.2f} registrado.")
        except s.CompraError as e:
            messages.error(request, str(e))
    else:
        messages.error(request, "Revisa el monto y de dónde sale el pago.")
    return redirect(volver)


@permiso_requerido("compras.pagar")
@require_POST
def pagar(request, pk):
    c = get_object_or_404(Compra, pk=pk)
    return _pagar(request, lambda monto, origen, dia: s.pagar(c, monto, request.user, origen, dia), reverse("compras:detalle", args=[pk]))


@permiso_requerido("compras.pagar")
@require_POST
def pagar_proveedor(request, pk):
    p = get_object_or_404(Proveedor, pk=pk)
    volver = url_segura(request, request.POST.get("next"), reverse("compras:proveedor", args=[pk]))
    return _pagar(request, lambda monto, origen, dia: s.pagar_proveedor(p, monto, request.user, origen, dia), volver)


@permiso_requerido("compras.anular")
@require_POST
def anular(request, pk):
    c = get_object_or_404(Compra, pk=pk)
    try:
        anulada = s.anular_compra(c, request.user, request.POST.get("motivo"))
        if anulada.revisar_costo:
            messages.warning(request, f"Revisa el costo de {', '.join(anulada.revisar_costo)}: después entró otra compra y no se pudo "
                             "volver al costo de antes.")
        con_caja = c.pagos.filter(anulado=False, sesion__isnull=False).exists()
        messages.success(request, "Compra anulada: se sacó del stock lo que había sumado."
                         + (" Lo que se pagó desde la caja no vuelve solo: registra el reembolso del proveedor como ingreso en tu caja."
                            if con_caja else ""))
    except s.CompraError as e:
        messages.error(request, str(e))
    return redirect("compras:detalle", pk=pk)


@permiso_requerido("compras.ver")
def proveedores(request):
    q = " ".join(request.GET.get("q", "").split())
    qs = Proveedor.objects.all()
    if q:
        from django.db.models import Q

        qs = qs.filter(Q(nombre__icontains=q) | Q(comercial__icontains=q) | Q(ruc__startswith=q) | Q(contacto__icontains=q))
    if request.GET.get("ver") != "todos":
        qs = qs.filter(activo=True)
    deudas = {d["proveedor"].pk: d for d in s.deudas_por_proveedor()}
    lista = list(qs)
    for p in lista:
        p.d = deudas.get(p.pk)
    lista.sort(key=lambda p: (-(p.d["deuda"] if p.d else 0), p.nombre.lower()))
    if request.GET.get("excel"):
        from core.excel import descargar

        filas = [[p.nombre, p.comercial, p.ruc, p.contacto, p.telefono, p.email, p.direccion, p.plazo,
                  p.d["deuda"] if p.d else 0, p.d["vencido"] if p.d else 0, "Sí" if p.activo else "No"] for p in lista]
        return descargar("proveedores", [("Proveedores", ["Razón social", "Nombre comercial", "RUC o DNI", "Contacto", "Celular", "Correo",
                                                          "Dirección", "Plazo (días)", "Se le debe", "Vencido", "Activo"], filas)])
    return render(request, "compras/proveedores.html", {"lista": lista, "q": q, "ver": request.GET.get("ver", "")})


@permiso_requerido("compras.ver")
def proveedor(request, pk=None):
    p = get_object_or_404(Proveedor, pk=pk) if pk else None
    editar = puede(request.user, "compras.registrar")
    if p is None and not editar:
        from django.core.exceptions import PermissionDenied

        raise PermissionDenied
    form = ProveedorForm(request.POST or None, instance=p, initial={"activo": True}) if editar else None
    if request.method == "POST" and editar and form.is_valid():
        p = form.save()
        messages.success(request, f"Proveedor {p} guardado.")
        siguiente = request.GET.get("next")
        if siguiente:
            sep = "&" if "?" in siguiente else "?"
            return redirect(url_segura(request, f"{siguiente}{sep}proveedor={p.pk}", reverse("compras:proveedor", args=[p.pk])))
        return redirect("compras:proveedor", pk=p.pk)
    ctx = {"p": p, "form": form}
    if p:
        caja = _caja_abierta(request.user)
        compras = list(s.con_pagado(p.compras.all()).order_by("-fecha", "-id")[:30])
        deuda = sum((c.saldo for c in s.con_saldo().filter(proveedor=p)), CERO)
        ctx.update({"compras": compras, "deuda": deuda, "caja": caja,
                    "pago": PagoForm(puede_caja=caja is not None, initial={"monto": deuda, "origen": "caja" if caja else "fuera",
                                                                          "dia": timezone.localdate()})
                    if deuda and puede(request.user, "compras.pagar") else None})
    return render(request, "compras/proveedor.html", ctx)


@permiso_requerido("compras.ver")
def por_pagar(request):
    deudas, compras = s.deudas_por_proveedor(), list(s.con_saldo()[:2000])
    if request.GET.get("excel"):
        from core.excel import descargar

        hoy = timezone.localdate()
        return descargar("por_pagar", [
            ("Por proveedor", ["Proveedor", "Se le debe", "Vencido", "Compras", "Próximo vencimiento"],
             [[str(d["proveedor"]), d["deuda"], d["vencido"], d["compras"], d["proxima"] or ""] for d in deudas]),
            ("Compras por pagar", ["Vence", "Proveedor", "Documento", "Fecha", "Total", "Pagado", "Falta", "Estado"],
             [[c.vence or "", str(c.proveedor), c.documento_str, c.fecha, c.total, c.pagado, c.saldo,
               "Vencida" if c.vence and c.vence < hoy else "Por pagar"] for c in compras])])
    if request.GET.get("formato") == "a4":
        from core.documentos import documento

        return documento(request, "compras/por_pagar_a4.html", {
            "deudas": deudas, "compras": compras, "hoy": timezone.localdate(),
            "total": sum((d["deuda"] for d in deudas), CERO), "vencido": sum((d["vencido"] for d in deudas), CERO)}, "Por pagar")
    return render(request, "compras/por_pagar.html", {
        "deudas": deudas, "compras": compras[:200], "hoy": timezone.localdate(), "a4": True,
    })


@permiso_requerido("productos.editar")
@require_POST
def actualizar_precios(request, pk):
    """Sube los precios de lo que subió de costo en esta compra (los que se marcaron, con el precio que se escribió)."""
    from productos import precios_bloque as pb

    c = get_object_or_404(Compra, pk=pk)
    filas = {str(f["item"].pk): f for f in s.precios_a_revisar(c)}
    nuevos = []
    for k in request.POST.getlist("sel"):
        f = filas.get(k)
        if not f:
            continue
        try:
            nuevos.append((f["variante"], Decimal(request.POST.get(f"precio_{k}", "").replace(",", "."))))
        except (InvalidOperation, ValueError):
            messages.error(request, f"Revisa el precio de {f['nombre']}.")
            return redirect("compras:detalle", pk=pk)
    try:
        cambio = pb.aplicar_precios(nuevos, request.user, f"Subió el costo en {c.documento_str} de {c.proveedor}")
        messages.success(request, f"Precios actualizados: {cambio.descripcion}. Se puede deshacer en Productos → Cambiar precios.")
    except pb.PreciosError as e:
        messages.error(request, str(e))
    return redirect("compras:detalle", pk=pk)
