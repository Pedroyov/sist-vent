"""Gráficas en SVG hechas aquí (sin librerías): barras agrupadas con una línea encima. Se ven igual en el celular, en
la PC y al imprimir; los colores salen de las variables de Bootstrap (modo claro y oscuro). Se pasan a la plantilla ya
listas (`mark_safe`)."""
from decimal import Decimal

from django.utils.html import escape
from django.utils.safestring import mark_safe

COLORES = {"azul": "var(--bs-primary)", "gris": "var(--bs-secondary-bg-subtle, #ced4da)", "verde": "var(--bs-success)",
           "rojo": "var(--bs-danger)", "ambar": "var(--bs-warning)", "linea": "var(--bs-emphasis-color)"}


def _corto(v):
    v = float(v)
    if abs(v) >= 1000:
        return f"{v / 1000:,.1f}k".replace(".0k", "k")
    return f"{v:,.0f}"


def barras(etiquetas, series, linea=None, alto=240, ancho=560):
    """`series`: [(nombre, [valores], color)] en barras agrupadas; `linea`: (nombre, [valores], color) o None.
    Los valores negativos bajan de la línea del cero. Devuelve el SVG con su leyenda."""
    n = len(etiquetas)
    if not n:
        return ""
    todos = [float(v) for _, vs, _ in series for v in vs] + ([float(v) for v in linea[1]] if linea else [])
    maximo, minimo = max(todos + [0]), min(todos + [0])
    if maximo == minimo:
        maximo = minimo + 1
    izq, der, arriba, abajo = 44, 8, 10, 24
    w, h = ancho - izq - der, alto - arriba - abajo
    y = lambda v: arriba + (maximo - float(v)) / (maximo - minimo) * h  # noqa: E731
    paso = w / n
    grupo = paso * 0.78
    ancho_b = grupo / max(1, len(series))
    partes = [f'<svg viewBox="0 0 {ancho} {alto}" class="grafica" role="img" '
              f'aria-label="{escape(", ".join(s[0] for s in series) + (", " + linea[0] if linea else ""))}">']
    for k in range(5):  # guías
        v = minimo + (maximo - minimo) * k / 4
        partes.append(f'<line x1="{izq}" x2="{ancho - der}" y1="{y(v):.1f}" y2="{y(v):.1f}" class="g-guia"/>'
                      f'<text x="{izq - 4}" y="{y(v) + 3:.1f}" class="g-eje" text-anchor="end">{_corto(v)}</text>')
    partes.append(f'<line x1="{izq}" x2="{ancho - der}" y1="{y(0):.1f}" y2="{y(0):.1f}" class="g-cero"/>')
    for i, e in enumerate(etiquetas):
        x0 = izq + i * paso + (paso - grupo) / 2
        for j, (nombre, vs, color) in enumerate(series):
            v = float(vs[i])
            top, base = (y(v), y(0)) if v >= 0 else (y(0), y(v))
            partes.append(f'<rect x="{x0 + j * ancho_b:.1f}" y="{top:.1f}" width="{max(ancho_b - 1.5, 1):.1f}" height="{max(base - top, 0.5):.1f}" '
                          f'rx="2" style="fill:{COLORES.get(color, color)}"><title>{escape(e)} · {escape(nombre)}: S/ {v:,.2f}</title></rect>')
        partes.append(f'<text x="{izq + i * paso + paso / 2:.1f}" y="{alto - 6}" class="g-eje" text-anchor="middle">{escape(e)}</text>')
    if linea:
        nombre, vs, color = linea
        puntos = [(izq + i * paso + paso / 2, y(v)) for i, v in enumerate(vs)]
        partes.append(f'<polyline points="{" ".join(f"{a:.1f},{b:.1f}" for a, b in puntos)}" class="g-linea" style="stroke:{COLORES.get(color, color)}"/>')
        for (a, b), v, e in zip(puntos, vs, etiquetas):
            partes.append(f'<circle cx="{a:.1f}" cy="{b:.1f}" r="3.2" style="fill:{COLORES.get(color, color)}"><title>{escape(e)} · {escape(nombre)}: '
                          f'S/ {float(v):,.2f}</title></circle>')
    partes.append("</svg>")
    leyenda = [(nombre, color, "c") for nombre, _, color in series] + ([(linea[0], linea[2], "l")] if linea else [])
    partes.append('<div class="g-leyenda">' + "".join(
        f'<span><i class="{"g-l" if t == "l" else "g-c"}" style="background:{COLORES.get(c, c)}"></i>{escape(nm)}</span>' for nm, c, t in leyenda) + "</div>")
    return mark_safe("".join(partes))


def valores(filas, clave):
    return [f[clave] if f[clave] is not None else Decimal(0) for f in filas]
