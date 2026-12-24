"""Gimnasio de ejemplo (python manage.py datos_demo --rubro ACA): planes, unos 100 socios con sus pagos, ingresos de las
últimas dos semanas y clases grupales con sus instructores."""
import random
from datetime import datetime, time, timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.utils import timezone

from clientes.models import Cliente

from .models import Asistencia, Config, Cuota, Inscripcion, Pago, Plan
from .servicios import cobrar, dar_baja, inscribir, sumar_meses

PLANES = [
    # nombre, precio, frecuencia, duración (días), clases, descripción, peso (cuántos socios lo eligen)
    ("Mensual libre", "100", "MEN", 0, 0, "Lunes a sábado, de 6 a. m. a 10 p. m.; incluye clases grupales", 58),
    ("Estudiante", "80", "MEN", 0, 0, "Con carné universitario o de instituto; de 6 a. m. a 4 p. m.", 12),
    ("Trimestral", "270", "TRI", 0, 0, "Tres meses libres (S/ 90 al mes)", 14),
    ("Anual", "900", "ANU", 0, 0, "Doce meses libres (S/ 75 al mes); 30 días para congelar", 6),
    ("Paquete 12 clases", "120", "UNI", 30, 12, "Spinning, funcional o baile; vale 30 días", 10),
]

NOMBRES = ["Carlos", "Lucía", "Jorge", "María", "Diego", "Valeria", "Luis", "Camila", "José", "Andrea", "Miguel", "Daniela",
           "Kevin", "Fiorella", "Renzo", "Milagros", "Bruno", "Ximena", "Óscar", "Paola", "Sebastián", "Gianella", "Martín",
           "Stephanie", "Alonso", "Katherine", "Rodrigo", "Melissa", "Christian", "Nicole", "Franco", "Alessandra", "Piero",
           "Mariana", "Eduardo", "Rocío", "Gonzalo", "Karla", "Joaquín", "Ana Lucía"]
APELLIDOS = ["Quispe", "Flores", "Rojas", "Sánchez", "Díaz", "Torres", "Ramírez", "Vargas", "Castillo", "Mendoza", "Chávez",
             "Gutiérrez", "Espinoza", "Huamán", "Salazar", "Paredes", "Medina", "Vega", "Ríos", "Cárdenas", "Ortiz", "Navarro",
             "Aguilar", "Silva", "Campos", "Herrera", "Peña", "Zevallos", "Palacios", "Benites"]


def _socios(azar, n=100):
    """Nombres, DNI y celular de ejemplo, sin repetir."""
    vistos, out = set(), []
    while len(out) < n:
        nombre = f"{azar.choice(NOMBRES)} {azar.choice(APELLIDOS)} {azar.choice(APELLIDOS)}"
        if nombre in vistos:
            continue
        vistos.add(nombre)
        out.append((nombre, f"7{azar.randint(1000000, 9999999)}", f"9{azar.randint(10000000, 99999999)}" if azar.random() < .93 else ""))
    return out


def _hora_de_ir(azar):
    """La mayoría va temprano o después del trabajo."""
    franja = azar.choices([(6, 9), (9, 12), (12, 17), (18, 21)], weights=[38, 12, 10, 40])[0]
    return time(azar.randint(franja[0], franja[1] - 1), azar.randint(0, 59))


def cargar_cobranzas():
    if Plan.objects.exists():
        return Plan.objects.count()
    azar = random.Random(7)
    User = get_user_model()
    cajero = User.objects.filter(username="cajero").first() or User.objects.filter(is_superuser=True).first()
    cfg = Config.cargar()
    cfg.dias_aviso, cfg.congelar_dias = 5, 30
    cfg.save()
    planes = [Plan.objects.create(nombre=n, precio=Decimal(p), frecuencia=f, duracion_dias=dur, clases=cl, descripcion=d, orden=i * 10)
              for i, (n, p, f, dur, cl, d, _) in enumerate(PLANES)]
    pesos = [x[-1] for x in PLANES]
    hoy = timezone.localdate()
    ahora = timezone.now()
    metodos = ["EFE", "EFE", "YAP", "YAP", "YAP", "PLI", "TAR", "TRA"]
    asistencias = []
    for k, (nombre, dni, cel) in enumerate(_socios(azar)):
        cliente, _ = Cliente.objects.get_or_create(tipo_documento="DNI", numero_documento=dni, defaults={"nombre": nombre, "telefono": cel})
        plan = azar.choices(planes, weights=pesos)[0]
        if plan.frecuencia == "UNI":
            inicio = hoy - timedelta(days=azar.randint(0, 25))
        elif plan.frecuencia == "ANU":
            inicio = hoy - timedelta(days=azar.randint(10, 300))
        elif plan.frecuencia == "TRI":
            inicio = sumar_meses(hoy, -azar.choice([0, 1, 2, 3, 4, 5]), hoy.day) - timedelta(days=azar.randint(0, 20))
        else:
            inicio = sumar_meses(hoy, -azar.randint(0, 14), hoy.day) - timedelta(days=azar.randint(0, 27))
        if k in (3, 11):  # a estos les vence en dos días (para ver «Vencen pronto»)
            plan, inicio = planes[0], sumar_meses(hoy, -2, hoy.day) + timedelta(days=2)
        debe = azar.choices([0, 1, 2], weights=[86, 11, 3])[0] if plan.frecuencia in ("MEN", "TRI") else 0
        dejo = k in (19, 42, 67)  # dejaron de venir hace más de un mes sin avisar (para ver «Ya no vienen»)
        if dejo:
            plan, inicio, debe = planes[0], sumar_meses(hoy, -6, hoy.day) - timedelta(days=k % 20), 2
        insc = inscribir(cliente, plan, cajero, inicio=inicio)
        Cliente.objects.filter(pk=cliente.pk).update(creado=timezone.make_aware(datetime.combine(min(inicio, hoy), time(9))))  # «Cliente desde»
        vencidas = list(insc.cuotas.filter(vence__lte=hoy).order_by("vence", "numero"))
        a_pagar = vencidas[:max(0, len(vencidas) - debe)]
        for c in a_pagar:
            p = cobrar(cliente, [c.pk], c.total, azar.choice(metodos), cajero)
            cuando = timezone.make_aware(datetime.combine(c.vence + timedelta(days=azar.randint(0, 3)), _hora_de_ir(azar)))
            if cuando.date() < hoy:  # los pagos de días pasados no van a la caja de hoy
                Pago.objects.filter(pk=p.pk).update(fecha=cuando, sesion_caja=None)
            elif cuando > ahora:
                Pago.objects.filter(pk=p.pk).update(fecha=ahora - timedelta(minutes=azar.randint(5, 90)))
        if debe == 1 and len(vencidas) > len(a_pagar) and azar.random() < .4:  # uno dejó una parte a cuenta
            cobrar(cliente, [vencidas[len(a_pagar)].pk], Decimal("50"), "YAP", cajero, nota="A cuenta")
        if dejo:  # la última vez que entró fue antes de que venciera lo que no pagó
            dia = vencidas[len(a_pagar)].vence - timedelta(days=azar.randint(2, 8))
            asistencias.append(Asistencia(inscripcion=insc, usuario=cajero, fecha=timezone.make_aware(datetime.combine(dia, _hora_de_ir(azar)))))
            continue
        if k % 23 == 7 and inicio < hoy - timedelta(days=60):  # algunos dejaron de venir
            dar_baja(insc, cajero, azar.choice(["Se mudó de distrito", "Por trabajo", "Lesión en la rodilla"]))
            continue
        # sus ingresos de las últimas dos semanas (la mayoría va 3 o 4 veces por semana; los que deben, menos)
        veces = azar.choice([2, 3, 3, 4, 4, 5]) if not debe else 1
        hora = _hora_de_ir(azar)
        for d in range(14, -1, -1):
            dia = hoy - timedelta(days=d)
            if dia < inicio or dia.weekday() == 6 or azar.random() > veces / 6:
                continue
            cuando = timezone.make_aware(datetime.combine(dia, hora)) + timedelta(minutes=azar.randint(-25, 25))
            if cuando >= ahora:
                continue
            asistencias.append(Asistencia(inscripcion=insc, usuario=cajero, fecha=cuando, con_permiso=bool(debe and d < 3),
                                          nota="Paga a la salida" if debe and d < 3 else ""))
    Asistencia.objects.bulk_create(asistencias)
    # promoción para nuevos (después de inscribir a los de ejemplo, que ya eran socios): primer mes a mitad de precio
    fin = (hoy.replace(day=1) + timedelta(days=62)).replace(day=1) - timedelta(days=1)  # hasta fin del mes que viene
    Plan.objects.filter(pk=planes[0].pk).update(promo_pct=50, promo_meses=1, promo_desde=hoy - timedelta(days=7), promo_hasta=fin)
    return Plan.objects.count()


def cargar_roles():
    """Roles propios de un gimnasio: Recepción (lo de Cajero, sin fiar) e Instructor (las clases y el ingreso).
    Fiorella atiende la recepción con su usuario (el cajero sigue cobrando en caja) y Kevin Rojas entra como instructor."""
    from django.contrib.auth.models import Group

    from core.management.commands.datos_demo import CLAVE
    from core.models import PermisosRol
    from personal.models import Persona

    cajero_rol = PermisosRol.objects.filter(grupo__name="Cajero").first()
    base = [p for p in (cajero_rol.permisos if cajero_rol else []) if p not in ("clientes.fiar", "clientes.cobrar")]
    roles = {}
    for nombre, descripcion, permisos in (
            ("Recepción", "Atiende la puerta, inscribe, cobra mensualidades y vende en el mostrador.", base),
            ("Instructor", "Ve las clases del día, separa cupos y marca la asistencia. No cobra.", ["cobranzas.ingreso"])):
        g, _ = Group.objects.get_or_create(name=nombre)
        PermisosRol.objects.update_or_create(grupo=g, defaults={"descripcion": descripcion, "permisos": permisos})
        roles[nombre] = g
    User = get_user_model()
    r, _ = User.objects.get_or_create(username="recepcion", defaults={"first_name": "Fiorella", "last_name": "Campos Ríos"})
    r.set_password(CLAVE)
    r.save()
    r.groups.add(roles["Recepción"])
    Persona.objects.get_or_create(usuario=r, defaults={"nombre": "Fiorella Campos", "color": "#20c997", "orden": 21, "atiende_citas": False,
                                                       "sueldo": Decimal("1100")})
    u, _ = User.objects.get_or_create(username="instructor", defaults={"first_name": "Kevin", "last_name": "Rojas Medina"})
    u.set_password(CLAVE)
    u.save()
    u.groups.add(roles["Instructor"])
    Persona.objects.filter(nombre="Kevin Rojas", usuario__isnull=True).update(usuario=u)


def cargar_clases():
    """Clases grupales con su horario, instructores y lugares separados hoy."""
    from personal.models import Persona

    from .clases import marcar, separar
    from .models import Clase

    if Clase.objects.exists():
        return
    User = get_user_model()
    quien = User.objects.filter(username="cajero").first() or User.objects.filter(is_superuser=True).first()
    hoy = timezone.localdate()
    kevin, _ = Persona.objects.get_or_create(nombre="Kevin Rojas", defaults={"color": "#fd7e14", "orden": 5, "atiende_citas": False,
                                                                           "sueldo": Decimal("1100")})
    daniela, _ = Persona.objects.get_or_create(nombre="Daniela Soto", defaults={"color": "#d63384", "orden": 6, "atiende_citas": False,
                                                                              "sueldo": Decimal("1100")})
    lmv, mj = [0, 2, 4], [1, 3]
    clases = [
        Clase.objects.create(nombre="Spinning", dias=lmv, hora=time(7), duracion=45, cupo=14, instructor=kevin),
        Clase.objects.create(nombre="Spinning", dias=lmv, hora=time(19), duracion=45, cupo=14, instructor=kevin),
        Clase.objects.create(nombre="Funcional", dias=mj, hora=time(7), duracion=50, cupo=16, instructor=daniela),
        Clase.objects.create(nombre="Funcional", dias=mj + [5], hora=time(20), duracion=50, cupo=16, instructor=kevin),
        Clase.objects.create(nombre="Baile fitness", dias=lmv, hora=time(20), duracion=60, cupo=20, instructor=daniela),
        Clase.objects.create(nombre="Entrenamiento HIIT", dias=mj, hora=time(19), duracion=40, cupo=12, instructor=kevin),
        Clase.objects.create(nombre="Yoga", dias=[5], hora=time(9), duracion=60, cupo=12, instructor=daniela),
    ]
    activas = list(Inscripcion.objects.filter(estado=Inscripcion.Estado.ACTIVA).order_by("pk"))
    azar = random.Random(11)
    ahora = timezone.localtime().time()
    for c in clases:
        if hoy.weekday() not in c.dias:
            continue
        for i, insc in enumerate(azar.sample(activas, k=min(len(activas), c.cupo - azar.randint(1, 5)))):
            try:
                lugar = separar(c, hoy, insc, quien)
                if c.hora < ahora and i % 6:  # la de la mañana ya pasó: casi todos vinieron
                    marcar(lugar, quien)
                    llego = timezone.make_aware(datetime.combine(hoy, c.hora)) - timedelta(minutes=azar.randint(2, 15))
                    Asistencia.objects.filter(inscripcion=insc, fecha__gte=timezone.now() - timedelta(minutes=5)).update(fecha=llego)
            except Exception:  # sin cupo, ya entró hoy o no puede: sigue con el siguiente
                pass
