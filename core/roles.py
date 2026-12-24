"""
Roles del sistema (grupos de Django).

Lo que puede hacer cada rol se define con permisos (ver core/permisos.py) y se
marca en Configuración → Roles y permisos. Administración y el superusuario siempre
tienen acceso total.
"""
from .permisos import ADMINISTRACION, CAJERO, COCINA, MOZO, PROFESIONAL, REPARTIDOR, ROLES_BASE, VENDEDOR  # noqa: F401

ROLES = ROLES_BASE  # roles que vienen con el sistema


# Roles del sistema que solo tienen sentido con su módulo (un gimnasio no tiene mozos)
ROL_MODULO = {MOZO: "mesas", COCINA: "cocina", PROFESIONAL: "citas", REPARTIDOR: "delivery"}


def roles_ocultos():
    """Los roles del sistema cuyo módulo está apagado y que nadie activo tiene: no se muestran."""
    from django.contrib.auth.models import Group

    from .permisos import modulos_activos

    activos = modulos_activos()
    apagados = [r for r, m in ROL_MODULO.items() if m not in activos]
    if not apagados:
        return set()
    usados = set(Group.objects.filter(name__in=apagados, user__is_active=True).values_list("name", flat=True))
    return set(apagados) - usados


def roles_disponibles(incluir=()):
    """Los roles (los del sistema primero y luego los creados por el negocio), sin los de módulos que el negocio no usa;
    `incluir`: los que igual deben salir (los que ya tiene el usuario que se edita)."""
    from django.contrib.auth.models import Group

    ocultos = roles_ocultos() - set(incluir)
    nombres = [n for n in Group.objects.filter(permisos_sis__isnull=False).values_list("name", flat=True) if n not in ocultos]
    return [r for r in ROLES_BASE if r in nombres] + sorted(n for n in nombres if n not in ROLES_BASE)


def tiene_rol(user, *roles):
    if not user.is_authenticated:
        return False
    if user.is_superuser:
        return True
    return user.groups.filter(name__in=roles).exists()


def roles_de(user):
    if user.is_superuser:
        return ["Administrador"]
    return list(user.groups.filter(permisos_sis__isnull=False).values_list("name", flat=True))


# Para la pantalla de ingreso de la demo: qué hace cada rol y el módulo que necesita para tener sentido
_DEMO_ROLES = {
    ADMINISTRACION: ("Administración, ve todo", None),
    CAJERO: ("caja", None),
    VENDEDOR: ("ventas", None),
    MOZO: ("mozo: mesas y pedidos", "mesas"),
    COCINA: ("pantalla de cocina", "cocina"),
    PROFESIONAL: ("su agenda de citas", "citas"),
    REPARTIDOR: ("repartidor: sus entregas", "delivery"),
}


def usuarios_demo(ajustes):
    """Usuarios de prueba que se muestran al ingresar a la demo: solo los que sirven en este negocio."""
    from django.contrib.auth import get_user_model

    lista = []
    for u in get_user_model().objects.filter(is_active=True, is_superuser=False).prefetch_related("groups").order_by("id"):
        rol = next((g.name for g in u.groups.all() if g.name in _DEMO_ROLES), None)
        if rol is None:
            continue
        texto, modulo = _DEMO_ROLES[rol]
        if modulo is None or ajustes.tiene_modulo(modulo):
            lista.append((ROLES_BASE.index(rol), u.username, texto))
    return [(usuario, texto) for _, usuario, texto in sorted(lista)]
