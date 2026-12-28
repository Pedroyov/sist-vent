"""El Manual de usuario dentro del sistema muestra solo lo que el negocio usa: los capítulos y secciones de módulos o
funciones apagados no salen (un gimnasio no ve Mesas ni Cocina). Sigue a lo encendido, no al rubro: si el gimnasio
enciende Delivery, aparece su capítulo.

`CONDICIONES` une el id de cada sección («s-8» para el capítulo 8, «s-4-10» para la 4.10) con lo que la hace aparecer:
"m:mesas" (módulo encendido), "f:combos" (función en uso), "su" (el administrador principal) o "carta" (carta digital
encendida). Varias separadas por «|»: basta una. Lo que no está aquí sale siempre. Si se agrega un capítulo o sección de
un módulo o función, agregarlo aquí también.
"""
import re

RESTAURANTE = "m:mesas|m:delivery"

CONDICIONES = {
    # 1. Qué es y cómo está organizado: es para quien prueba (la demo, los usuarios de prueba); está en el Word, no aquí
    "s-1": "nunca",
    # 3. Configuración
    "s-3-2": RESTAURANTE,
    "s-3-4": "su",
    "s-3-8": "m:mesas",
    # 4. Productos
    "s-4-5": RESTAURANTE, "s-4-6": RESTAURANTE, "s-4-9": "m:mesas",
    "s-4-10": "f:combos", "s-4-11": "f:precios", "s-4-12": "f:promociones", "s-4-13": "m:mesas|m:delivery|carta",
    "s-4-16": "f:lotes", "s-4-17": "f:ubicaciones", "s-4-20": "f:recetas", "s-4-21": "f:produccion", "s-4-22": "f:balanza",
    "s-4-23": "f:temporadas",
    # 5. Menú del día y agotados
    "s-5": "f:menu|f:agotados", "s-5-1": "f:menu", "s-5-2": "f:agotados",
    # 6. Caja
    "s-6-1": "m:caja", "s-6-2": "m:caja", "s-6-3": "m:caja", "s-6-4": "m:caja", "s-6-5": "m:caja", "s-6-6": "m:caja",
    "s-6-8": "f:pagos", "s-6-11": "f:bienes",
    # 7. Vender en mostrador
    "s-7": "m:mostrador", "s-7-4": "m:delivery", "s-7-6": "f:pedido_caja",
    # Restaurante
    "s-8": "m:mesas", "s-9": "m:mesas", "s-10": "m:cocina", "s-11": "m:delivery",
    # 12. Clientes
    "s-12": "m:clientes", "s-12-6": "f:monedero", "s-12-9": "f:ficha",
    # 13. Facturación (13.9 es justamente para quien no la usa)
    "s-13-1": "m:facturacion", "s-13-2": "m:facturacion", "s-13-3": "m:facturacion", "s-13-4": "m:facturacion",
    "s-13-5": "m:facturacion", "s-13-6": "m:facturacion", "s-13-7": "m:facturacion", "s-13-8": "m:facturacion",
    "s-13-10": "m:facturacion",
    # 14. Reportes
    "s-14": "m:reportes",
    # 15. Cobranzas
    "s-15": "m:cobranzas", "s-15-10": "f:ingreso", "s-15-11": "f:ingreso", "s-15-14": "f:clases",
    # 16. Reservas
    "s-16": "m:reservas", "s-16-4": "m:mesas", "s-16-8": "f:en_linea",
    # 17. Citas
    "s-17": "m:citas", "s-17-9": "f:en_linea",
    # 18. Compras
    "s-18": "m:compras",
    # 19. Pedidos, órdenes y cotizaciones
    "s-19": "m:pedidos|m:ordenes|m:cotizaciones", "s-19-7": "m:cotizaciones", "s-19-8": "f:garantias",
}

_SECCION = re.compile(r'<section id="(s-[\d-]+)"')


def cumple(condicion, activos, ajustes, user):
    for parte in condicion.split("|"):
        tipo, _, valor = parte.partition(":")
        if (tipo == "m" and valor in activos) or (tipo == "f" and ajustes.usa(valor)) \
                or (tipo == "su" and user.is_superuser) or (tipo == "carta" and ajustes.carta):
            return True
    return False


def ocultas(ajustes, user):
    """Los ids de las secciones que este negocio (y este usuario) no ve."""
    from .permisos import modulos_activos

    activos = modulos_activos(ajustes)
    return {i for i, c in CONDICIONES.items() if not cumple(c, activos, ajustes, user)}


# Las capturas de la carpeta «aca» se tomaron en la demo del gimnasio (antes «Academia / gimnasio»): el gimnasio usa esas.
CAPTURAS_DE = {"GIM": "ACA"}


def capturas_del_rubro(contenido, rubro, por_rubro):
    """Cambia cada captura por la de este rubro si existe (generar_manual guarda sus medidas en indice.json)."""
    from django.conf import settings

    rubro = CAPTURAS_DE.get(rubro, rubro)
    propias = por_rubro.get(rubro) or {}
    if not propias:
        return contenido
    base = re.escape(f"{settings.STATIC_URL}manual/capturas/")

    def cambiar(m):
        stem = m.group(1)
        if stem not in propias:
            return m.group(0)
        w, h = propias[stem]
        return f'src="{settings.STATIC_URL}manual/capturas/{rubro.lower()}/{stem}.jpg" width="{w}" height="{h}"'

    return re.sub(rf'src="{base}([\w-]+)\.jpg" width="\d+" height="\d+"', cambiar, contenido)


def filtrar(contenido, indice, quitar):
    """Quita del HTML del manual las secciones de `quitar` (con todo lo que tienen dentro) y del índice sus entradas."""
    if not quitar:
        return contenido, indice
    partes, pos = [], 0
    for m in _SECCION.finditer(contenido):
        if m.start() < pos or m.group(1) not in quitar:
            continue
        # dónde cierra esta sección: contar las que abren y cierran desde aquí
        nivel, i = 0, m.start()
        for t in re.finditer(r"<section\b|</section>", contenido[m.start():]):
            nivel += 1 if t.group(0) == "<section" else -1
            if nivel == 0:
                i = m.start() + t.end()
                break
        partes.append(contenido[pos:m.start()])
        pos = i
    partes.append(contenido[pos:])
    quitados = set(quitar)
    indice = [e for e in indice if e["id"] not in quitados and "-".join(e["id"].split("-")[:2]) not in quitados]
    return "".join(partes), indice
