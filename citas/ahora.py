"""Pantalla «Ahora» (barbería, peluquería, spa): quién está libre, a quién se atiende y quién espera.

En estos negocios casi todos llegan sin cita: la pantalla muestra una tarjeta por cada persona que trabaja hoy, libre
(primero la que lleva más rato libre, como sugerencia), con una cita por empezar, atendiendo o fuera de su horario; y la
lista de espera en orden de llegada. «Atender aquí» empieza en un toque (la persona queda ocupada hasta «Terminar»).
"""
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from personal.models import Persona

from .models import Cita, Espera
from .servicios import CitaError, Dia, _limpio, _minuto, a_hora, en_atencion_ahora, m, registrar_servicios

AVISO_CITA = 20  # minutos: si tiene cita dentro de este rato, avisar antes de atender a otro


def en_espera():
    return list(Espera.objects.filter(atendido__isnull=True, se_fue=False).select_related("profesional"))


def tablero(ahora=None):
    ahora = timezone.localtime(ahora or timezone.now())
    hoy, ya = ahora.date(), _minuto(ahora)
    dia = Dia(hoy)
    atendiendo = en_atencion_ahora()
    espera = en_espera()
    citas = list(Cita.objects.filter(fecha=hoy, estado__in=Cita.OCUPAN).order_by("inicio"))
    tarjetas = []
    for p in Persona.objects.filter(activo=True, atiende_citas=True).order_by("orden", "nombre"):
        jornada = dia.jornada(p)
        if not jornada and not dia.ausencia(p) and p.pk not in dia.horarios:
            continue  # no trabaja hoy
        t = {"p": p, "atiende": [g for g in atendiendo if any(c.profesional_id == p.pk for c in g["citas"])]}
        suyas = [c for c in citas if c.profesional_id == p.pk]
        pendientes = [c for c in suyas if c.estado in Cita.ACTIVAS and m(c.fin) > ya]
        t["proxima"] = pendientes[0] if pendientes else None
        trabajando = any(a <= ya < b for a, b in jornada)
        if t["atiende"]:
            t["estado"], t["orden"] = "atiende", (2, min(m(g["desde"]) for g in t["atiende"]))
        elif t["proxima"] and m(t["proxima"].inicio) <= ya:
            t["estado"], t["orden"] = "cita", (1, m(t["proxima"].inicio))  # su cita ya debió empezar: atenderla
        elif trabajando:
            hechas = [m(c.fin) for c in suyas if c.estado == Cita.Estado.ATENDIDA and m(c.fin) <= ya]
            desde = max([a for a, b in jornada if a <= ya] + hechas)
            t["libre_desde"] = a_hora(desde)
            t["estado"], t["orden"] = "libre", (0, desde)
            t["aviso"] = t["proxima"] and m(t["proxima"].inicio) - ya <= AVISO_CITA
        else:
            t["estado"], t["orden"] = "fuera", (3, 0)
            aus = dia.ausencia(p)
            despues = [a for a, b in jornada if a > ya]
            if aus:
                t["motivo"] = f"Hoy no viene{': ' + aus.motivo if aus.motivo else ''}"
            elif despues:
                t["motivo"] = f"{'Vuelve' if any(b <= ya for a, b in jornada) else 'Entra'} a las {a_hora(despues[0]):%H:%M}"
            else:
                t["motivo"] = "Ya terminó su horario"
        tarjetas.append(t)
    tarjetas.sort(key=lambda t: t["orden"])
    libres = [t for t in tarjetas if t["estado"] == "libre"]
    # a quién le toca cada libre: primero quien lo pidió a él; si no, el primero que llegó «con el primero libre»
    tomados = set()
    for t in libres:
        t["siguiente"] = next((e for e in espera if e.profesional_id == t["p"].pk and e.pk not in tomados), None) \
            or next((e for e in espera if e.profesional_id is None and e.pk not in tomados), None)
        if t["siguiente"]:
            tomados.add(t["siguiente"].pk)
    for e in espera:  # cuánto espera y con quién podría entrar ya
        e.minutos = int((ahora - timezone.localtime(e.creado)).total_seconds() // 60)
        e.puede_con = [t["p"] for t in libres if e.profesional_id in (None, t["p"].pk)]
    from .servicios import por_cobrar

    # lo ya terminado que falta cobrar (aunque lo haya terminado el barbero desde su celular): arriba, para cobrarlo en un toque
    return {"tarjetas": tarjetas, "espera": espera, "libres": len(libres), "hora": ahora, "por_cobrar": por_cobrar(),
            "ocupados": sum(1 for t in tarjetas if t["estado"] in ("atiende", "cita"))}


def anotar(usuario, nombre, telefono="", profesional=None):
    nombre = _limpio(nombre, 60)
    if not nombre:
        raise CitaError("Escribe el nombre de quien espera.")
    return Espera.objects.create(nombre=nombre, telefono="".join(ch for ch in str(telefono or "") if ch.isdigit())[:20],
                                 profesional=profesional, usuario=usuario)


def atender_aqui(usuario, profesional, espera=None):
    """Empieza a atender ya con esa persona (el cliente de la espera o uno nuevo). Los servicios se marcan al terminar."""
    with transaction.atomic():
        # doble toque o dos pantallas: si ya está atendiendo, no se le abre otra atención «sin cita»
        Persona.objects.select_for_update().filter(pk=profesional.pk).first()
        ocupado = Cita.objects.filter(profesional=profesional, estado=Cita.Estado.EN_ATENCION, fecha=timezone.localdate()).first()
        if ocupado is not None:
            raise CitaError(f"{profesional.nombre} ya está atendiendo a {ocupado.nombre}. Termina esa atención o anótalo en la espera.")
        aus = Dia(timezone.localdate()).ausencia(profesional)
        if aus is not None:
            raise CitaError(f"{profesional.nombre} no está hoy ({aus.motivo or 'ausencia'}). Atiéndelo con otra persona o anótalo en la espera.")
        if espera is not None:
            espera = Espera.objects.select_for_update().get(pk=espera.pk)
            if espera.atendido or espera.se_fue:
                raise CitaError(f"{espera.nombre} ya no está en la espera.")
        creadas = registrar_servicios(usuario, profesional, [], nombre=espera.nombre if espera else "",
                                      telefono=espera.telefono if espera else "", empezar=True)
        if espera is not None:
            espera.atendido, espera.cita = timezone.now(), creadas[0]
            espera.save(update_fields=["atendido", "cita"])
    return creadas[0]


def quitar(espera):
    espera.se_fue = True
    espera.save(update_fields=["se_fue"])


def limpiar_viejas(horas=12):
    """Lo que quedó en la espera de otro día no se arrastra."""
    Espera.objects.filter(atendido__isnull=True, se_fue=False, creado__lt=timezone.now() - timedelta(hours=horas)).update(se_fue=True)
