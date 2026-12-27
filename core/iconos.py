"""Ícono del sistema cuando el negocio no subió logo: un símbolo (pesa, cubiertos, tijeras…) sobre el color del negocio.

Lo elige solo el superusuario (Datos del negocio). Vacío = el de su tipo de negocio. Si el negocio sube su logo, manda
el logo. Los PNG se arman al pedirlos (`core:icono`) y el navegador los guarda: la URL lleva el símbolo y el color, así
que cambia sola cuando cambia cualquiera de los dos. Los símbolos son de Bootstrap Icons (licencia MIT, en
static/img/glifos), salvo la pesa y el polo, dibujados para el sistema.
"""
from io import BytesIO

from .models import Rubro

ICONOS = [
    ("bolsa", "Bolsa"), ("carrito", "Carrito"), ("tienda", "Tienda"), ("cubiertos", "Cubiertos"), ("cafe", "Café"),
    ("tijeras", "Tijeras"), ("corazon", "Salud"), ("pesa", "Pesa"), ("libro", "Libro"), ("polo", "Polo"),
    ("torta", "Torta"), ("llave", "Llave"), ("herramientas", "Herramientas"), ("regalo", "Regalo"),
]
CODIGOS = {c for c, _ in ICONOS}

POR_RUBRO = {
    Rubro.TIENDA: "bolsa", Rubro.RESTAURANTE: "cubiertos", Rubro.ROPA: "polo", Rubro.LIBRERIA: "libro",
    Rubro.PELUQUERIA: "tijeras", Rubro.ACADEMIA: "pesa", Rubro.PANADERIA: "torta", Rubro.TALLER: "llave",
}
COLOR = "#0d6efd"  # si el negocio no eligió color


def del_negocio(ajustes):
    """Código del ícono que usa el negocio: el elegido o el de su tipo de negocio."""
    return ajustes.icono if ajustes.icono in CODIGOS else POR_RUBRO.get(ajustes.rubro, "bolsa")


def color_de(ajustes):
    c = (ajustes.color or "").strip()
    return c if len(c) == 7 and c.startswith("#") else COLOR


def clave(ajustes):
    """Parte de la URL: cambia cuando cambia el símbolo o el color (el navegador pide el nuevo)."""
    return f"{del_negocio(ajustes)}{color_de(ajustes)[1:].lower()}"


def png(codigo, color, tam, completo=False):
    """PNG de `tam` px: el símbolo en blanco (u oscuro si el color es muy claro) sobre un cuadrado redondeado del color.
    `completo` = cuadrado entero, para el ícono «maskable» y el de iPhone (el sistema le pone su propia forma)."""
    from django.contrib.staticfiles import finders
    from PIL import Image, ImageDraw

    codigo = codigo if codigo in CODIGOS else "bolsa"
    r, g, b = (int(color[i:i + 2], 16) for i in (1, 3, 5))
    claro = (0.299 * r + 0.587 * g + 0.114 * b) > 190
    grande = tam * 4  # se dibuja grande y se achica: bordes suaves
    lienzo = Image.new("RGBA", (grande, grande), (0, 0, 0, 0))
    dibujo = ImageDraw.Draw(lienzo)
    if completo:
        dibujo.rectangle((0, 0, grande, grande), fill=(r, g, b, 255))
    else:
        dibujo.rounded_rectangle((0, 0, grande - 1, grande - 1), radius=int(grande * 0.22), fill=(r, g, b, 255))
    with Image.open(finders.find(f"img/glifos/{codigo}.png")) as glifo:
        lado = int(grande * (0.52 if completo else 0.6))
        mascara = glifo.convert("RGBA").resize((lado, lado), Image.LANCZOS).getchannel("A")
    tinta = Image.new("RGBA", (lado, lado), (33, 37, 41, 255) if claro else (255, 255, 255, 255))
    lienzo.paste(tinta, ((grande - lado) // 2, (grande - lado) // 2), mascara)
    salida = BytesIO()
    lienzo.resize((tam, tam), Image.LANCZOS).save(salida, "PNG")
    return salida.getvalue()
