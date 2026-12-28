"""Academia de talleres de ejemplo (python manage.py datos_demo --rubro ACA): música, danza, inglés y dibujo para niños
y jóvenes. Quien paga suele ser el papá o la mamá (el cliente) y quien va a clase es el alumno (su hijo); algunas familias
pagan por dos hermanos y algunos jóvenes pagan lo suyo. Matrícula más mensualidad, horarios con cupo y la asistencia de
las últimas dos semanas (el mismo control de ingreso del gimnasio, que aquí se llama Asistencia)."""
import random
from datetime import datetime, time, timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.utils import timezone

from clientes.models import Cliente

from .demo import APELLIDOS
from .models import Asistencia, Config, Inscripcion, Pago, Plan
from .servicios import cobrar, dar_baja, inscribir, sumar_meses

# nombre, precio, frecuencia, matrícula, descripción, peso (cuántos alumnos lo eligen)
PLANES = [
    ("Guitarra", "150", "MEN", "50", "Dos clases por semana de 1 hora; grupos de hasta 8", 18),
    ("Piano", "180", "MEN", "50", "Dos clases por semana de 1 hora; grupos de hasta 4", 9),
    ("Danza moderna", "120", "MEN", "40", "Martes y jueves; de 7 a 14 años", 15),
    ("Ballet infantil", "130", "MEN", "40", "Sábados por la mañana; de 4 a 9 años", 10),
    ("Inglés Kids", "140", "MEN", "60", "Lunes, miércoles y viernes; por niveles", 18),
    ("Dibujo y pintura", "110", "MEN", "40", "Sábados; los materiales se compran aparte", 10),
]
# horarios de cada taller: (plan, días, hora, duración, cupo, profesor)
HORARIOS = [
    ("Guitarra", [0, 2], time(16), 60, 8, "andres"), ("Guitarra", [1, 3], time(17), 60, 8, "andres"),
    ("Piano", [0, 2], time(18), 60, 4, "andres"), ("Piano", [1, 3], time(16), 60, 4, "andres"),
    ("Danza moderna", [1, 3], time(16), 60, 15, "camila"), ("Ballet infantil", [5], time(9), 60, 12, "camila"),
    ("Inglés Kids", [0, 2, 4], time(15), 60, 12, "sofia"), ("Inglés Kids", [0, 2, 4], time(17), 60, 12, "sofia"),
    ("Dibujo y pintura", [5], time(11), 90, 10, "luis"),
]
PROFESORES = {  # usuario: (nombre, color, sueldo)
    "andres": ("Andrés Molina", "#6f42c1", "1500"), "camila": ("Camila Vega", "#d63384", "1300"),
    "sofia": ("Sofía Ramos", "#0dcaf0", "1400"), "luis": ("Luis Herrera", "#fd7e14", "1100"),
}
PAPAS = ["Carlos", "Lucía", "Jorge", "María", "Luis", "Rosa", "Miguel", "Patricia", "José", "Carmen", "Ricardo", "Elena",
         "Fernando", "Silvia", "Raúl", "Gabriela", "Javier", "Mónica", "César", "Verónica", "Pedro", "Liliana", "Juan", "Roxana"]
HIJOS = ["Mateo", "Valentina", "Santiago", "Camila", "Thiago", "Luciana", "Gael", "Mía", "Adrián", "Isabella", "Fabricio",
         "Antonella", "Leonardo", "Ariana", "Joaquín", "Valeria", "Sebastián", "Renata", "Matías", "Zoe", "Dylan", "Kiara",
         "Bruno", "Nicole", "Gabriel", "Alessia", "Rodrigo", "Danna"]
JOVENES = ["Diego", "Andrea", "Kevin", "Fiorella", "Renzo", "Milagros", "Bruno", "Ximena", "Piero", "Mariana"]


def _familias(azar, n=64):
    """(papá o mamá, DNI, celular, [hijos]) — o (joven, DNI, celular, []) si paga lo suyo. Sin nombres repetidos."""
    vistos, out = set(), []
    while len(out) < n:
        ap1, ap2 = azar.choice(APELLIDOS), azar.choice(APELLIDOS)
        joven = azar.random() < .15
        nombre = f"{azar.choice(JOVENES if joven else PAPAS)} {ap1} {ap2}"
        if nombre in vistos:
            continue
        vistos.add(nombre)
        hijos = [] if joven else [f"{h} {ap1}" for h in azar.sample(HIJOS, 2 if azar.random() < .2 else 1)]
        out.append((nombre, f"4{azar.randint(1000000, 9999999)}", f"9{azar.randint(10000000, 99999999)}", hijos))
    return out


def cargar_academia():
    if Plan.objects.exists():
        return Plan.objects.count()
    azar = random.Random(21)
    User = get_user_model()
    cajero = User.objects.filter(username="cajero").first() or User.objects.filter(is_superuser=True).first()
    cfg = Config.cargar()
    cfg.dias_aviso, cfg.congelar_dias = 5, 0  # la academia no congela: si el alumno se ausenta un mes, se da de baja
    cfg.save()
    planes = {n: Plan.objects.create(nombre=n, precio=Decimal(p), frecuencia=f, matricula=Decimal(m), descripcion=d, orden=i * 10)
              for i, (n, p, f, m, d, _) in enumerate(PLANES)}
    nombres, pesos = list(planes), [x[-1] for x in PLANES]
    hoy, ahora = timezone.localdate(), timezone.now()
    metodos = ["EFE", "YAP", "YAP", "YAP", "PLI", "TRA", "TRA"]
    horas = {n: [(dias, hora) for pn, dias, hora, *_ in HORARIOS if pn == n] for n in planes}
    asistencias = []
    for k, (nombre, dni, cel, hijos) in enumerate(_familias(azar)):
        cliente, _ = Cliente.objects.get_or_create(tipo_documento="DNI", numero_documento=dni, defaults={"nombre": nombre, "telefono": cel})
        for j, alumno in enumerate(hijos or [""]):
            plan = planes[azar.choices(nombres, weights=pesos)[0]]
            if alumno == "" and plan.nombre in ("Ballet infantil", "Inglés Kids"):  # los jóvenes van a música o dibujo
                plan = planes[azar.choice(["Guitarra", "Piano", "Dibujo y pintura"])]
            inicio = sumar_meses(hoy, -azar.randint(0, 10), hoy.day) - timedelta(days=azar.randint(0, 25))
            if k in (4, 13) and j == 0:  # a estos les vence en dos días (para ver «Vencen pronto»)
                inicio = sumar_meses(hoy, -2, hoy.day) + timedelta(days=2)
            debe = azar.choices([0, 1, 2], weights=[90, 8, 2])[0]
            insc = inscribir(cliente, plan, cajero, inicio=inicio, alumno=alumno)
            if j == 0:
                Cliente.objects.filter(pk=cliente.pk).update(creado=timezone.make_aware(datetime.combine(min(inicio, hoy), time(9))))
            vencidas = list(insc.cuotas.filter(vence__lte=hoy).order_by("vence", "numero"))
            for c in vencidas[:max(0, len(vencidas) - debe)]:
                p = cobrar(cliente, [c.pk], c.total, azar.choice(metodos), cajero)
                cuando = timezone.make_aware(datetime.combine(c.vence + timedelta(days=azar.randint(0, 4)), time(azar.randint(15, 19), azar.randint(0, 59))))
                if cuando.date() < hoy:  # los pagos de días pasados no van a la caja de hoy
                    Pago.objects.filter(pk=p.pk).update(fecha=cuando, sesion_caja=None)
                elif cuando > ahora:
                    Pago.objects.filter(pk=p.pk).update(fecha=ahora - timedelta(minutes=azar.randint(5, 90)))
            if k % 19 == 6 and inicio < hoy - timedelta(days=60):  # algunos dejaron el taller
                dar_baja(insc, cajero, azar.choice(["Cambio de horario del colegio", "Se mudaron", "Prefiere otro taller"]))
                continue
            # su asistencia de las últimas dos semanas, en los días y la hora de su horario (casi siempre viene)
            dias, hora = azar.choice(horas[plan.nombre])
            for d in range(14, -1, -1):
                dia = hoy - timedelta(days=d)
                if dia < inicio or dia.weekday() not in dias or azar.random() < (.35 if debe else .1):
                    continue
                cuando = timezone.make_aware(datetime.combine(dia, hora)) - timedelta(minutes=azar.randint(0, 12))
                if cuando < ahora:
                    asistencias.append(Asistencia(inscripcion=insc, usuario=cajero, fecha=cuando))
    Asistencia.objects.bulk_create(asistencias)
    # promoción para hermanos y nuevos: matrícula y primer mes a mitad de precio en Danza moderna, hasta fin del mes que viene
    fin = (hoy.replace(day=1) + timedelta(days=62)).replace(day=1) - timedelta(days=1)
    Plan.objects.filter(pk=planes["Danza moderna"].pk).update(promo_pct=50, promo_meses=1, promo_desde=hoy - timedelta(days=7), promo_hasta=fin)
    # el taller de verano: pago único por dos meses
    Plan.objects.create(nombre="Vacaciones útiles (enero y febrero)", precio=Decimal("350"), frecuencia="UNI", duracion_dias=60,
                        descripcion="De lunes a viernes por las mañanas: música, danza y arte", orden=100)
    return Plan.objects.count()


def _profesores():
    from personal.models import Persona

    out = {}
    for i, (clave, (nombre, color, sueldo)) in enumerate(PROFESORES.items()):
        out[clave], _ = Persona.objects.get_or_create(nombre=nombre, defaults={"color": color, "orden": 5 + i, "atiende_citas": False,
                                                                             "sueldo": Decimal(sueldo)})
    return out


def cargar_clases_academia():
    """Los horarios de cada taller con su profesor y cupo, y los lugares de hoy: separa a sus alumnos en su horario."""
    from .clases import marcar, separar
    from .models import Clase

    if Clase.objects.exists():
        return
    User = get_user_model()
    quien = User.objects.filter(username="cajero").first() or User.objects.filter(is_superuser=True).first()
    profes = _profesores()
    hoy = timezone.localdate()
    ahora = timezone.localtime().time()
    azar = random.Random(13)
    for plan, dias, hora, duracion, cupo, profe in HORARIOS:
        c = Clase.objects.create(nombre=plan, dias=dias, hora=hora, duracion=duracion, cupo=cupo, instructor=profes[profe])
        if hoy.weekday() not in dias:
            continue
        alumnos = list(Inscripcion.objects.filter(estado=Inscripcion.Estado.ACTIVA, plan__nombre=plan).order_by("pk"))
        for i, insc in enumerate(azar.sample(alumnos, k=min(len(alumnos), cupo - azar.randint(0, 2)))):
            try:
                lugar = separar(c, hoy, insc, quien)
                if hora < ahora and i % 7:  # la clase ya empezó: casi todos vinieron
                    marcar(lugar, quien)
            except Exception:  # sin cupo, ya vino hoy o no puede: sigue con el siguiente
                pass


def cargar_roles_academia():
    """Roles de una academia: Recepción (lo de Cajero, sin fiar) y Profesor (sus clases y la asistencia; no cobra).
    El profesor Andrés Molina entra con su usuario."""
    from django.contrib.auth.models import Group

    from core.management.commands.datos_demo import CLAVE
    from core.models import PermisosRol
    from personal.models import Persona

    cajero_rol = PermisosRol.objects.filter(grupo__name="Cajero").first()
    base = [p for p in (cajero_rol.permisos if cajero_rol else []) if p not in ("clientes.fiar", "clientes.cobrar")]
    roles = {}
    for nombre, descripcion, permisos in (
            ("Recepción", "Matricula, cobra mensualidades, marca la asistencia y vende materiales.", base),
            ("Profesor", "Ve sus clases del día y marca la asistencia. No cobra.", ["cobranzas.ingreso"])):
        g, _ = Group.objects.get_or_create(name=nombre)
        PermisosRol.objects.update_or_create(grupo=g, defaults={"descripcion": descripcion, "permisos": permisos})
        roles[nombre] = g
    User = get_user_model()
    u, _ = User.objects.get_or_create(username="profesor", defaults={"first_name": "Andrés", "last_name": "Molina Paredes"})
    u.set_password(CLAVE)
    u.save()
    u.groups.add(roles["Profesor"])
    Persona.objects.filter(nombre="Andrés Molina", usuario__isnull=True).update(usuario=u)
