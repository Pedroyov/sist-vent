"""Venta por peso con balanza (función «balanza»): la etiqueta que imprime la balanza dice qué producto es (su código en
la balanza) y el peso o el precio. Aquí se vuelve variante + cantidad para Vender. La lectura del código está en
`core.codigos.leer_balanza` (la configuración, en Datos del negocio)."""
import re
from decimal import ROUND_HALF_UP, Decimal

from .models import Producto


class BalanzaError(Exception):
    pass


def normalizar(plu):
    """El código de la balanza sin ceros adelante («00123» → «123»); vacío si no hay."""
    plu = str(plu or "").strip()
    if not plu:
        return ""
    if not re.fullmatch(r"\d{1,6}", plu):
        raise BalanzaError("El código de la balanza lleva solo números (hasta 6).")
    return plu.lstrip("0") or "0"


def leer(codigo, ajustes=None):
    """(variante, cantidad) de la etiqueta, o None si el código no es de la balanza."""
    from core.codigos import leer_balanza
    from core.models import Ajustes

    a = ajustes or Ajustes.cargar()
    if not a.usa_balanza:
        return None
    leido = leer_balanza(codigo, a.balanza_prefijo, a.balanza_digitos, a.balanza_trae)
    if leido is None:
        return None
    plu, kilos, soles = leido
    p = Producto.objects.filter(codigo_balanza=plu, activo=True, es_insumo=False).first()
    if p is None:
        raise BalanzaError(f"Ningún producto tiene el código de balanza {plu}.")
    v = p.variantes.filter(activa=True).order_by("orden", "pk").first()
    if v is None:
        raise BalanzaError(f"{p.nombre} no tiene una presentación activa.")
    if kilos is None:
        if not v.precio_venta:
            raise BalanzaError(f"{p.nombre} no tiene precio: no se puede sacar el peso.")
        kilos = soles / v.precio_venta
    cantidad = kilos.quantize(Decimal("0.001"), ROUND_HALF_UP)
    if cantidad <= 0:
        raise BalanzaError("La etiqueta no trae peso.")
    if not p.fraccionable and cantidad != cantidad.to_integral_value():
        raise BalanzaError(f"{p.nombre} se vende por unidades: cámbiale la unidad a kilo.")
    return v, cantidad
