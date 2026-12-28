"""Página pública para reservar (sin usuario): el cliente pide cita (Citas) o reserva mesa (Reservas).

Se enciende en Datos del negocio → Funciones → «Reservas y citas por internet». Cada módulo pone su pantalla
(citas/publico.py, reservas/publico.py); aquí está lo común: si está encendida, el freno contra abusos (máximo de
pedidos por IP y el campo trampa para robots) y la portada que muestra lo que el negocio ofrece.
Lo pedido llega «Por confirmar», sin usuario que lo tomó; el negocio confirma por WhatsApp.
"""
from django.core.cache import cache
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse

from .models import Ajustes
from .permisos import modulos_activos, permiso_requerido

MAX_POR_HORA = 5  # pedidos desde una misma conexión en una hora
DIAS_ADELANTE = 14  # hasta cuántos días adelante se puede pedir


def ofrece(ajustes=None):
    """Lo que la página ofrece: subconjunto de {"citas", "reservas"}. Vacío = la página no existe."""
    a = ajustes or Ajustes.cargar()
    if not a.usa_en_linea:
        return set()
    return {"citas", "reservas"} & set(modulos_activos(a))


def exigir(modulo):
    """En las vistas públicas: 404 si la función o el módulo están apagados (como si la página no existiera)."""
    a = Ajustes.cargar()
    if modulo not in ofrece(a):
        raise Http404
    return a


def es_robot(request):
    """El campo trampa «web» va oculto: una persona no lo llena."""
    return bool(request.POST.get("web", "").strip())


def frenar(request):
    """True si esta conexión ya pidió demasiado en la última hora. Si no, cuenta este pedido."""
    from .utils import ip_cliente

    clave = f"en_linea:{ip_cliente(request)}"
    n = cache.get(clave, 0)
    if n >= MAX_POR_HORA:
        return True
    cache.set(clave, n + 1, 3600)
    return False


def reservar(request):
    a = Ajustes.cargar()
    hay = ofrece(a)
    if not hay:
        raise Http404
    if len(hay) == 1:
        return redirect("pedir_cita" if "citas" in hay else "pedir_mesa")
    return render(request, "publico/inicio.html", {"negocio": a, "hay": hay})


@permiso_requerido("config.negocio")
def reservar_qr(request):
    """Hoja para imprimir o compartir: el enlace y el QR de la página para reservar."""
    from .utils import qr_svg

    if not ofrece():
        return redirect("core:datos_negocio")
    url = request.build_absolute_uri(reverse("reservar"))
    return render(request, "publico/qr.html", {"url": url, "qr": qr_svg(url, 260), "qr_chico": qr_svg(url, 150)})


def recibo(request, token):
    """Ticket o recibo por enlace firmado (sin usuario): lo que abre el cliente desde el mensaje de WhatsApp. La página
    lleva og:image para que WhatsApp muestre la imagen del recibo como vista previa del enlace."""
    from .recibo import a_texto, por_token, respuesta_png

    r = por_token(token)
    if r is None:
        raise Http404
    tipo, obj, lineas, archivo = r
    negocio = Ajustes.cargar()
    pie = "Sistema PyrSoft" if negocio.ticket_pyrsoft else ""
    if request.GET.get("pdf"):  # para guardarlo o mandarlo al contador
        from django.http import HttpResponse

        from .recibo import a_pdf

        resp = HttpResponse(a_pdf(lineas, pie), content_type="application/pdf")
        resp["Content-Disposition"] = f'attachment; filename="{archivo[:-4]}.pdf"'
        resp["Cache-Control"] = "private, no-store"
        return resp
    if request.GET.get("imagen"):
        resp = respuesta_png(lineas, archivo, pie)
        if request.GET.get("descargar"):
            resp["Content-Disposition"] = f'attachment; filename="{archivo}"'
        return resp
    titulo = next((l[1] for l in lineas if l[0] == "sub"), "Recibo")
    total = next((f"{l[1]}: {l[2]}" for l in lineas if l[0] == "total"), "")
    enlaces = [(l[1], l[2]) for l in lineas if l[0] == "enlace"]
    return render(request, "publico/recibo.html", {"negocio": negocio, "titulo": titulo, "total": total, "archivo": archivo,
                                                   "imagen": request.build_absolute_uri(request.path) + "?imagen=1",
                                                   "enlaces": enlaces, "texto": a_texto([l for l in lineas if l[0] != "enlace"])})
