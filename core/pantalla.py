"""Pantalla de trabajo: donde pasa el día cada persona según el negocio y lo que puede hacer.

El cajero o la recepción empiezan ahí (la casita del Inicio los lleva) y vuelven ahí al terminar un cobro (el ticket
muestra «Volver a …»). El dueño (quien ve reportes o configura el negocio) se queda con el Inicio de los números.
La cocina y el repartidor ya iban directo a su pantalla: es la misma idea para todos.
"""
from django.urls import reverse

from .models import Ajustes, Rubro
from .permisos import puede


def pantalla_trabajo(user):
    """(url, texto, ícono) de su pantalla de trabajo, o None si su lugar es el Inicio."""
    if not user.is_authenticated or user.is_superuser or puede(user, "reportes.ver", "config.negocio"):
        return None
    a = Ajustes.cargar()
    rubro = a.rubro
    if rubro == Rubro.PELUQUERIA:
        if puede(user, "citas.gestionar"):
            return reverse("citas:ahora"), "Ahora", "bi-people-fill"
        if puede(user, "citas.mi_agenda"):
            return reverse("citas:mi_agenda"), "Mi agenda", "bi-person-badge"
    if rubro in (Rubro.GIMNASIO, Rubro.ACADEMIA) and puede(user, "cobranzas.ingreso"):
        from .glosario import palabras

        # gimnasio: «Ingreso de socios» (la puerta); academia: «Asistencia» (la misma pantalla)
        ingreso = (reverse("cobranzas:ingreso"), palabras(a)["ingreso"], "bi-door-open" if rubro == Rubro.GIMNASIO else "bi-person-check")
        if a.usa_ingreso and puede(user, "cobranzas.inscribir", "cobranzas.cobrar", "ventas.vender"):
            return ingreso
        if a.usa_clases:
            return reverse("cobranzas:clases"), "Clases", "bi-people-fill"
        if a.usa_ingreso:
            return ingreso
    if rubro == Rubro.RESTAURANTE and puede(user, "mesas.atender", "mesas.cobrar"):
        return reverse("mesas:mapa"), "Mesas", "bi-grid-3x3-gap"
    if rubro == Rubro.TALLER and puede(user, "ordenes.ver"):
        return reverse("encargos:lista", args=["ordenes"]), "Órdenes", "bi-tools"
    if puede(user, "ventas.vender"):
        return reverse("ventas:pos"), "Vender", "bi-cart-plus"
    return None
