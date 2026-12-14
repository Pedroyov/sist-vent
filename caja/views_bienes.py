"""Bienes del negocio (función «bienes»): lista, ficha, mantenimiento y baja. La lógica está en caja/bienes.py."""
from django.contrib import messages
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from core.permisos import permiso_requerido
from core.utils import url_segura

from . import bienes as bs
from .forms import BajaForm, BienForm, MantenimientoForm
from .models import Bien, MovimientoCaja
from .servicios import CajaError


def _exigir():
    from core.models import Ajustes

    if not Ajustes.cargar().usa_bienes:
        raise Http404


def _datos(b, hoy):
    b.valor_hoy = bs.valor(b, hoy)
    b.proxima = bs.proxima_revision(b)
    b.toca = b.proxima is not None and b.proxima <= hoy
    return b


@permiso_requerido("caja.ver")
def lista(request):
    _exigir()
    hoy = timezone.localdate()
    ver_bajas = request.GET.get("ver") == "bajas"
    qs = Bien.objects.filter(anulado=False)
    qs = qs.exclude(baja_en__isnull=True) if ver_bajas else qs.filter(baja_en__isnull=True)
    filas = [_datos(b, hoy) for b in qs]
    if request.GET.get("excel"):
        from core.excel import descargar

        return descargar("bienes", [("Bienes", ["Bien", "Marca, modelo o serie", "Comprado", "Costó", "Años que dura", "Vale hoy",
                                                "Revisar cada (meses)", "Última revisión", "Próxima revisión", "Dado de baja"],
                                     [[b.nombre, b.detalle, b.fecha_compra.strftime("%d/%m/%Y"), b.costo, b.vida_anios, b.valor_hoy,
                                       b.mantener_cada or "", b.revisado_en.strftime("%d/%m/%Y") if b.revisado_en else "",
                                       b.proxima.strftime("%d/%m/%Y") if b.proxima else "",
                                       f"{b.baja_en:%d/%m/%Y} · {b.get_baja_motivo_display()}" if b.baja_en else ""] for b in filas])])
    filas.sort(key=lambda b: (not b.toca, b.nombre.lower()))
    return render(request, "caja/bienes.html", {
        "filas": filas, "ver_bajas": ver_bajas, "costo": sum((b.costo for b in filas), bs.CERO),
        "valor": sum((b.valor_hoy for b in filas), bs.CERO), "tocan": sum(1 for b in filas if b.toca),
        "hay_bajas": not ver_bajas and Bien.objects.filter(anulado=False, baja_en__isnull=False).exists(),
    })


@permiso_requerido("caja.ver")
def nuevo(request):
    _exigir()
    form = BienForm(request.POST or None, usuario=request.user, initial={"fecha_compra": timezone.localdate(), "vida_anios": 5})
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        try:
            b = bs.registrar(request.user, d["pago"], d["nombre"], d["fecha_compra"], d["costo"], d["vida_anios"], d["detalle"],
                             d["mantener_cada"], d["revisado_en"])
            messages.success(request, f"«{b.nombre}» registrado.")
            return redirect("caja:bien", pk=b.pk)
        except CajaError as e:
            form.add_error(None, str(e))
    return render(request, "core/form.html", {"form": form, "titulo": "Nuevo bien", "cancelar": reverse("caja:bienes"),
                                              "breadcrumb": [("Bienes del negocio", reverse("caja:bienes"))]})


@permiso_requerido("caja.ver")
def editar(request, pk):
    _exigir()
    b = get_object_or_404(Bien, pk=pk, anulado=False)
    form = BienForm(request.POST or None, instance=b, con_pago=bs.compra(b) is not None)
    volver = reverse("caja:bien", args=[b.pk])
    if request.method == "POST" and form.is_valid():
        d, hoy = form.cleaned_data, timezone.localdate()
        if d.get("fecha_compra") and d["fecha_compra"] > hoy:
            form.add_error("fecha_compra", "No puede ser futura.")
        elif d.get("revisado_en") and d["revisado_en"] > hoy:
            form.add_error("revisado_en", "No puede ser futura.")
        else:
            form.save()
            from core.bitacora import anotar

            anotar("bien.editado", f"Bien «{b.nombre}» editado", objeto=b, usuario=request.user)
            messages.success(request, "Cambios guardados.")
            return redirect(volver)
    return render(request, "core/form.html", {"form": form, "titulo": "Editar bien", "subtitulo": b.nombre, "cancelar": volver,
                                              "breadcrumb": [("Bienes del negocio", reverse("caja:bienes")), (b.nombre, volver)]})


@permiso_requerido("caja.ver")
def detalle(request, pk):
    _exigir()
    hoy = timezone.localdate()
    b = _datos(get_object_or_404(Bien.objects.select_related("creado_por", "baja_por", "anulado_por"), pk=pk), hoy)
    movs = list(b.movimientos.select_related("sesion", "usuario", "tipo_gasto").order_by("-fecha"))
    mant = [m for m in movs if m.categoria != MovimientoCaja.Categoria.BIEN]
    return render(request, "caja/bien.html", {
        "b": b, "compra": next((m for m in movs if m.categoria == MovimientoCaja.Categoria.BIEN and m.tipo == MovimientoCaja.Tipo.EGRESO), None),
        "venta": next((m for m in movs if m.categoria == MovimientoCaja.Categoria.BIEN and m.tipo == MovimientoCaja.Tipo.INGRESO), None),
        "mantenimientos": mant, "gastado": sum((m.monto for m in mant if not m.anulado), bs.CERO), "por_mes": bs.por_mes(b),
        "form": MantenimientoForm(usuario=request.user, initial={"fecha": hoy}),
    })


@permiso_requerido("caja.ver")
@require_POST
def mantenimiento(request, pk):
    _exigir()
    b = get_object_or_404(Bien, pk=pk)
    form = MantenimientoForm(request.POST, usuario=request.user)
    if form.is_valid():
        d = form.cleaned_data
        try:
            m = bs.mantenimiento(b, request.user, d["fecha"], d["detalle"], d["monto"], d["pago"])
            messages.success(request, f"Mantenimiento de S/ {m.monto:.2f} registrado como gasto." if m else "Revisión anotada.")
        except CajaError as e:
            messages.error(request, str(e))
    else:
        messages.error(request, " ".join(e for errs in form.errors.values() for e in errs))
    return redirect("caja:bien", pk=b.pk)


@permiso_requerido("caja.ver")
def baja(request, pk):
    _exigir()
    b = get_object_or_404(Bien, pk=pk, anulado=False, baja_en__isnull=True)
    form = BajaForm(request.POST or None, usuario=request.user)
    volver = reverse("caja:bien", args=[b.pk])
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        try:
            bs.dar_de_baja(b, request.user, d["motivo"], d["detalle"], d.get("venta"), d.get("a_mi_caja"))
            messages.success(request, f"«{b.nombre}» dado de baja.")
            return redirect(volver)
        except CajaError as e:
            form.add_error(None, str(e))
    return render(request, "core/form.html", {"form": form, "titulo": "Dar de baja", "subtitulo": b.nombre, "cancelar": volver,
                                              "breadcrumb": [("Bienes del negocio", reverse("caja:bienes")), (b.nombre, volver)]})


@permiso_requerido("caja.ver")
@require_POST
def anular(request, pk):
    _exigir()
    b = get_object_or_404(Bien, pk=pk)
    try:
        caja = bs.anular(b, request.user, request.POST.get("motivo"))
        messages.success(request, f"«{b.nombre}» anulado." + (
            f" Su pago salió de la caja {caja.numero} y queda en su cierre: si el dinero no salió, regístralo con «Meter dinero»."
            if caja else ""))
        return redirect("caja:bienes")
    except CajaError as e:
        messages.error(request, str(e))
    return redirect(url_segura(request, request.POST.get("next"), reverse("caja:bien", args=[b.pk])))
