"""Documentos en hoja A4 con una sola plantilla (templates/pdf/base.html): encabezado con logo, RUC y dirección del
negocio, y pie con quién lo generó, cuándo y el número de página.

Se ven como página lista para imprimir (o «Guardar como PDF» del navegador). Si el servidor tiene weasyprint instalado
(es opcional: no está en requirements.txt), ?pdf=1 descarga el PDF hecho en el servidor. Sin weasyprint, ?pdf=1 muestra
la página igual: nunca falla.
"""
from django.http import HttpResponse
from django.shortcuts import render
from django.template.loader import render_to_string
from django.utils import timezone
from django.utils.http import content_disposition_header


def pdf_disponible():
    try:
        import weasyprint  # noqa: F401
    except Exception:  # no instalado, o le faltan librerías del sistema
        return False
    return True


def documento(request, plantilla, contexto, nombre):
    """La página A4 del documento, o su PDF si se pide (?pdf=1) y se puede."""
    contexto = {**contexto, "generado": timezone.localtime(), "generado_por": request.user,
                "pdf_servidor": pdf_disponible(), "nombre_doc": nombre}
    if request.GET.get("pdf") == "1" and contexto["pdf_servidor"]:
        import weasyprint

        html = render_to_string(plantilla, {**contexto, "es_pdf": True, "logo_src": _logo_archivo()}, request=request)
        pdf = weasyprint.HTML(string=html, base_url=request.build_absolute_uri("/")).write_pdf()
        r = HttpResponse(pdf, content_type="application/pdf")
        r["Content-Disposition"] = content_disposition_header(False, f"{nombre}.pdf")
        return r
    return render(request, plantilla, contexto)


def _logo_archivo():
    """El logo desde el disco (file://): así el PDF no pide la imagen al mismo servidor que lo está generando."""
    from pathlib import Path

    from django.conf import settings

    from .models import Ajustes

    if not Ajustes.cargar().tiene_logo:
        return ""
    ruta = Path(settings.MEDIA_ROOT) / "negocio" / "logo.png"
    return ruta.resolve().as_uri() if ruta.exists() else ""
