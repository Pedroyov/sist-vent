"""Códigos de barras en SVG, sin librerías: EAN-13 (los de 13 dígitos, como los de fábrica) y Code 128 (cualquier otro
código: letras, números, guiones). Para las etiquetas de precio. Se leen con cualquier lector o con la cámara del sistema."""

# Code 128: ancho de barras y espacios de cada valor (0 a 106). 103-105 = inicio A/B/C, 106 = fin.
_C128 = (
    "212222 222122 222221 121223 121322 131222 122213 122312 132212 221213 221312 231212 112232 122132 122231 113222 "
    "123122 123221 223211 221132 221231 213212 223112 312131 311222 321122 321221 312212 322112 322211 212123 212321 "
    "232121 111323 131123 131321 112313 132113 132311 211313 231113 231311 112133 112331 132131 113123 113321 133121 "
    "313121 211331 231131 213113 213311 213131 311123 311321 331121 312113 312311 332111 314111 221411 431111 111224 "
    "111422 121124 121421 141122 141221 112214 112412 122114 122411 142112 142211 241211 221114 413111 241112 134111 "
    "111242 121142 121241 114212 124112 124211 411212 421112 421211 212141 214121 412121 111143 111341 131141 114113 "
    "114311 411113 411311 113141 114131 311141 411131 211412 211214 211232 2331112"
).split()

# EAN-13: patrones L, G y R de cada dígito, y qué mezcla L/G usa la primera mitad según el primer dígito
_L = ("0001101", "0011001", "0010011", "0111101", "0100011", "0110001", "0101111", "0111011", "0110111", "0001011")
_G = tuple("".join("1" if b == "0" else "0" for b in p)[::-1] for p in _L)
_R = tuple("".join("1" if b == "0" else "0" for b in p) for p in _L)
_PARIDAD = ("LLLLLL", "LLGLGG", "LLGGLG", "LLGGGL", "LGLLGG", "LGGLLG", "LGGGLL", "LGLGLG", "LGLGGL", "LGGLGL")


def digito_ean(doce):
    """Dígito de control de un EAN-13 a partir de sus 12 primeros dígitos."""
    s = sum(int(d) * (3 if i % 2 else 1) for i, d in enumerate(doce))
    return str((10 - s % 10) % 10)


def es_ean13(codigo):
    return len(codigo) == 13 and codigo.isdigit() and digito_ean(codigo[:12]) == codigo[12]


def ean_interno(numero):
    """Un EAN-13 para lo que no trae código: prefijo 20 (uso interno de la tienda, no choca con los de fábrica)."""
    doce = f"20{int(numero):010d}"[:12]
    return doce + digito_ean(doce)


def leer_balanza(codigo, prefijo="21", digitos=5, trae="P"):
    """La etiqueta de una balanza: EAN-13 = prefijo (2) + código del producto (PLU) + peso en gramos o precio en
    céntimos + dígito de control. Devuelve (plu, kilos, None) o (plu, None, soles), o None si no es de la balanza.
    El prefijo 20 no se usa: es el de los códigos internos (`ean_interno`)."""
    from decimal import Decimal

    codigo = str(codigo or "").strip()
    if not (es_ean13(codigo) and len(prefijo) == 2 and codigo.startswith(prefijo) and prefijo != "20"):
        return None
    plu, valor = codigo[2:2 + digitos], int(codigo[2 + digitos:12])
    if trae == "I":
        return plu.lstrip("0") or "0", None, Decimal(valor) / 100
    return plu.lstrip("0") or "0", Decimal(valor) / 1000, None


def _modulos_ean(codigo):
    bits = "101"
    for d, tipo in zip(codigo[1:7], _PARIDAD[int(codigo[0])]):
        bits += (_L if tipo == "L" else _G)[int(d)]
    bits += "01010"
    for d in codigo[7:]:
        bits += _R[int(d)]
    return bits + "101"


def _modulos_128(texto):
    """Code 128 B (letras y números); con solo dígitos en cantidad par usa el C, que es más corto."""
    if texto.isdigit() and len(texto) % 2 == 0 and len(texto) >= 4:
        valores = [105] + [int(texto[i:i + 2]) for i in range(0, len(texto), 2)]
    else:
        if any(not 32 <= ord(ch) <= 126 for ch in texto):
            raise ValueError("El código tiene letras que no van en un código de barras.")
        valores = [104] + [ord(ch) - 32 for ch in texto]
    control = (valores[0] + sum(v * i for i, v in enumerate(valores[1:], start=1))) % 103
    bits = ""
    for v in valores + [control, 106]:
        for i, ancho in enumerate(_C128[v]):
            bits += ("1" if i % 2 == 0 else "0") * int(ancho)
    return bits


def modulos(codigo):
    """La secuencia de barras (1) y espacios (0) del código."""
    codigo = str(codigo or "").strip()
    if not codigo:
        raise ValueError("Sin código.")
    return _modulos_ean(codigo) if es_ean13(codigo) else _modulos_128(codigo)


def svg(codigo, alto=40, modulo=1.0):
    """El código de barras como SVG (sin el texto debajo: la etiqueta lo pone). Con zona en blanco a los costados."""
    bits = modulos(codigo)
    margen = 10
    ancho = (len(bits) + 2 * margen) * modulo
    rects, x, i = [], margen, 0
    while i < len(bits):
        if bits[i] == "1":
            j = i
            while j < len(bits) and bits[j] == "1":
                j += 1
            rects.append(f'<rect x="{(margen + i) * modulo:g}" y="0" width="{(j - i) * modulo:g}" height="{alto}"/>')
            i = j
        else:
            i += 1
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {ancho:g} {alto}" preserveAspectRatio="none" class="barras">'
            f'<rect width="100%" height="100%" fill="#fff"/><g fill="#000">{"".join(rects)}</g></svg>')
