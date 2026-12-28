"""Un ticket o recibo armado una sola vez (sus líneas) y mostrado de dos formas:

- `a_texto`: el mensaje de WhatsApp de siempre (enlace wa.me, directo al número del cliente).
- `a_png`: una imagen para mandarla como archivo desde el menú Compartir del celular. Es gratis: no usa la API de
  WhatsApp. Se dibuja con Pillow (ya instalado), sin PDF. La letra es Roboto (licencia OFL, en core/fuentes, recortada
  a letras latinas: ~48 KB cada una); la que trae Pillow no tiene tildes ni «¡».

Cada línea es una tupla:
    ("titulo", texto)          nombre del negocio
    ("sub", texto)             número y fecha
    ("item", izquierda, monto) una fila con su importe a la derecha
    ("total", izquierda, monto)
    ("nota", texto)            texto suelto (nota del ticket, «¡Gracias!»)
    ("aviso", texto)           en rojo (ANULADO)
    ("enlace", etiqueta, url)  solo en el texto: en una imagen no se puede tocar
    ("",)                      espacio / separador
"""
from functools import lru_cache
from io import BytesIO
from pathlib import Path

ANCHO = 600
MARGEN = 36
FUENTES = Path(__file__).resolve().parent / "fuentes"


def a_texto(lineas):
    out = []
    for l in lineas:
        tipo = l[0]
        if tipo == "titulo":
            out.append(f"*{l[1]}*")
        elif tipo in ("sub", "nota", "aviso"):
            out.append(l[1])
        elif tipo == "item":
            out.append(f"{l[1]}: {l[2]}")
        elif tipo == "total":
            out.append(f"*{l[1]}: {l[2]}*")
        elif tipo == "enlace":
            out.append(f"{l[1]}: {l[2]}")
        else:
            out.append("")
    return "\n".join(out)


@lru_cache(maxsize=16)
def _letra(tam, negrita=False):
    from PIL import ImageFont

    return ImageFont.truetype(str(FUENTES / ("Roboto-Bold.ttf" if negrita else "Roboto-Regular.ttf")), tam)


def _partir(texto, letra, ancho):
    """Corta un texto en renglones que entren en `ancho` píxeles."""
    renglones, actual = [], ""
    for palabra in str(texto).split():
        prueba = f"{actual} {palabra}".strip()
        if letra.getlength(prueba) <= ancho or not actual:
            actual = prueba
        else:
            renglones.append(actual)
            actual = palabra
    return renglones + ([actual] if actual else []) or [""]


def a_png(lineas, pie=""):
    """La imagen del ticket (PNG). `pie`: una línea chica al final (ej. «Sistema PyrSoft»), opcional."""
    from PIL import Image, ImageDraw

    negro, gris, rojo, linea = (33, 37, 41), (108, 117, 125), (200, 35, 51), (206, 212, 218)
    util = ANCHO - 2 * MARGEN
    f = {"titulo": _letra(30, True), "sub": _letra(19), "item": _letra(22), "total": _letra(27, True), "nota": _letra(19), "aviso": _letra(24, True)}
    # 1) qué se dibuja y dónde (para saber el alto), 2) se dibuja
    pasos, y = [], MARGEN
    for l in lineas:
        tipo = l[0]
        if tipo == "enlace":
            continue
        if tipo in ("titulo", "sub", "nota", "aviso"):
            letra = f[tipo]
            for r in _partir(l[1], letra, util):
                pasos.append(("centro", r, letra, y, negro if tipo == "titulo" else rojo if tipo == "aviso" else gris, tipo in ("titulo", "aviso")))
                y += int(letra.size * 1.35)
            if tipo == "titulo":
                y += 4
        elif tipo in ("item", "total"):
            letra = f[tipo]
            if tipo == "total":
                pasos.append(("raya", None, None, y, linea, False))
                y += 14
            monto = str(l[2])
            ancho_monto = letra.getlength(monto) + 16
            renglones = _partir(l[1], letra, util - ancho_monto)
            for n, r in enumerate(renglones):
                pasos.append(("izq", r, letra, y, negro, tipo == "total"))
                if n == 0:
                    pasos.append(("der", monto, letra, y, negro, tipo == "total"))
                y += int(letra.size * 1.35)
            y += 4
        else:
            pasos.append(("puntos", None, None, y + 8, linea, False))
            y += 18
    if pie:
        y += 10
        pasos.append(("centro", pie, _letra(15), y, gris, False))
        y += 22
    img = Image.new("RGB", (ANCHO, y + MARGEN), "white")
    d = ImageDraw.Draw(img)
    for como, texto, letra, yy, color, _ in pasos:
        if como == "raya":
            d.line((MARGEN, yy, ANCHO - MARGEN, yy), fill=color, width=2)
        elif como == "puntos":
            for x in range(MARGEN, ANCHO - MARGEN, 12):
                d.line((x, yy, x + 6, yy), fill=color, width=1)
        elif como == "centro":
            d.text(((ANCHO - letra.getlength(texto)) / 2, yy), texto, font=letra, fill=color)
        elif como == "izq":
            d.text((MARGEN, yy), texto, font=letra, fill=color)
        else:
            d.text((ANCHO - MARGEN - letra.getlength(texto), yy), texto, font=letra, fill=color)
    buf = BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def a_pdf(lineas, pie=""):
    """El mismo recibo en PDF (una página con la imagen; Pillow lo guarda sin otra librería)."""
    from PIL import Image

    img = Image.open(BytesIO(a_png(lineas, pie))).convert("RGB")
    buf = BytesIO()
    img.save(buf, "PDF", resolution=150)  # 600 px a 150 ppp ≈ 10 cm de ancho, como un ticket grande
    return buf.getvalue()


def respuesta_png(lineas, archivo, pie=""):
    from django.http import HttpResponse

    r = HttpResponse(a_png(lineas, pie), content_type="image/png")
    r["Content-Disposition"] = f'inline; filename="{archivo}"'
    r["Cache-Control"] = "private, no-store"
    return r


# --- Enlace público al ticket o recibo: «Ver tu recibo: https://…» en el mensaje de WhatsApp ------------------------
# WhatsApp no deja adjuntar un archivo desde un enlace wa.me, pero sí muestra la vista previa de un enlace: la página
# lleva og:image con la imagen del recibo, así el cliente lo ve en el chat. El enlace va firmado (como «Mi carné»):
# nadie puede adivinar el de otro. No se guarda nada: la imagen se arma cuando alguien abre el enlace.

TIPOS = {"v": "venta", "c": "recibo de cuotas"}


def token(tipo, pk):
    from django.core.signing import Signer

    return f"{tipo}{pk}-{Signer(salt='recibo-publico').signature(f'{tipo}{pk}')[:12]}"


def por_token(valor):
    """(tipo, objeto, líneas, nombre del archivo) o None si el enlace no es válido."""
    import re

    m = re.fullmatch(r"([vc])(\d+)-([\w-]{12})", str(valor or ""))
    if not m or token(m.group(1), int(m.group(2))) != valor:
        return None
    from .models import Ajustes

    negocio, pk = Ajustes.cargar(), int(m.group(2))
    if m.group(1) == "v":
        from ventas.models import Venta
        from ventas.views import lineas_ticket

        v = Venta.objects.prefetch_related("items", "comprobantes").filter(pk=pk).first()
        return v and ("v", v, lineas_ticket(v, negocio), f"ticket-{v.numero_str}.png")
    from cobranzas.models import Pago
    from cobranzas.servicios import lineas_recibo

    p = Pago.objects.prefetch_related("detalles__cuota__inscripcion__plan", "comprobantes").filter(pk=pk).first()
    return p and ("c", p, lineas_recibo(p, negocio.nombre_mostrar), f"recibo-{p.numero}.png")


def enlace(request, tipo, pk):
    """La dirección completa (https://…) para el mensaje de WhatsApp."""
    from django.urls import reverse

    return request.build_absolute_uri(reverse("recibo_publico", args=[token(tipo, pk)]))
