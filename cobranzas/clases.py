"""Clases con cupo (función «clases»): cada clase se repite en sus días de la semana; el socio separa su lugar en la
clase de un día y se marca si asistió.

Con el control de ingreso encendido, marcar «Asistió» también anota su ingreso del día (así los planes por número de
clases se descuentan igual que en la puerta). Si no estaba al día, entra igual (ya está en la clase) y queda en la
bitácora, como en la puerta."""
from django.db import IntegrityError, transaction
from django.db.models import Count, Q
from django.utils import timezone

from .models import Clase, Inscripcion, LugarClase


class ClaseError(Exception):
    pass


def activas():
    from core.models import Ajustes

    return Ajustes.cargar().usa_clases


def del_dia(fecha):
    """Las clases activas que tocan ese día, con cuántos lugares separados y cuántos asistieron."""
    clases = (Clase.objects.filter(activa=True).select_related("instructor")
              .annotate(ocupados=Count("lugares", filter=Q(lugares__fecha=fecha)),
                        asistieron=Count("lugares", filter=Q(lugares__fecha=fecha, lugares__asistio=True)))
              .order_by("hora", "nombre"))
    return [c for c in clases if fecha.weekday() in (c.dias or [])]


def separar(clase, fecha, insc, usuario):
    hoy = timezone.localdate()
    with transaction.atomic():
        c = Clase.objects.select_for_update().get(pk=clase.pk)
        if not c.activa or fecha.weekday() not in (c.dias or []):
            raise ClaseError(f"{c.nombre} no tiene clase ese día.")
        if fecha < hoy:
            raise ClaseError("Esa clase ya pasó.")
        if insc.estado != Inscripcion.Estado.ACTIVA:
            raise ClaseError(f"{insc.quien} no tiene una inscripción activa.")
        ocupados = LugarClase.objects.filter(clase=c, fecha=fecha).count()
        if ocupados >= c.cupo:
            raise ClaseError(f"La clase está llena ({ocupados} de {c.cupo}).")
        try:
            with transaction.atomic():
                return LugarClase.objects.create(clase=c, fecha=fecha, inscripcion=insc, creado_por=usuario)
        except IntegrityError:
            raise ClaseError(f"{insc.quien} ya tiene su lugar en esta clase.")


def quitar(lugar):
    if lugar.asistio:
        raise ClaseError("Ya asistió: no se puede quitar.")
    lugar.delete()


def marcar(lugar, usuario, asistio=True):
    """Asistió (o no). Con el control de ingreso, la primera vez del día también anota su ingreso."""
    from core.models import Ajustes

    from .servicios import CobranzaError, registrar_ingreso

    with transaction.atomic():
        lugar = LugarClase.objects.select_for_update().select_related("clase", "inscripcion__plan", "inscripcion__cliente").get(pk=lugar.pk)
        if lugar.asistio == asistio:
            return lugar
        if asistio and lugar.fecha != timezone.localdate():
            raise ClaseError("La asistencia se marca el mismo día de la clase.")
        lugar.asistio = asistio
        lugar.save(update_fields=["asistio"])
        if asistio and Ajustes.cargar().usa_ingreso:
            try:
                registrar_ingreso(lugar.inscripcion, usuario, permitir=True, nota=f"Clase {lugar.clase}")
            except CobranzaError:
                pass  # ya entró hoy por la puerta
    return lugar
