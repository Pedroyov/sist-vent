"""Personal de ejemplo (python manage.py datos_demo). En peluquería lo crea citas/demo.py con sus horarios."""
from django.contrib.auth import get_user_model

from core.models import Rubro

from .models import Persona


def _usuario_repartidor(nombre, apellido):
    """El usuario de prueba «repartidor» (rol Repartidor): ve solo sus entregas."""
    from django.contrib.auth.models import Group

    from core.permisos import REPARTIDOR

    User = get_user_model()
    u, nuevo = User.objects.get_or_create(username="repartidor", defaults={"first_name": nombre, "last_name": apellido})
    if nuevo:
        u.set_password("demo1234")
        u.save()
    grupo = Group.objects.filter(name=REPARTIDOR).first()
    if grupo:
        u.groups.add(grupo)
    return u


def cargar_personal(rubro):
    from decimal import Decimal

    User = get_user_model()
    u = {x.username: x for x in User.objects.filter(username__in=["vendedor", "mozo", "cajero", "tecnico"])}
    if "cajero" in u:  # quien cobra también es personal del negocio y cobra sueldo (la gerente es la dueña)
        Persona.objects.get_or_create(usuario=u["cajero"], defaults={"nombre": "Luis Ramos", "color": "#6c757d", "orden": 20,
                                                                     "atiende_citas": False, "sueldo": Decimal("1200")})
    if rubro == Rubro.RESTAURANTE:
        for i, (nombre, usuario, color) in enumerate((("Ana", "vendedor", "#d63384"), ("Jorge", "mozo", "#0d6efd"))):
            if usuario in u:
                Persona.objects.get_or_create(usuario=u[usuario], defaults={"nombre": nombre, "color": color, "orden": i, "atiende_citas": False,
                                                                            "sueldo": Decimal("1100")})
        carlos = _usuario_repartidor("Carlos", "Rojas")
        for nombre, color in (("Carlos (moto)", "#fd7e14"), ("Jhon (bici)", "#198754")):
            Persona.objects.get_or_create(nombre=nombre, defaults={"color": color, "reparte": True, "atiende_citas": False, "orden": 9,
                                                                   "usuario": carlos if nombre.startswith("Carlos") else None})
    elif rubro == Rubro.TALLER:  # quienes hacen los trabajos de las órdenes de servicio
        for i, (nombre, color) in enumerate((("Marco (técnico)", "#0d6efd"), ("Doris (costura)", "#d63384"))):
            Persona.objects.get_or_create(nombre=nombre, defaults={"color": color, "orden": i, "atiende_citas": False, "sueldo": Decimal("1300"),
                                                                   "usuario": u.get("tecnico") if i == 0 else None})
    elif rubro in (Rubro.TIENDA, Rubro.ROPA, Rubro.LIBRERIA, Rubro.PANADERIA) and "vendedor" in u:
        Persona.objects.get_or_create(usuario=u["vendedor"], defaults={"nombre": "Ana", "color": "#d63384", "atiende_citas": False,
                                                                       "sueldo": Decimal("1100")})
        if rubro == Rubro.TIENDA:
            Persona.objects.get_or_create(nombre="Beto (moto)", defaults={"color": "#fd7e14", "reparte": True, "atiende_citas": False,
                                                                          "usuario": _usuario_repartidor("Beto", "Quispe")})
    return Persona.objects.count()
