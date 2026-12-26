"""Reglas de las mesas: abrir, agregar, enviar a cocina, mover, juntar, quitar, cobrar y anular."""
import re
from decimal import Decimal, InvalidOperation

from django.db import IntegrityError, transaction
from django.utils import timezone

from productos.models import Variante
from productos.servicios import OpcionInvalida, PorcionesError, devolver_porciones, resolver_opciones, tomar_porciones

from .models import CERO, Cuenta, ItemCuenta, Mesa


class MesaError(Exception):
    pass


def cuenta_de_mesa(mesa):
    """La cuenta abierta que ocupa la mesa: la suya propia o la de la mesa a la que está pegada."""
    if mesa is None:
        return None
    propia = mesa.cuentas.filter(estado=Cuenta.Estado.ABIERTA).first()
    return propia or Cuenta.objects.filter(mesas_unidas=mesa, estado=Cuenta.Estado.ABIERTA).first()


def abrir_cuenta(mozo, mesa=None, personas=1, nombre=""):
    if mesa is not None and not mesa.activa:
        raise MesaError("Esa mesa está desactivada.")
    pegada = Cuenta.objects.filter(mesas_unidas=mesa, estado=Cuenta.Estado.ABIERTA).first() if mesa is not None else None
    if pegada:
        raise MesaError(f"La mesa {mesa.nombre} está junto con {pegada.titulo}.")
    try:
        with transaction.atomic():
            return Cuenta.objects.create(mesa=mesa, mozo=mozo, personas=max(0, min(int(personas or 0), 99)), nombre=" ".join(str(nombre or "").split())[:60],
                                         tipo=Cuenta.Tipo.MESA if mesa else Cuenta.Tipo.LLEVAR)
    except IntegrityError:
        raise MesaError(f"La mesa {mesa.nombre} ya está ocupada.")


# --- Delivery ------------------------------------------------------------------------

def _limpio(texto, largo):
    return " ".join(str(texto or "").split())[:largo]


def _monto(texto):
    try:
        m = Decimal(str(texto or "0").replace(",", ".").strip() or "0")
    except ArithmeticError:
        raise MesaError("El costo de envío no es un número.")
    if not m.is_finite() or m < 0 or m > 999:
        raise MesaError("El costo de envío no es válido.")
    return m.quantize(Decimal("0.01"))


def datos_delivery(cuenta, nombre="", telefono="", direccion="", referencia="", paga_con="", ubicacion=None):
    """Guarda los datos del pedido y los recuerda en el cliente (con el módulo Clientes activo).

    `ubicacion`: lo que se pegó de WhatsApp o del mapa (None = no se toca). Si pegaron el enlace en la dirección, se pasa
    solo a la ubicación. Basta la dirección o la ubicación."""
    from core.utils import enlace_mapa

    from .models import SIN_DIRECCION

    cuenta.nombre = _limpio(nombre, 60)
    cuenta.telefono = "".join(c for c in str(telefono or "") if c.isdigit() or c == "+")[:20]
    direccion = _limpio(direccion, 300)
    if ubicacion is not None:
        cuenta.ubicacion = enlace_mapa(ubicacion)
        if str(ubicacion).strip() and not cuenta.ubicacion:
            raise MesaError("La ubicación no se reconoce: pega el enlace de Google Maps o Waze que mandó el cliente, o sus coordenadas.")
    if direccion == SIN_DIRECCION:
        direccion = ""
    pegado = enlace_mapa(direccion)
    if pegado:  # pegaron el enlace o las coordenadas en la dirección: van a la ubicación y queda el texto que acompañaba
        cuenta.ubicacion = cuenta.ubicacion or pegado
        direccion = " ".join(re.sub(r"https?://\S+|-?\d{1,2}\.\d{3,}\s*,\s*-?\d{1,3}\.\d{3,}", "", direccion).split()).strip(" ,-:")
    cuenta.direccion = direccion[:200] or (SIN_DIRECCION if cuenta.ubicacion else "")
    cuenta.referencia = _limpio(referencia, 200)
    cuenta.paga_con = _limpio(paga_con, 40)
    if not cuenta.direccion:
        raise MesaError("Escribe la dirección de entrega o pega la ubicación que mandó el cliente.")
    from clientes.servicios import recordar

    if cuenta.telefono:  # el cliente por su celular (lo registra si es nuevo y recuerda su última dirección)
        cuenta.cliente = recordar(cuenta.nombre, cuenta.telefono, "" if cuenta.direccion == SIN_DIRECCION else cuenta.direccion, "delivery", cuenta.cliente_id and cuenta.cliente)
    cuenta.save()
    return cuenta


def abrir_delivery(mozo, nombre="", telefono="", direccion="", referencia="", paga_con="", costo_envio=None, ubicacion=None):
    from core.models import Ajustes

    c = Cuenta(mozo=mozo, tipo=Cuenta.Tipo.DELIVERY, estado_envio=Cuenta.Envio.PREPARANDO)
    with transaction.atomic():
        datos_delivery(c, nombre, telefono, direccion, referencia, paga_con, ubicacion)
        poner_envio(c, Ajustes.cargar().delivery_costo if costo_envio in (None, "") else costo_envio, mozo)
    return c


def _producto_envio():
    """Producto interno para cobrar el envío (no sale en el catálogo)."""
    from productos.models import Categoria, Producto

    p = Producto.objects.filter(nombre="Costo de envío (delivery)", tipo="S").first()
    if p is None:
        p = Producto.objects.create(nombre="Costo de envío (delivery)", tipo="S", unidad="SRV", precio=Decimal("0"), maneja_stock=False,
                                    activo=False, descripcion="Lo usa el delivery para cobrar el envío. No borrar.")
    from productos.servicios import asegurar_variante_unica

    return asegurar_variante_unica(p)


def poner_envio(cuenta, monto, usuario):
    """Pone (o cambia) la línea del costo de envío. Ya cobrada, no se toca."""
    _abierta(cuenta)
    monto = _monto(monto)
    with transaction.atomic():
        actual = cuenta.items.filter(es_envio=True, anulado=False).first()
        if actual and actual.venta_id:
            if actual.precio != monto:
                raise MesaError("El envío ya se cobró: no se puede cambiar.")
            return actual
        if actual:
            actual.delete()
        cuenta.costo_envio = monto
        cuenta.save(update_fields=["costo_envio"])
        if not monto:
            return None
        ahora = timezone.now()
        return ItemCuenta.objects.create(cuenta=cuenta, variante=_producto_envio(), descripcion="Costo de envío", cantidad=1, precio=monto,
                                         agregado_por=usuario, es_envio=True, enviado_en=ahora, listo_en=ahora, servido_en=ahora)


def sin_cocina(cuenta):
    """Un delivery de un negocio sin mesas (una tienda): no hay cocina; el pedido se arma y sale."""
    from core.permisos import modulos_activos

    return cuenta.es_delivery and "mesas" not in modulos_activos()


def salio_delivery(cuenta, repartidor=""):
    """Sale con el repartidor. Si el nombre es de alguien del Personal que reparte, el pedido queda a su nombre y lo ve
    en «Mis entregas» (si tiene usuario)."""
    from personal.models import Persona

    _abierta(cuenta)
    cuenta.estado_envio, cuenta.repartidor, cuenta.salio_en = Cuenta.Envio.EN_CAMINO, _limpio(repartidor, 60), timezone.now()
    cuenta.repartidor_persona = (Persona.objects.filter(activo=True, reparte=True, nombre__iexact=cuenta.repartidor).first()
                                 if cuenta.repartidor else None)
    cuenta.pago_entrega, cuenta.operacion_entrega, cuenta.motivo_no_entrega = "", "", ""
    with transaction.atomic():
        cuenta.save(update_fields=["estado_envio", "repartidor", "salio_en", "repartidor_persona", "pago_entrega",
                                   "operacion_entrega", "motivo_no_entrega"])
        if sin_cocina(cuenta):  # lo que salió ya no se cambia con + y −
            cuenta.items.filter(anulado=False, enviado_en__isnull=True).update(enviado_en=cuenta.salio_en)


def entregar_delivery(cuenta):
    """Marca entregado. Si ya está todo cobrado, el pedido se cierra."""
    _abierta(cuenta)
    ahora = timezone.now()
    cuenta.estado_envio, cuenta.entregado_en = Cuenta.Envio.ENTREGADO, ahora
    campos = ["estado_envio", "entregado_en"]
    if cuenta.pagada():
        cuenta.estado, cuenta.cerrada_en = Cuenta.Estado.COBRADA, ahora
        campos += ["estado", "cerrada_en"]
    cuenta.save(update_fields=campos)


def _abierta(cuenta):
    if not cuenta.abierta:
        raise MesaError("Esta cuenta ya no está abierta.")


# --- Repartidor: sus entregas y la rendición en caja ----------------------------------
# El repartidor no cobra en el sistema (como el mozo): al entregar dice cómo pagó el cliente y, al volver, caja recibe
# el dinero y cobra sus pedidos de una vez (`rendir`).

def _suyo(cuenta, persona):
    if persona is None or cuenta.repartidor_persona_id != persona.pk or not cuenta.es_delivery:
        raise MesaError("Ese pedido no está a tu nombre.")
    _abierta(cuenta)
    if cuenta.estado_envio != Cuenta.Envio.EN_CAMINO:
        raise MesaError("Ese pedido no está en camino.")


def entregar_repartidor(cuenta, persona, pago="", operacion=""):
    """El repartidor lo entregó y dice cómo pagó el cliente (si faltaba cobrar)."""
    from ventas.servicios import falta_operacion

    _suyo(cuenta, persona)
    operacion = _limpio(operacion, 60)
    if cuenta.total_por_cobrar > 0:
        if pago not in (Cuenta.PagoEntrega.EFECTIVO, Cuenta.PagoEntrega.YAPE, Cuenta.PagoEntrega.PLIN, Cuenta.PagoEntrega.TARJETA):
            raise MesaError(f"Indica cómo pagó el cliente (debía S/ {cuenta.total_por_cobrar:.2f}).")
        if error := falta_operacion(pago, operacion):
            raise MesaError(error)
    else:
        pago, operacion = Cuenta.PagoEntrega.PAGADO, ""
    cuenta.pago_entrega, cuenta.operacion_entrega = pago, operacion
    cuenta.save(update_fields=["pago_entrega", "operacion_entrega"])
    entregar_delivery(cuenta)


def no_entregado(cuenta, persona, motivo):
    """No se pudo entregar (no contesta, dirección errada): vuelve a caja con el motivo y sale de su lista."""
    _suyo(cuenta, persona)
    motivo = _limpio(motivo, 200)
    if not motivo:
        raise MesaError("Indica por qué no se pudo entregar.")
    cuenta.estado_envio, cuenta.motivo_no_entrega, cuenta.repartidor_persona = Cuenta.Envio.NO_ENTREGADO, motivo, None
    cuenta.save(update_fields=["estado_envio", "motivo_no_entrega", "repartidor_persona"])


def _clave(c):
    return f"p{c.repartidor_persona_id}" if c.repartidor_persona_id else f"n:{c.repartidor.lower()}"


def por_rendir():
    """Pedidos entregados que falta cobrar, por repartidor: [{"clave", "nombre", "persona", "pedidos", "efectivo",
    "otros", "total"}]. Cada pedido trae `a_cobrar` y `metodo` (lo que dijo el repartidor; efectivo si no dijo)."""
    grupos = {}
    qs = (Cuenta.objects.filter(tipo=Cuenta.Tipo.DELIVERY, estado=Cuenta.Estado.ABIERTA, estado_envio=Cuenta.Envio.ENTREGADO)
          .exclude(repartidor="", repartidor_persona__isnull=True).select_related("repartidor_persona").prefetch_related("items")
          .order_by("entregado_en"))
    for c in qs:
        c.a_cobrar = c.total_por_cobrar
        if c.a_cobrar <= 0:
            continue
        c.metodo = c.pago_entrega if c.pago_entrega and c.pago_entrega != Cuenta.PagoEntrega.PAGADO else Cuenta.PagoEntrega.EFECTIVO
        g = grupos.setdefault(_clave(c), {"clave": _clave(c), "nombre": c.repartidor_persona.nombre if c.repartidor_persona_id else c.repartidor,
                                          "persona": c.repartidor_persona, "pedidos": [], "efectivo": CERO, "otros": CERO})
        g["pedidos"].append(c)
        g["efectivo" if c.metodo == Cuenta.PagoEntrega.EFECTIVO else "otros"] += c.a_cobrar
    for g in grupos.values():
        g["total"] = g["efectivo"] + g["otros"]
    return sorted(grupos.values(), key=lambda g: g["nombre"].lower())


def rendir(clave, cajero, recibido, nota="", cambios=None):
    """Caja recibe lo del repartidor: cobra cada pedido con su método (se puede corregir en `cambios` = {id: (metodo,
    operación)}) y compara el efectivo recibido con el que debía. Si falta, queda a su nombre: salida de caja «adelanto
    a personal» (se descuenta en Pagos al personal) y bitácora. Si sobra, entra a la caja."""
    from caja.models import MovimientoCaja
    from caja.servicios import CajaError, movimiento, sesion_para_vender
    from core.bitacora import anotar
    from ventas.servicios import VentaInvalida

    from .models import Rendicion

    grupo = next((g for g in por_rendir() if g["clave"] == clave), None)
    if grupo is None:
        raise MesaError("Ese repartidor no tiene pedidos por rendir.")
    try:
        recibido = Decimal(str(recibido).replace(",", ".").strip() or "0").quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        raise MesaError("Escribe cuánto efectivo te entregó.")
    if recibido < 0:
        raise MesaError("Escribe cuánto efectivo te entregó.")
    cambios = cambios or {}
    validos = {m for m in Cuenta.PagoEntrega.values if m != Cuenta.PagoEntrega.PAGADO}
    nota = _limpio(nota, 200)
    try:
        with transaction.atomic():
            sesion = sesion_para_vender(cajero)
            esperado = otros = CERO
            r = Rendicion.objects.create(repartidor=grupo["persona"], nombre=grupo["nombre"][:60], usuario=cajero, nota=nota)
            for c in grupo["pedidos"]:
                metodo, ref = cambios.get(c.pk, (c.metodo, c.operacion_entrega))
                metodo = metodo if metodo in validos else c.metodo
                cobrar(c, cajero, [{"metodo": metodo, "monto": str(c.a_cobrar), "referencia": ref or ""}],
                       nota=f"Delivery rendido por {grupo['nombre']}"[:200])
                Cuenta.objects.filter(pk=c.pk).update(rendicion=r, pago_entrega=metodo, operacion_entrega=(ref or "")[:60])
                if metodo == Cuenta.PagoEntrega.EFECTIVO:
                    esperado += c.a_cobrar
                else:
                    otros += c.a_cobrar
            r.efectivo_esperado, r.efectivo_recibido, r.otros = esperado, recibido, otros
            r.save(update_fields=["efectivo_esperado", "efectivo_recibido", "otros"])
            dif = recibido - esperado
            if dif and sesion is not None:
                if dif < 0:
                    categoria = MovimientoCaja.Categoria.PERSONAL if grupo["persona"] else MovimientoCaja.Categoria.OTRO
                    movimiento(sesion, MovimientoCaja.Tipo.EGRESO, -dif, f"Faltante de {grupo['nombre']} al rendir delivery",
                               cajero, categoria, persona=grupo["persona"])
                else:
                    movimiento(sesion, MovimientoCaja.Tipo.INGRESO, dif, f"Sobrante de {grupo['nombre']} al rendir delivery",
                               cajero, MovimientoCaja.Categoria.OTRO)
            if dif:
                anotar("delivery.rendicion", f"{grupo['nombre']} rindió S/ {recibido:.2f} en efectivo; debía S/ {esperado:.2f} "
                       f"({'faltan' if dif < 0 else 'sobran'} S/ {abs(dif):.2f}). {nota}".strip(), objeto=r, usuario=cajero)
    except (VentaInvalida, CajaError) as e:
        raise MesaError(str(e))
    return r


def agregar(cuenta, items, usuario):
    """items: [{"variante": id, "cantidad": "2", "nota": "sin cebolla"}]. El precio es el del catálogo en este momento."""
    _abierta(cuenta)
    if not items:
        raise MesaError("No hay nada que agregar.")
    try:
        ids = [int(i["variante"]) for i in items]
    except (KeyError, TypeError, ValueError):
        raise MesaError("Producto no válido.")
    variantes = Variante.objects.select_related("producto__categoria").in_bulk(ids)
    creados = []
    with transaction.atomic():
        for it, vid in zip(items, ids):
            v = variantes.get(vid)
            if v is None or not v.activa or not v.producto.activo:
                raise MesaError("Uno de los productos ya no está disponible. Recarga la página.")
            try:
                cantidad = Decimal(str(it.get("cantidad") if it.get("cantidad") not in (None, "") else "1"))  # 0 no es «1»
            except InvalidOperation:
                raise MesaError("Cantidad no válida.")
            if not cantidad.is_finite() or cantidad <= 0 or cantidad > 999:
                raise MesaError("Cantidad no válida.")
            if not v.producto.fraccionable and cantidad != cantidad.to_integral_value():
                raise MesaError(f"{v.nombre_completo} se pide por unidades enteras.")
            nota = " ".join(str(it.get("nota") or "").split())[:120]
            llevar = bool(it.get("llevar")) and cuenta.mesa_id is not None
            if v.producto.agotado:
                raise MesaError(f"{v.producto.nombre} está agotado hoy.")
            try:
                foto, extra, _ = resolver_opciones(v.producto, it.get("opciones") or [])
            except OpcionInvalida as e:
                raise MesaError(str(e))
            try:
                tomar_porciones(v.producto_id, cantidad)  # porciones del día: «quedan 3»
            except PorcionesError as e:
                raise MesaError(str(e))
            previo = next((p for p in cuenta.items.filter(variante=v, nota=nota, llevar=llevar, enviado_en__isnull=True, anulado=False, venta__isnull=True, cortesia=False)
                           if [o["id"] for o in p.opciones or []] == [o["id"] for o in foto]), None)
            if previo:  # mismo plato, misma nota, aún no enviado: se suma
                previo.cantidad += cantidad
                previo.save(update_fields=["cantidad"])
                creados.append(previo)
            else:
                creados.append(ItemCuenta.objects.create(cuenta=cuenta, variante=v, descripcion=v.nombre_completo[:240], opciones=foto, area=v.producto.area_efectiva,
                                                         cantidad=cantidad, precio=v.precio_venta + extra, nota=nota, llevar=llevar, agregado_por=usuario))
    return creados


def enviar_cocina(cuenta):
    """Marca lo pendiente como enviado. Devuelve la hora del envío (para la comanda) o None si no había nada."""
    _abierta(cuenta)
    ahora = timezone.now()
    n = cuenta.items.filter(anulado=False, enviado_en__isnull=True).update(enviado_en=ahora)
    # Lo que saca el mozo (gaseosas, agua) no espera a nadie: queda listo para llevar a la mesa
    cuenta.items.filter(enviado_en=ahora, area="MOZ", es_envio=False).update(listo_en=ahora)
    if n:
        encolar_comandas(cuenta, ahora)
    return ahora if n else None


def encolar_comandas(cuenta, enviado):
    """Impresión automática: la comanda de lo recién enviado, una por área (cocina, barra), a la estación de impresión.
    Si la cocina trabaja con la pantalla de cocina, no se imprime (ya la ven ahí)."""
    from urllib.parse import quote

    from django.urls import reverse

    from core.models import Ajustes
    from impresion.servicios import activa, encolar

    if not activa() or Ajustes.cargar().cocina_pantalla:
        return
    areas = set(cuenta.items.filter(enviado_en=enviado, anulado=False, es_envio=False).exclude(area="MOZ").values_list("area", flat=True))
    for area in sorted(areas):
        url = reverse("mesas:comanda", args=[cuenta.pk]) + f"?enviado={quote(enviado.isoformat())}&area={area}"
        encolar("COM", url, f"Comanda · {cuenta.titulo}" + (" (barra)" if area == "BAR" else ""))


def marcar_listo(items, listo=True):
    """Cocina: marca (o desmarca) platos como listos para servir."""
    ahora = timezone.now() if listo else None
    return ItemCuenta.objects.filter(pk__in=[i.pk for i in items], anulado=False, enviado_en__isnull=False).update(listo_en=ahora)


def marcar_servido(cuenta):
    """Mozo: ya llevó a la mesa todo lo que la cocina marcó como listo."""
    return cuenta.items.filter(listo_en__isnull=False, servido_en__isnull=True).update(servido_en=timezone.now())


def cambiar_cantidad(item, delta):
    """+1 / −1 a algo que todavía no se envió a cocina. Si llega a 0, se quita."""
    _abierta(item.cuenta)
    if item.enviado or item.venta_id or item.anulado:
        raise MesaError("Eso ya se envió a cocina: para cambiarlo, quítalo con un motivo.")
    nueva = item.cantidad + Decimal(delta)
    with transaction.atomic():
        try:
            if Decimal(delta) > 0:
                tomar_porciones(item.variante.producto_id, Decimal(delta))
            else:
                devolver_porciones(item.variante.producto_id, min(item.cantidad, -Decimal(delta)))
        except PorcionesError as e:
            raise MesaError(str(e))
        if nueva <= 0:
            item.delete()
        else:
            item.cantidad = nueva
            item.save(update_fields=["cantidad"])


def quitar(item, usuario, motivo="", puede_anular=False):
    _abierta(item.cuenta)
    if item.venta_id:
        raise MesaError("Eso ya se cobró: anula la venta si hace falta.")
    if not item.enviado:
        with transaction.atomic():
            devolver_porciones(item.variante.producto_id, item.cantidad)  # no se preparó: la porción vuelve
            item.delete()
        return
    if not puede_anular:
        raise MesaError("Ya se envió a cocina: solo alguien con permiso puede quitarlo.")
    motivo = " ".join(str(motivo or "").split())[:200]
    if not motivo:
        raise MesaError("Indica por qué se quita (ej.: el cliente cambió de pedido).")
    with transaction.atomic():
        item.anulado, item.motivo_anulacion, item.anulado_por = True, motivo, usuario
        item.save(update_fields=["anulado", "motivo_anulacion", "anulado_por"])
        _quitado(item, usuario, motivo)


def _quitado(item, usuario, motivo):
    """Un plato que ya se envió a cocina y se quita: a la bitácora. Si cocina ya lo tenía listo, se gastó: sale del stock
    (con sus insumos) como merma, para que el inventario lo sepa."""
    from core.bitacora import anotar

    preparado = bool(item.listo_en or item.servido_en)
    if preparado:
        from productos.models import MovimientoStock
        from productos.servicios import consumo, mover_stock

        for vs, q in consumo(item.variante, item.cantidad, item.opciones):
            mover_stock(vs, -q, MovimientoStock.Tipo.SALIDA, usuario, nota=f"Plato quitado ya preparado: {motivo}"[:200],
                        referencia=item.cuenta.titulo[:60])
    anotar("mesa.quitado", f"{item.cuenta.titulo}: {item.cantidad.normalize():f} × {item.descripcion} (S/ {item.subtotal:.2f}) quitado "
           f"después de enviarlo a cocina{' (ya preparado: salió del stock)' if preparado else ''} · {motivo}"[:300],
           objeto=item.cuenta, usuario=usuario, despues={"valor": item.subtotal, "preparado": preparado})


def cortesia(item, autoriza, motivo, cantidad=None, quitar=False):
    """Marca un plato (o parte de sus unidades) como cortesía: se prepara y se sirve, pero no se cobra."""
    _abierta(item.cuenta)
    if item.venta_id or item.anulado:
        raise MesaError("Ese plato ya se cobró o se quitó.")
    if quitar:
        item.cortesia, item.cortesia_motivo, item.cortesia_por = False, "", None
        item.save(update_fields=["cortesia", "cortesia_motivo", "cortesia_por"])
        return item
    motivo = " ".join(str(motivo or "").split())[:120]
    if not motivo:
        raise MesaError("Indica el motivo de la cortesía.")
    if item.cortesia:
        raise MesaError("Ya es cortesía.")
    try:
        cantidad = Decimal(str(cantidad)) if cantidad not in (None, "") else item.cantidad
    except ArithmeticError:
        raise MesaError("Cantidad no válida.")
    if not cantidad.is_finite() or cantidad <= 0 or cantidad > item.cantidad:
        raise MesaError("Cantidad no válida.")
    with transaction.atomic():
        item = _separar(item, cantidad)
        item.cortesia, item.cortesia_motivo, item.cortesia_por = True, motivo, autoriza
        item.save()
        from core.bitacora import anotar

        anotar("mesa.cortesia", f"Cortesía en {item.cuenta.titulo}: {item.cantidad.normalize():f} × {item.descripcion} "
               f"(S/ {item.subtotal:.2f}) · {motivo}", objeto=item.cuenta, despues={"autorizo": str(autoriza), "valor": item.subtotal})
    return item


def _separar(item, cantidad):
    """Si se toman solo algunas unidades de una línea, esas unidades pasan a una línea nueva (sin guardar) y la original
    se queda con el resto. Para cortesías y para cobrar por separado (4 gaseosas, cada uno paga la suya)."""
    if cantidad < item.cantidad:
        item.cantidad -= cantidad
        item.save(update_fields=["cantidad"])
        item.pk = None
        item.cantidad = cantidad
    return item


def _libre(mesa, cuenta=None):
    otra = cuenta_de_mesa(mesa)
    if otra and (cuenta is None or otra.pk != cuenta.pk):
        raise MesaError(f"La mesa {mesa.nombre} está ocupada ({otra.titulo}).")
    if not mesa.activa:
        raise MesaError(f"La mesa {mesa.nombre} está desactivada.")


def cambiar_personas(cuenta, personas):
    """Corrige cuántas personas hay. Sirve para los cubiertos, el reparto en partes iguales y los reportes."""
    _abierta(cuenta)
    try:
        n = int(personas)
    except (TypeError, ValueError):
        raise MesaError("Número de personas no válido.")
    if not 0 <= n <= 99:  # 0 = sin indicar
        raise MesaError("Número de personas no válido.")
    cuenta.personas = n
    cuenta.save(update_fields=["personas"])


def mover(cuenta, mesa):
    """El grupo se muda a otra mesa libre (las mesas que tenía pegadas se liberan)."""
    _abierta(cuenta)
    _libre(mesa, cuenta)
    try:
        with transaction.atomic():
            Mesa.objects.filter(unida_a=cuenta).update(unida_a=None)
            cuenta.mesa = mesa
            cuenta.save(update_fields=["mesa"])
    except IntegrityError:
        raise MesaError(f"La mesa {mesa.nombre} se acaba de ocupar.")


def unir_mesas(cuenta, mesas):
    """Pega mesas libres a la cuenta (una familia que junta 3 mesas). Devuelve cuántas se unieron."""
    _abierta(cuenta)
    if not cuenta.mesa_id:
        raise MesaError("Solo se pueden juntar mesas a una cuenta de mesa.")
    mesas = [m for m in mesas if m.pk != cuenta.mesa_id]
    if not mesas:
        raise MesaError("Elige al menos una mesa libre.")
    with transaction.atomic():
        for m in Mesa.objects.select_for_update().filter(pk__in=[m.pk for m in mesas]):
            _libre(m, cuenta)
            m.unida_a = cuenta
            m.save(update_fields=["unida_a"])
    return len(mesas)


def separar_mesa(cuenta, mesa):
    _abierta(cuenta)
    mesa.refresh_from_db(fields=["unida_a"])
    if mesa.unida_a_id != cuenta.pk or mesa.pk == cuenta.mesa_id:
        raise MesaError(f"La mesa {mesa.nombre} no está junto con esta cuenta.")
    mesa.unida_a = None
    mesa.save(update_fields=["unida_a"])


def juntar(origen, destino):
    """Une dos cuentas abiertas (dos grupos que se juntan): todo pasa a `destino` y la mesa de origen queda pegada a ella."""
    _abierta(origen)
    _abierta(destino)
    if origen.pk == destino.pk:
        raise MesaError("Elige otra mesa.")
    with transaction.atomic():
        origen.items.update(cuenta=destino)
        destino.personas += origen.personas
        destino.pidio_cuenta = destino.pidio_cuenta or origen.pidio_cuenta
        destino.save(update_fields=["personas", "pidio_cuenta"])
        titulo = destino.titulo
        origen.estado = Cuenta.Estado.ANULADA
        origen.cerrada_en = timezone.now()
        origen.motivo_anulacion = f"Se juntó con {titulo}"
        origen.save(update_fields=["estado", "cerrada_en", "motivo_anulacion"])
        pegar = [m for m in Mesa.objects.filter(unida_a=origen)] + ([origen.mesa] if origen.mesa_id else [])
        for m in pegar:
            if m.pk != destino.mesa_id:
                m.unida_a = destino
                m.save(update_fields=["unida_a"])


def anular_cuenta(cuenta, usuario, motivo="", puede_anular=False):
    _abierta(cuenta)
    if cuenta.items.filter(venta__isnull=False).exists():
        raise MesaError("Parte de la cuenta ya se cobró. Cobra el resto o quita los productos.")
    if cuenta.items.filter(anulado=False, enviado_en__isnull=False).exists():
        if not puede_anular:
            raise MesaError("Ya se enviaron productos a cocina: solo alguien con permiso puede anular la cuenta.")
        if not str(motivo or "").strip():
            raise MesaError("Indica el motivo.")
    with transaction.atomic():
        enviados = list(cuenta.items.filter(anulado=False, enviado_en__isnull=False).select_related("variante__producto"))
        cuenta.estado = Cuenta.Estado.ANULADA
        cuenta.cerrada_en = timezone.now()
        cuenta.motivo_anulacion = str(motivo or "Mesa liberada sin consumo").strip()[:200]
        cuenta.save(update_fields=["estado", "cerrada_en", "motivo_anulacion"])
        for it in enviados:
            _quitado(it, usuario, cuenta.motivo_anulacion)


def reabrir_por_anulacion(venta):
    """Si se anula la venta con que se cobró una mesa, esos platos vuelven a quedar por cobrar
    (por ejemplo, se cobró con el método equivocado). Devuelve la cuenta reabierta o None."""
    items = list(ItemCuenta.objects.filter(venta=venta).select_related("cuenta__mesa"))
    if not items:
        return None
    cuenta = items[0].cuenta
    ItemCuenta.objects.filter(venta=venta).update(venta=None)
    if cuenta.estado != Cuenta.Estado.ABIERTA:
        ocupada = cuenta.mesa_id and Cuenta.objects.filter(mesa_id=cuenta.mesa_id, estado=Cuenta.Estado.ABIERTA).exists()
        if ocupada:  # la mesa ya tiene otros clientes: queda como cuenta aparte
            cuenta.nombre = f"Mesa {cuenta.mesa.nombre} (cobro anulado)"[:60]
            cuenta.mesa = None
        cuenta.estado = Cuenta.Estado.ABIERTA
        cuenta.cerrada_en = None
        cuenta.save(update_fields=["estado", "cerrada_en", "mesa", "nombre"])
    return cuenta


def cobrar(cuenta, cajero, pagos, item_ids=None, propina=0, cliente_nombre="", cliente_documento="", nota="", token=None,
           cliente_id=None, puede_fiar=False, puede_exceder_limite=False, descuento=0, descuento_motivo="", descuento_por=None,
           liberar=True):
    """Cobra todo lo pendiente (o solo los ítems elegidos, para dividir la cuenta) creando una venta normal.

    - Lo cobrado que aún no se había enviado a cocina se envía en ese momento (nunca se cobra algo que cocina no sabe).
      La hora de ese envío queda en `venta.enviado_cocina` (para la comanda), o None.
    - Si ya no queda nada por cobrar y `liberar`, la cuenta se cierra y la mesa queda libre. Si no, la mesa queda
      "pagada": los clientes siguen ahí (o esperan su comida) y se libera después con `liberar_mesa`.
    - `item_ids`: [id, ...] o [{"id", "cantidad"}]: de una línea de 4 gaseosas se puede cobrar 1."""
    _abierta(cuenta)
    with transaction.atomic():  # si el cobro falla, las líneas separadas vuelven a quedar como estaban
        pendientes = _pendientes(cuenta, item_ids)
        for it in pendientes:
            if it.pk is None:  # solo algunas unidades: se separan en otra línea, y esa es la que se cobra
                it.save()
        return _cobrar(cuenta, cajero, pendientes, pagos, propina, cliente_nombre, cliente_documento, nota, token, cliente_id,
                       puede_fiar, puede_exceder_limite, descuento, descuento_motivo, descuento_por, liberar)


def _cobrar(cuenta, cajero, pendientes, pagos, propina, cliente_nombre, cliente_documento, nota, token, cliente_id,
            puede_fiar, puede_exceder_limite, descuento, descuento_motivo, descuento_por, liberar):
    from ventas.servicios import VentaInvalida, registrar_venta

    ids = [i.pk for i in pendientes]
    enviado = {}

    def marcar(venta):
        n = ItemCuenta.objects.select_for_update().filter(pk__in=ids, venta__isnull=True, anulado=False).update(venta=venta)
        if n != len(ids):
            raise VentaInvalida("Alguien cambió esta cuenta mientras cobrabas. Revísala y vuelve a intentar.")
        ahora = timezone.now()
        if ItemCuenta.objects.filter(pk__in=ids, enviado_en__isnull=True).update(enviado_en=ahora):
            enviado["en"] = ahora
            encolar_comandas(cuenta, ahora)
        if liberar and not ItemCuenta.objects.filter(cuenta=cuenta, anulado=False, venta__isnull=True).exists():
            Cuenta.objects.filter(pk=cuenta.pk).update(estado=Cuenta.Estado.COBRADA, cerrada_en=ahora)

    try:
        venta = registrar_venta(
            cajero, _items_venta(pendientes),
            pagos, cliente_nombre=cliente_nombre, cliente_documento=cliente_documento, nota=(nota or cuenta.titulo)[:200],
            token=token, puede_cambiar_precio=True, puede_descontar=descuento_por is not None, propina=propina, atendio=cuenta.mozo,
            despues=marcar, descuento=descuento, descuento_motivo=descuento_motivo, descuento_por=descuento_por,
            desde_pedido=True, cliente_id=cliente_id, puede_fiar=puede_fiar, puede_exceder_limite=puede_exceder_limite)
    except VentaInvalida as e:
        raise MesaError(str(e))
    venta.enviado_cocina = enviado.get("en")
    return venta


def elegidos(lista):
    """Lo marcado al dividir: [id, ...] o [{"id": id, "cantidad": "1"}, ...] -> {id: cantidad o None (todo)}."""
    res = {}
    for x in lista or []:
        if isinstance(x, dict):
            pk, cant = x.get("id"), x.get("cantidad")
        else:
            pk, cant = x, None
        try:
            pk = int(pk)
            cant = Decimal(str(cant)) if cant not in (None, "") else None
        except (TypeError, ValueError, ArithmeticError):
            raise MesaError("Datos no válidos.")
        if cant is not None and (not cant.is_finite() or cant <= 0):
            raise MesaError("Cantidad no válida.")
        res[pk] = cant
    return res


def _pendientes(cuenta, item_ids=None):
    """Lo que se va a cobrar. Si de una línea se marcan solo algunas unidades, esa línea se separa: la que se devuelve
    es nueva (sin guardar) y la original queda con el resto (ya guardada; usar dentro de una transacción)."""
    pendientes = list(cuenta.por_cobrar())
    elegido = elegidos(item_ids)
    if elegido:
        pendientes = [i for i in pendientes if i.pk in elegido]
        for n, it in enumerate(pendientes):
            cant = elegido[it.pk]
            if cant is not None and cant < it.cantidad:
                pendientes[n] = _separar(it, cant)
    if not pendientes:
        raise MesaError("No hay nada por cobrar.")
    return pendientes


def _items_venta(pendientes):
    """Lo pedido, como líneas de venta: con el precio y la hora en que se pidió (para las promociones por horario)."""
    return [{"variante": i.variante_id, "cantidad": str(i.cantidad), "precio": str(i.precio), "opciones_foto": i.opciones,
             "momento": i.creado.isoformat(), "cortesia": {"motivo": i.cortesia_motivo, "por": i.cortesia_por_id} if i.cortesia else None}
            for i in pendientes]


def cotizar(cuenta, item_ids=None):
    """Lo que se cobraría con las promociones: (líneas, total). No guarda nada."""
    from ventas.servicios import VentaInvalida, armar_lineas

    try:
        with transaction.atomic():  # separar unidades guarda la línea original: aquí solo se calcula, se deshace
            res = armar_lineas(_items_venta(_pendientes(cuenta, item_ids)), desde_pedido=True, puede_cambiar_precio=True)
            transaction.set_rollback(True)
        return res
    except VentaInvalida as e:
        raise MesaError(str(e))


def mozos_disponibles():
    """Usuarios activos que pueden atender mesas (para pasarles una mesa)."""
    from django.contrib.auth import get_user_model

    from core.permisos import puede

    return [u for u in get_user_model().objects.filter(is_active=True).order_by("first_name", "username") if puede(u, "mesas.atender")]


def pasar_mozo(cuenta, nuevo, usuario):
    """Cambio de turno: la mesa pasa a otro mozo. Lo ya pedido sigue diciendo quién lo pidió; la venta, al cobrar, cuenta
    para el mozo que tenga la mesa en ese momento."""
    from core.bitacora import anotar

    _abierta(cuenta)
    if nuevo is None or nuevo not in mozos_disponibles():
        raise MesaError("Elige un mozo que pueda atender mesas.")
    if nuevo.pk == cuenta.mozo_id:
        return cuenta
    antes = cuenta.mozo
    with transaction.atomic():
        cuenta.mozo = nuevo
        cuenta.save(update_fields=["mozo"])
        anotar("mesa.mozo", f"{cuenta.titulo} pasó de {antes.get_full_name() or antes.username} a {nuevo.get_full_name() or nuevo.username}",
               objeto=cuenta, usuario=usuario)
    return cuenta


def falta_de_cocina(items):
    """¿Algo de estos platos todavía no sale de cocina? (sin enviar, o enviado y no marcado listo con pantalla de cocina)"""
    from core.models import Ajustes

    con_pantalla = Ajustes.cargar().cocina_pantalla
    return any(not i.anulado and (not i.enviado_en or (con_pantalla and not i.listo_en)) for i in items)


def liberar_mesa(cuenta):
    """Cierra una cuenta ya pagada: los clientes se fueron y la mesa queda libre."""
    _abierta(cuenta)
    if cuenta.por_cobrar().exists():
        raise MesaError("Todavía hay productos por cobrar. Cóbralos o quítalos antes de liberar la mesa.")
    if not cuenta.items.filter(anulado=False, venta__isnull=False).exists():
        raise MesaError("Esta cuenta no tiene nada cobrado.")
    cuenta.estado = Cuenta.Estado.COBRADA
    cuenta.cerrada_en = timezone.now()
    cuenta.save(update_fields=["estado", "cerrada_en"])
