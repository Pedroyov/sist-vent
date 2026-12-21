from datetime import timedelta

from django.contrib import messages
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from core.permisos import modulos_activos, permiso_requerido

from .forms import PersonaForm
from .models import Persona


def _comisiones():
    from core.models import Ajustes

    return Ajustes.cargar().usa_comisiones


def _pagos():
    from core.models import Ajustes

    return Ajustes.cargar().usa_pagos


@permiso_requerido("personal.editar")
def lista(request):
    modulos = modulos_activos()
    hoy = timezone.localdate()
    con_citas = "citas" in modulos
    qs = Persona.objects.select_related("usuario").prefetch_related("servicios")
    if con_citas:
        from django.db.models import Prefetch

        from citas.models import Ausencia

        qs = qs.prefetch_related("horarios", Prefetch("ausencias", queryset=Ausencia.objects.filter(hasta__gte=hoy).order_by("desde"),
                                                      to_attr="futuras"))
    personas = list(qs)
    for p in personas:
        if con_citas:
            p.dias = [h.get_dia_display()[:3] for h in p.horarios.all()]
            p.proxima_ausencia = p.futuras[0] if p.futuras else None
    ctx = {"lista": personas, "con_citas": con_citas, "con_delivery": "delivery" in modulos, "comisiones": _comisiones(), "pagos": _pagos()}
    if con_citas:
        from citas.forms import ConfigForm
        from citas.models import Config

        ctx["form_cfg"] = ConfigForm(instance=Config.cargar())
    return render(request, "personal/lista.html", ctx)


@permiso_requerido("personal.editar")
def ficha(request, pk=None):
    p = get_object_or_404(Persona, pk=pk) if pk else None
    modulos = modulos_activos()
    con_citas = "citas" in modulos
    kw = {"modulos": modulos, "comisiones": _comisiones(), "pagos": _pagos()}
    dias = None
    if con_citas:
        from citas.forms import HorariosFormSet
        from citas.views import guardar_horarios, horarios_de
    if request.method == "POST":
        form = PersonaForm(request.POST, instance=p, **kw)
        if con_citas:
            dias = HorariosFormSet(request.POST, prefix="h")
        if form.is_valid() and (dias is None or dias.is_valid()):
            from core.bitacora import anotar, cambios_form

            dinero = cambios_form(form, ["sueldo", "sueldo_cada", "comision", "pago_entrega"]) if p else {}
            with transaction.atomic():
                p = form.save()
                if dinero:  # lo que se le paga: que quede quién lo cambió y de cuánto a cuánto
                    anotar("personal.pago", f"{p.nombre}: " + ", ".join(f"{form.fields[k].label} {a} → {d}" for k, (a, d) in dinero.items()),
                           objeto=p, antes={k: v[0] for k, v in dinero.items()}, despues={k: v[1] for k, v in dinero.items()})
                if dias is not None and p.atiende_citas:
                    guardar_horarios(p, dias)
                if p.usuario_id:
                    _dar_rol(p.usuario)
            messages.success(request, f"{p.nombre} guardado.")
            return redirect("personal:persona", pk=p.pk)
    else:
        form = PersonaForm(instance=p, **kw)
        if con_citas:
            dias = HorariosFormSet(initial=horarios_de(p), prefix="h")
    ctx = {"form": form, "p": p, "con_citas": con_citas, "hoy": timezone.localdate()}
    if con_citas:
        from citas.forms import AusenciaForm
        from citas.models import DIAS

        hoy = timezone.localdate()
        ctx.update({"dias": dias, "filas": list(zip(DIAS, dias.forms)), "form_aus": AusenciaForm(initial={"desde": hoy, "hasta": hoy}),
                    "ausencias": p.ausencias.filter(hasta__gte=hoy - timedelta(days=30)).order_by("-desde") if p else []})
    return render(request, "personal/ficha.html", ctx)


@permiso_requerido("personal.editar")
def pagos(request):
    """Cuánto le toca a cada persona en el periodo, cuánto ya se le pagó y cuánto falta (función «Pagos al personal»)."""
    from caja.models import SesionCaja
    from core.permisos import puede
    from reportes.servicios import ATAJOS, periodo

    from .pagos import cuentas

    if not _pagos():
        messages.info(request, "Activa «Pagos al personal» en Configuración → Módulos del sistema.")
        return redirect("personal:lista")
    desde, hasta, atajo = periodo(request, defecto="mes")
    c = cuentas(desde, hasta)
    if request.GET.get("excel"):
        from core.excel import descargar

        return descargar("pagos_personal", [(f"{desde:%d.%m} al {hasta:%d.%m.%Y}", ["Persona", "Sueldo", "Comisión", "Le toca", "Pagado", "Falta"],
                                             [[f["persona"].nombre, f["sueldo"], f["comision"], f["toca"], f["pagado"], f["falta"]]
                                              for f in c["filas"]])])
    if request.GET.get("formato") == "a4":  # planilla del periodo, o la constancia de una persona (?persona=) con su firma
        from core.documentos import documento

        from .pagos import pagos_de

        pid = request.GET.get("persona")
        if pid:
            f = next((x for x in c["filas"] if str(x["persona"].pk) == pid), None)
            if f is None:
                messages.info(request, "Esa persona no tiene nada en este periodo.")
                return redirect(f"{request.path}?desde={desde:%Y-%m-%d}&hasta={hasta:%Y-%m-%d}")
            return documento(request, "personal/constancia_pago_a4.html", {
                "f": f, "pagos": pagos_de(f["persona"], desde, hasta), "desde": desde, "hasta": hasta},
                f"Pagos {f['persona'].nombre} {desde:%d-%m-%Y}")
        return documento(request, "personal/planilla_a4.html", {"c": c, "desde": desde, "hasta": hasta},
                         f"Pagos al personal {desde:%d-%m-%Y} al {hasta:%d-%m-%Y}")
    caja = SesionCaja.abierta_de(request.user) if puede(request.user, "caja.usar") else None
    return render(request, "personal/pagos.html", {
        "desde": desde, "hasta": hasta, "atajo": atajo, "atajos": ATAJOS, "c": c, "caja": caja,
        "fuera": puede(request.user, "caja.ver"), "volver": request.get_full_path(), "a4": True,
    })


def _dar_rol(user):
    """Quien atiende citas y tiene usuario sin rol recibe «Profesional» (ve su agenda)."""
    from django.contrib.auth.models import Group

    from core.permisos import PROFESIONAL

    if not user.groups.exists() and not user.is_superuser and getattr(getattr(user, "persona", None), "atiende_citas", False) \
            and "citas" in modulos_activos():
        g = Group.objects.filter(name=PROFESIONAL).first()
        if g:
            user.groups.add(g)
            from core.bitacora import anotar

            anotar("usuario.modificado", f"Usuario «{user.username}»: rol Profesional (atiende citas en Personal)", objeto=user,
                   antes={"roles": []}, despues={"roles": [PROFESIONAL]})
