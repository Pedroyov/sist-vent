"""Pedir cita por internet, sin usuario: servicio → día → hora libre → nombre y celular. Ver core/publico.py."""
from datetime import date, timedelta

from django.http import Http404
from django.shortcuts import render
from django.utils import timezone

from core.publico import DIAS_ADELANTE, es_robot, exigir, frenar
from core.turnos import dia_corto, dia_texto, hora_texto
from core.utils import entero

from .servicios import CitaError, horas_en_linea, pedir_en_linea, servicios_en_linea


def _fecha(texto, dias):
    try:
        f = date.fromisoformat(texto or "")
    except ValueError:
        return None
    return f if f in dias else None


def pedir(request):
    negocio = exigir("citas")
    hoy = timezone.localdate()
    dias = [hoy + timedelta(days=i) for i in range(DIAS_ADELANTE + 1)]
    servicios = servicios_en_linea()
    datos = request.POST if request.method == "POST" else request.GET
    servicio = None
    sid = entero(datos.get("s"))
    if sid:
        servicio = next((v for v in servicios if v.pk == sid), None)
        if servicio is None:
            raise Http404  # servicio que ya no se ofrece
    fecha = _fecha(datos.get("f"), dias) if servicio else None
    horas = horas_en_linea(servicio, fecha) if fecha else []
    minutos = entero(datos.get("t")) if fecha else None
    if minutos is not None and minutos not in dict(horas):
        minutos = None
    error, hecha = None, None
    if request.method == "POST" and servicio and fecha and minutos is not None:
        if es_robot(request):
            error = "No se pudo enviar."
        elif frenar(request):
            error = "Ya enviaste varios pedidos. Escríbenos por WhatsApp, por favor."
        else:
            try:
                hecha = pedir_en_linea(servicio, fecha, minutos, datos.get("nombre"), datos.get("telefono"), datos.get("nota"))
            except CitaError as e:
                error = str(e)
                horas = horas_en_linea(servicio, fecha)
                if minutos not in dict(horas):
                    minutos = None
    return render(request, "publico/cita.html", {
        "negocio": negocio, "servicios": servicios, "servicio": servicio, "fecha": fecha, "horas": [(t, hora_texto(t)) for t, _ in horas],
        "minutos": minutos, "hora": hora_texto(minutos) if minutos is not None else "", "datos": datos, "error": error, "hecha": hecha,
        "dias": [(d, dia_corto(d, hoy)) for d in dias],
        "cuando": f"{dia_texto(hecha.fecha, hoy).capitalize()} a las {hora_texto(hecha.inicio)}" if hecha else "",
    })
