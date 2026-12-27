"""Utilidades para los Excel que genera el sistema."""
from decimal import Decimal
from io import BytesIO

PELIGROSOS = ("=", "+", "-", "@", "\t", "\r")


def como_texto(celda):
    """Evita la 'inyección de fórmulas': un nombre escrito como =HIPERVINCULO(...) se guarda como texto."""
    if celda.data_type == "f" or (isinstance(celda.value, str) and celda.value.startswith(PELIGROSOS)):
        celda.data_type = "s"


def a_bytes(wb):
    """Guarda el libro sin fórmulas: todo lo que genera el sistema son datos, nunca fórmulas."""
    for ws in wb.worksheets:
        for fila in ws.iter_rows():
            for celda in fila:
                if celda.data_type == "f":
                    celda.data_type = "s"
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def libro(hojas):
    """Bytes de un .xlsx escrito POR PARTES (modo «solo escritura» de openpyxl): las filas se van guardando en disco y no se
    juntan en memoria. Con un año de ventas de una bodega (55 000) el armado completo en memoria tumbaba la app de 512 MB.
    hojas = [(título, encabezados, filas)]; `filas` puede ser un generador. Encabezados en negrita, primera fila fija,
    anchos según las primeras 500 filas, y ningún texto se guarda como fórmula."""
    from itertools import chain, islice

    from openpyxl import Workbook
    from openpyxl.cell import WriteOnlyCell
    from openpyxl.styles import Font
    from openpyxl.utils import get_column_letter

    wb = Workbook(write_only=True)
    negrita = Font(bold=True)

    def celda(ws, v):
        if isinstance(v, Decimal):
            return float(v)
        if isinstance(v, str) and v.startswith(PELIGROSOS):  # «=HIPERVINCULO(…)» escrito por alguien: queda como texto
            c = WriteOnlyCell(ws, value=v)
            c.data_type = "s"
            return c
        return v

    for titulo, encabezados, filas in hojas:
        ws = wb.create_sheet(str(titulo)[:31])
        filas = iter(filas)
        muestra = list(islice(filas, 500))
        anchos = [len(str(e)) for e in encabezados]
        for fila in muestra:
            for i, v in enumerate(list(fila)[:len(anchos)]):
                anchos[i] = max(anchos[i], min(len(str(v if v is not None else "")), 50))
        for i, ancho in enumerate(anchos, start=1):  # en este modo, los anchos van antes que las filas
            ws.column_dimensions[get_column_letter(i)].width = ancho + 2
        ws.freeze_panes = "A2"
        cabecera = []
        for e in encabezados:
            c = WriteOnlyCell(ws, value=str(e))
            c.font = negrita
            cabecera.append(c)
        ws.append(cabecera)
        for fila in chain(muestra, filas):
            ws.append([celda(ws, v) for v in fila])
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def respuesta(nombre, contenido):
    """La descarga «nombre_AAAAMMDD.xlsx»."""
    from django.http import HttpResponse
    from django.utils import timezone
    from django.utils.http import content_disposition_header

    resp = HttpResponse(contenido, content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    resp["Content-Disposition"] = content_disposition_header(True, f"{nombre}_{timezone.localdate():%Y%m%d}.xlsx")
    return resp


def descargar(nombre, hojas):
    """Un Excel listo para bajar. hojas = [(título, encabezados, filas)]; el archivo sale como «nombre_AAAAMMDD.xlsx».
    Se usa en todas las pantallas con botón Excel (ver `libro`)."""
    return respuesta(nombre, libro(hojas))
