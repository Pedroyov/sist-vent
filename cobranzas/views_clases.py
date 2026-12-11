"""Pantallas de las clases con cupo (función «clases»)."""
from datetime import timedelta

from django.contrib import messages
from django.db.models import Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_date

from core.permisos import permiso_requerido
from core.utils import entero

from . import clases as s
from .forms import ClaseForm
from .models import Clase, Inscripcion, LugarClase
from .servicios import estado_ingreso, para_ingreso

USAN = ("cobranzas.ingreso", "cobranzas.inscribir", "cobranzas.gestionar")


def _exigir():
    if not s.activas():
        raise Http404


def _fecha(request):
    return parse_date(request.GET.get("fecha") or request.POST.get("fecha") or "") or timezone.localdate()


@permiso_requerido(*USAN)
def lista(request):
    _exigir()
    hoy = timezone.localdate()
    if request.GET.get("ver") == "horario":
        return render(request, "cobranzas/clases.html", {"horario": True, "clases": Clase.objects.select_related("instructor").order_by("-activa", "hora", "nombre"),
                                                         "hoy": hoy})
    fecha = _fecha(request)
    return render(request, "cobranzas/clases.html", {
        "fecha": fecha, "hoy": hoy, "clases": s.del_dia(fecha), "anterior": fecha - timedelta(days=1), "siguiente": fecha + timedelta(days=1),
    })


@permiso_requerido(*USAN)
def clase(request, pk):
    _exigir()
    c = get_object_or_404(Clase.objects.select_related("instructor"), pk=pk)
    fecha, hoy = _fecha(request), timezone.localdate()
    volver = f"{reverse('cobranzas:clase', args=[c.pk])}?fecha={fecha:%Y-%m-%d}"
    if request.method == "POST":
        accion = request.POST.get("accion")
        try:
            if accion == "separar":
                insc = get_object_or_404(Inscripcion, pk=entero(request.POST.get("inscripcion")))
                s.separar(c, fecha, insc, request.user)
                messages.success(request, f"{insc.quien} tiene su lugar.")
            else:
                lugar = get_object_or_404(LugarClase, pk=entero(request.POST.get("lugar")), clase=c)
                if accion == "quitar":
                    s.quitar(lugar)
                elif accion in ("asistio", "no_asistio"):
                    s.marcar(lugar, request.user, accion == "asistio")
        except s.ClaseError as e:
            messages.error(request, str(e))
        return redirect(volver)
    lugares = list(LugarClase.objects.filter(clase=c, fecha=fecha).select_related("inscripcion__cliente", "inscripcion__plan"))
    q = request.GET.get("q", "").strip()
    encontrados = []
    if len(q) >= 2:
        qs = Inscripcion.objects.filter(estado=Inscripcion.Estado.ACTIVA).exclude(lugares__clase=c, lugares__fecha=fecha)
        for palabra in q.split():
            qs = qs.filter(Q(cliente__nombre__icontains=palabra) | Q(alumno__icontains=palabra)
                           | Q(cliente__numero_documento__startswith=palabra) | Q(cliente__telefono__icontains=palabra))
        encontrados = list(para_ingreso(qs.order_by("cliente__nombre", "alumno"))[:10])
        for i in encontrados:
            i.e = estado_ingreso(i, hoy)
    return render(request, "cobranzas/clase.html", {
        "c": c, "fecha": fecha, "hoy": hoy, "lugares": lugares, "libres": max(0, c.cupo - len(lugares)), "q": q, "encontrados": encontrados,
        "toca": fecha.weekday() in (c.dias or []) and c.activa, "volver": volver,
    })


@permiso_requerido("cobranzas.gestionar")
def form(request, pk=None):
    _exigir()
    obj = get_object_or_404(Clase, pk=pk) if pk else None
    f = ClaseForm(request.POST or None, instance=obj)
    if request.method == "POST" and f.is_valid():
        c = f.save()
        messages.success(request, f"Clase «{c.nombre}» guardada.")
        return redirect(reverse("cobranzas:clases") + "?ver=horario")
    return render(request, "core/form.html", {
        "form": f, "titulo": f"Editar {obj.nombre}" if obj else "Nueva clase", "cancelar": reverse("cobranzas:clases") + "?ver=horario",
        "breadcrumb": [("Clases", reverse("cobranzas:clases"))],
    })
