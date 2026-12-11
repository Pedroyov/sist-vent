"""Ficha clínica (función «ficha»): alergias, antecedentes y una nota por atención. Solo con el permiso `clientes.ficha`.

Lo fijo se puede corregir (queda en la bitácora); las notas no se cambian ni se borran."""
from django.db import transaction

from .models import FichaClinica, NotaClinica


class FichaError(Exception):
    pass


def _texto(valor, largo):
    return "\n".join(" ".join(l.split()) for l in str(valor or "").strip().splitlines())[:largo]


def de(cliente):
    """La ficha del cliente (sin crearla) o None."""
    return FichaClinica.objects.filter(cliente=cliente).first()


def guardar_datos(cliente, usuario, alergias, antecedentes):
    from core.bitacora import anotar

    alergias, antecedentes = _texto(alergias, 500), _texto(antecedentes, 1500)
    with transaction.atomic():
        f, _ = FichaClinica.objects.select_for_update().get_or_create(cliente=cliente)
        antes = {"alergias": f.alergias, "antecedentes": f.antecedentes}
        if antes == {"alergias": alergias, "antecedentes": antecedentes}:
            return f
        f.alergias, f.antecedentes, f.actualizada_por = alergias, antecedentes, usuario
        f.save()
        anotar("cliente.ficha", f"Ficha clínica de {cliente.nombre} actualizada", objeto=cliente, usuario=usuario,
               antes=antes, despues={"alergias": alergias, "antecedentes": antecedentes})
    return f


def anotar_atencion(cliente, usuario, texto):
    texto = _texto(texto, 2000)
    if not texto:
        raise FichaError("Escribe la nota.")
    return NotaClinica.objects.create(cliente=cliente, usuario=usuario, texto=texto)
