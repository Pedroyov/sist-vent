"""Reservar mesa por internet, sin usuario: día, hora, personas, nombre y celular. Ver core/publico.py."""
from datetime import date, time, timedelta

from django.shortcuts import render
from django.utils import timezone

from core.publico import DIAS_ADELANTE, es_robot, exigir, frenar
from core.turnos import dia_texto, hora_texto

from .servicios import ReservaError, pedir_en_linea


def pedir(request):
    negocio = exigir("reservas")
    hoy = timezone.localdate()
    error, hecha = None, None
    datos = request.POST if request.method == "POST" else {"personas": "2"}
    if request.method == "POST":
        try:
            fecha = date.fromisoformat(datos.get("fecha", ""))
            hora = time.fromisoformat(datos.get("hora", ""))
        except ValueError:
            fecha = hora = None
        if es_robot(request):
            error = "No se pudo enviar."
        elif fecha is None or hora is None:
            error = "Elige el día y la hora."
        elif not hoy <= fecha <= hoy + timedelta(days=DIAS_ADELANTE):
            error = f"Por aquí se reserva hasta {DIAS_ADELANTE} días adelante."
        elif frenar(request):
            error = "Ya enviaste varios pedidos. Escríbenos por WhatsApp, por favor."
        else:
            try:
                hecha = pedir_en_linea(fecha, hora, datos.get("personas"), datos.get("nombre"), datos.get("telefono"), datos.get("nota"))
            except ReservaError as e:
                error = str(e)
    return render(request, "publico/mesa.html", {
        "negocio": negocio, "datos": datos, "error": error, "hecha": hecha, "hoy": hoy, "hasta": hoy + timedelta(days=DIAS_ADELANTE),
        "cuando": f"{dia_texto(hecha.fecha)} a las {hora_texto(hecha.hora)}" if hecha else "",
    })
