"""Planes por tipo de negocio: Básico, Medio y Total.

El plan lo elige el superusuario (el proveedor del sistema) en Configuración → Módulos. Al elegirlo se encienden los
módulos y funciones del plan y se apagan los demás **sin borrar nada**: si después sube de plan, todo sigue ahí.
Lo que el proveedor apaga o enciende a mano después se respeta al guardar o cambiar de plan («Volver a lo del plan» lo limpia).
Con plan, el cliente ve en Datos del negocio las funciones que no incluye, pero no las puede marcar («Disponible en el
plan …»). Sin plan («Sin plan») todo se maneja a mano, como antes.

Cada plan suma lo del anterior: aquí solo se anota lo que agrega.
"""
from .models import Ajustes, Rubro

P = Ajustes.Plan
ORDEN = [P.BASICO, P.MEDIO, P.TOTAL]

# rubro: [(módulos que agrega, funciones que agrega) para Básico, Medio y Total]
_TIENDA = [({"mostrador", "caja", "reportes"}, {"variantes"}),
           ({"clientes", "compras", "facturacion"}, {"lotes", "ubicaciones", "balanza"}),
           ({"delivery", "pedidos", "cotizaciones"}, {"precios", "promociones", "monedero", "atendio", "comisiones", "pagos", "combos",
                                                       "pedido_caja", "bienes"})]
AGREGA = {
    Rubro.RESTAURANTE: [({"mesas", "caja", "reportes"}, {"variantes", "agotados", "menu"}),
                        ({"cocina", "delivery", "mostrador", "clientes", "facturacion"}, {"combos", "promociones", "recetas"}),
                        ({"reservas", "compras", "pedidos"}, {"precios", "monedero", "comisiones", "pagos", "en_linea", "bienes"})],
    Rubro.TIENDA: _TIENDA,
    Rubro.ROPA: [({"mostrador", "caja", "reportes"}, {"variantes"}),
                 ({"clientes", "compras", "facturacion", "pedidos"}, {"temporadas"}),
                 ({"delivery", "ordenes", "cotizaciones"}, {"precios", "promociones", "monedero", "atendio", "comisiones", "pagos", "combos",
                                                           "pedido_caja", "ubicaciones", "bienes"})],
    Rubro.LIBRERIA: [({"mostrador", "caja", "reportes"}, {"variantes", "combos"}),
                     ({"clientes", "compras", "facturacion", "pedidos"}, {"pedido_caja", "ubicaciones", "temporadas"}),
                     ({"delivery", "cotizaciones"}, {"precios", "promociones", "monedero", "atendio", "comisiones", "pagos", "servicios", "bienes"})],
    Rubro.PELUQUERIA: [({"mostrador", "caja", "clientes", "reportes"}, {"servicios", "variantes"}),
                       ({"citas", "facturacion"}, {"atendio", "comisiones", "en_linea", "ficha"}),
                       ({"cobranzas", "compras"}, {"pagos", "promociones", "monedero", "combos", "bienes"})],
    # gimnasio: cobrar cuotas y revisar en la puerta es lo básico; la tienda, clases y SUNAT van en el Medio
    Rubro.GIMNASIO: [({"cobranzas", "clientes", "caja", "reportes"}, {"servicios", "ingreso"}),
                     ({"mostrador", "facturacion"}, {"variantes", "clases", "bienes"}),
                     ({"compras", "citas"}, {"pagos", "comisiones", "promociones", "monedero", "combos", "en_linea"})],
    # academia de talleres: cobrar matrícula y mensualidades es lo básico; la asistencia (el mismo control de ingreso),
    # los horarios con cupo, la venta de materiales y SUNAT van en el Medio; profesores pagados y clases particulares, en el Total
    Rubro.ACADEMIA: [({"cobranzas", "clientes", "caja", "reportes"}, {"servicios"}),
                     ({"mostrador", "facturacion"}, {"ingreso", "clases", "variantes", "bienes"}),
                     ({"compras", "citas"}, {"pagos", "comisiones", "promociones", "combos", "en_linea"})],
    Rubro.PANADERIA: [({"mostrador", "caja", "reportes"}, {"variantes", "agotados"}),
                      ({"pedidos", "clientes", "facturacion"}, {"combos", "recetas", "produccion"}),
                      ({"compras", "delivery"}, {"precios", "promociones", "monedero", "pagos", "lotes", "balanza", "bienes"})],
    Rubro.TALLER: [({"ordenes", "clientes", "caja", "reportes"}, {"servicios"}),
                   ({"mostrador", "facturacion", "cotizaciones"}, {"variantes", "atendio", "comisiones", "garantias"}),
                   ({"compras", "delivery", "pedidos"}, {"pagos", "promociones", "monedero", "ubicaciones", "bienes"})],
}


def _todo():
    from .permisos import MODULOS
    from .rubros import CODIGOS_FUNCIONES

    return {m[0] for m in MODULOS}, set(CODIGOS_FUNCIONES)


def incluye(rubro, plan):
    """(módulos, funciones) que trae el plan para ese rubro. «Otro» en Total trae todo."""
    if plan not in ORDEN:
        return _todo()
    if rubro not in AGREGA:  # Otro: Básico como tienda, Medio suma lo común, Total trae todo
        if plan == P.TOTAL:
            return _todo()
        return incluye(Rubro.TIENDA, plan)
    modulos, funciones = set(), set()
    for (m, f), nivel in zip(AGREGA[rubro], ORDEN):
        modulos |= m
        funciones |= f
        if nivel == plan:
            break
    return modulos, funciones


def plan_que_trae(rubro, funcion=None, modulo=None):
    """El primer plan que incluye esa función o módulo (para el aviso «Disponible en el plan Medio»)."""
    for plan in ORDEN:
        m, f = incluye(rubro, plan)
        if (funcion and funcion in f) or (modulo and modulo in m):
            return plan
    return None


def bloqueadas(ajustes):
    """{función: nombre del plan que la trae} de las funciones que el plan actual no incluye. Sin plan: ninguna."""
    if ajustes.plan not in ORDEN:
        return {}
    _, incluidas = incluye(ajustes.rubro, ajustes.plan)
    from .rubros import CODIGOS_FUNCIONES

    r = {}
    for c in CODIGOS_FUNCIONES:
        if c not in incluidas:
            plan = plan_que_trae(ajustes.rubro, funcion=c)
            if plan:  # lo que ningún plan de este rubro trae (poco común en el negocio) lo decide el cliente
                r[c] = P(plan).label
    return r


def _activos(ajustes):
    from .permisos import MODULOS
    from .rubros import CODIGOS_FUNCIONES

    inactivos_m, inactivos_f = set(ajustes.modulos_inactivos or []), set(ajustes.funciones_inactivas or [])
    return {m[0] for m in MODULOS if m[0] not in inactivos_m}, {c for c in CODIGOS_FUNCIONES if c not in inactivos_f}


def cambios_a_mano(ajustes):
    """Lo que el proveedor cambió a mano sobre el plan: (quitados, agregados), cada uno (módulos, funciones).
    No se guarda aparte: es la diferencia entre lo encendido y lo que trae el plan."""
    if ajustes.plan not in ORDEN:
        return (set(), set()), (set(), set())
    plan_m, plan_f = incluye(ajustes.rubro, ajustes.plan)
    act_m, act_f = _activos(ajustes)
    return (plan_m - act_m, plan_f - act_f), (act_m - plan_m, act_f - plan_f)


def texto_cambios(ajustes):
    """«sin Facturación electrónica, con Compras y proveedores» para la pantalla de Módulos, o ""."""
    from .permisos import NOMBRE_MODULO
    from .rubros import FUNCIONES

    nombres = {**{c: n for c, n, _ in FUNCIONES}, **NOMBRE_MODULO}
    (qm, qf), (am, af) = cambios_a_mano(ajustes)
    sin = sorted(nombres.get(x, x) for x in qm | qf)
    con = sorted(nombres.get(x, x) for x in am | af)
    return ", ".join([f"sin {x}" for x in sin] + [f"con {x}" for x in con])


def aplicar_plan(ajustes, plan, restablecer=False):
    """Deja módulos y funciones como el plan, respetando lo que el proveedor cambió a mano (salvo `restablecer`).
    Guardar el mismo plan (p. ej., solo cambian los usuarios) no toca nada. No borra datos: lo apagado vuelve tal cual.
    Devuelve (encendidos, apagados) con los nombres, para avisar."""
    from .permisos import MODULOS, NOMBRE_MODULO
    from .rubros import CODIGOS_FUNCIONES, FUNCIONES

    (quit_m, quit_f), (agr_m, agr_f) = cambios_a_mano(ajustes) if not restablecer else ((set(), set()), (set(), set()))
    mismo = ajustes.plan == plan
    ajustes.plan = plan if plan in ORDEN else ""
    if ajustes.plan == "" or (mismo and not restablecer):
        ajustes.save(update_fields=["plan"])
        return [], []
    modulos, funciones = incluye(ajustes.rubro, ajustes.plan)
    modulos, funciones = (modulos - quit_m) | agr_m, (funciones - quit_f) | agr_f
    nombres_f = {c: n for c, n, _ in FUNCIONES}
    antes_m = set(ajustes.modulos_inactivos or [])
    antes_f = set(ajustes.funciones_inactivas or [])
    ajustes.modulos_inactivos = [m[0] for m in MODULOS if m[0] not in modulos]
    ajustes.funciones_inactivas = [c for c in CODIGOS_FUNCIONES if c not in funciones]
    from .rubros import perfil

    p = perfil(ajustes.rubro)
    if ajustes.nivel_pedido < p["nivel_pedido"]:
        ajustes.nivel_pedido = p["nivel_pedido"]
    ajustes.save(update_fields=["plan", "modulos_inactivos", "funciones_inactivas", "nivel_pedido"])
    despues_m, despues_f = set(ajustes.modulos_inactivos), set(ajustes.funciones_inactivas)
    encendidos = [NOMBRE_MODULO[m] for m in antes_m - despues_m if m in NOMBRE_MODULO] + [nombres_f[f] for f in antes_f - despues_f]
    apagados = [NOMBRE_MODULO[m] for m in despues_m - antes_m if m in NOMBRE_MODULO] + [nombres_f[f] for f in despues_f - antes_f]
    return sorted(encendidos), sorted(apagados)


def resumen(rubro):
    """Para la pantalla de Módulos: lo que trae cada plan (nombres), sumando lo anterior."""
    from .permisos import NOMBRE_MODULO
    from .rubros import FUNCIONES

    nombres_f = {c: n for c, n, _ in FUNCIONES}
    filas, previo_m, previo_f = [], set(), set()
    for plan in ORDEN:
        m, f = incluye(rubro, plan)
        filas.append({"codigo": plan, "nombre": P(plan).label,
                      "modulos": [NOMBRE_MODULO[x] for x in NOMBRE_MODULO if x in m - previo_m],
                      "funciones": [nombres_f[x] for x in nombres_f if x in f - previo_f]})
        previo_m, previo_f = m, f
    return filas


def usuarios_activos():
    """Usuarios que cuentan para el límite del plan: los activos que no son superusuario (el proveedor no cuenta)."""
    from django.contrib.auth import get_user_model

    return get_user_model().objects.filter(is_active=True, is_superuser=False).count()


def puede_agregar_usuario(ajustes=None):
    ajustes = ajustes or Ajustes.cargar()
    return not ajustes.usuarios_max or usuarios_activos() < ajustes.usuarios_max
