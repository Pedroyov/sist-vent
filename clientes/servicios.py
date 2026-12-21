"""Clientes, fiado y pagos de deudas."""
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from django.db import IntegrityError, transaction
from django.db.models import DecimalField, OuterRef, Subquery, Sum, Value
from django.db.models.functions import Coalesce
from django.utils import timezone

from .documentos import adivinar_tipo, validar
from .models import CERO, Abono, Cliente


class ClienteError(Exception):
    pass


def modulo_activo():
    from core.permisos import modulos_activos

    return "clientes" in modulos_activos()


def con_saldo(qs=None):
    """Clientes con el saldo calculado en la base de datos (para listas y totales)."""
    from ventas.models import MetodoPago, Pago, Venta

    qs = qs if qs is not None else Cliente.objects.all()
    dec = DecimalField(max_digits=14, decimal_places=2)
    fiado = (Pago.objects.filter(venta__cliente=OuterRef("pk"), venta__estado=Venta.Estado.PAGADA, metodo=MetodoPago.CREDITO)
             .values("venta__cliente").annotate(t=Sum("monto")).values("t"))
    abonos = Abono.objects.filter(cliente=OuterRef("pk"), anulado=False).values("cliente").annotate(t=Sum("monto")).values("t")
    return qs.annotate(fiado=Coalesce(Subquery(fiado, output_field=dec), Value(CERO), output_field=dec),
                       abonado=Coalesce(Subquery(abonos, output_field=dec), Value(CERO), output_field=dec))


def total_por_cobrar():
    total = CERO
    for c in con_saldo(Cliente.objects.all()).values("fiado", "abonado"):
        total += c["fiado"] - c["abonado"]
    return total.quantize(Decimal("0.01"))


def resolver_cliente(cliente_id=None, nombre="", documento="", crear=True):
    """El cliente de una venta: el elegido de la lista, o uno que se encuentra/crea por su DNI/RUC o por su nombre."""
    if cliente_id:
        c = Cliente.objects.filter(pk=cliente_id, activo=True).first()
        if c is None:
            raise ClienteError("Ese cliente ya no existe o está desactivado.")
        return c
    nombre = " ".join(str(nombre or "").split())[:150]
    tipo = adivinar_tipo(documento)
    if tipo:
        numero, error = validar(tipo, documento)
        if error:
            raise ClienteError(error)
        c = Cliente.objects.filter(tipo_documento=tipo, numero_documento=numero).first()
        if c or not crear:
            return c
        if not nombre:
            raise ClienteError("Escribe el nombre del cliente junto con su DNI/RUC.")
        try:
            with transaction.atomic():
                return Cliente.objects.create(tipo_documento=tipo, numero_documento=numero, nombre=nombre)
        except IntegrityError:
            return Cliente.objects.get(tipo_documento=tipo, numero_documento=numero)
    if str(documento or "").strip():
        raise ClienteError("El documento debe ser un DNI (8 dígitos) o un RUC (11 dígitos).")
    if nombre:
        c = Cliente.objects.filter(nombre__iexact=nombre, numero_documento="").first()
        if c or not crear:
            return c
        return Cliente.objects.create(tipo_documento=Cliente.TipoDocumento.SIN, nombre=nombre)
    return None


INCOBRABLE = "INC"  # «método» de un Abono que no es dinero: deuda que el negocio da por perdida
A_SALDO = "SAF"  # «método» de un Abono negativo: lo pagado de una venta al fiado que se anuló pasa a saldo a favor


def plazo(cliente, general=None):
    """Días que tiene el cliente para pagar cada fiado (0 = no vence): el suyo o el general del negocio."""
    if cliente.dias_credito is not None:
        return cliente.dias_credito
    if general is None:
        from core.models import Ajustes

        general = Ajustes.cargar().dias_fiado
    return general


def _deudas_lote(clientes, hoy=None):
    """Cuenta corriente de varios clientes con pocas consultas: {cliente_id: [filas]}. Cada venta al fiado con lo que falta
    pagar; los pagos se aplican primero a lo más antiguo. Vence a los días de plazo del cliente; si la venta tiene factura
    al crédito, mandan sus cuotas."""
    from datetime import date, timedelta

    from core.models import Ajustes
    from ventas.models import MetodoPago, Pago, Venta

    hoy = hoy or timezone.localdate()
    clientes = {c.pk: c for c in clientes}
    if not clientes:
        return {}
    general = Ajustes.cargar().dias_fiado
    por_venta = {}
    for p in (Pago.objects.filter(venta__cliente_id__in=list(clientes), metodo=MetodoPago.CREDITO, venta__estado=Venta.Estado.PAGADA)
              .select_related("venta").order_by("venta__fecha", "venta_id")):
        por_venta.setdefault(p.venta_id, {"venta": p.venta, "monto": CERO})["monto"] += p.monto
    comprobantes = {}
    try:
        from facturacion.models import Comprobante

        for c in (Comprobante.objects.filter(venta_id__in=list(por_venta)).exclude(tipo=Comprobante.Tipo.NOTA_CREDITO)
                  .exclude(estado=Comprobante.Estado.RECHAZADO)):
            comprobantes[c.venta_id] = c
    except LookupError:
        pass
    disponible = {r["cliente"]: (r["t"] or CERO).quantize(Decimal("0.01")) for r in Abono.objects.filter(cliente_id__in=list(clientes), anulado=False)
                  .values("cliente").annotate(t=Sum("monto"))}
    resultado = {pk: [] for pk in clientes}
    for vid, d in por_venta.items():
        cid = d["venta"].cliente_id
        pagado = min(disponible.get(cid) or CERO, d["monto"])
        disponible[cid] = (disponible.get(cid) or CERO) - pagado
        pendiente = d["monto"] - pagado
        c = comprobantes.get(vid)
        cuotas = c.cuotas if c and c.al_credito else []
        vencido, atraso, cubre, vence = CERO, 0, pagado, None
        if cuotas:
            for q in cuotas:
                monto, fecha = Decimal(q["monto"]), date.fromisoformat(q["fecha"])
                falta = max(CERO, monto - cubre)
                cubre = max(CERO, cubre - monto)
                if falta and vence is None:
                    vence = fecha
                if falta and fecha < hoy:
                    vencido += falta
                    atraso = max(atraso, (hoy - fecha).days)
        else:
            dias_ = plazo(clientes[cid], general)
            if dias_:
                vence = timezone.localtime(d["venta"].fecha).date() + timedelta(days=dias_)
                if pendiente > 0 and vence < hoy:
                    vencido, atraso = pendiente, (hoy - vence).days
        resultado[cid].append({**d, "pagado": pagado, "pendiente": pendiente, "comprobante": c, "vence": vence,
                               "vencido": vencido, "dias_atraso": atraso})
    return resultado


def deudas(cliente, hoy=None):
    return _deudas_lote([cliente], hoy)[cliente.pk]


def vencido(cliente):
    return sum((f["vencido"] for f in deudas(cliente)), CERO)


def vencidos(clientes=None, hoy=None):
    """{cliente_id: {"monto": vencido, "dias": mayor atraso}} de los clientes con algo vencido (por defecto, todos los que deben)."""
    if clientes is None:
        from django.db.models import F

        clientes = list(con_saldo().filter(fiado__gt=F("abonado")))
    resultado = {}
    for cid, filas in _deudas_lote(clientes, hoy).items():
        monto = sum((f["vencido"] for f in filas), CERO)
        if monto > 0:
            resultado[cid] = {"monto": monto, "dias": max(f["dias_atraso"] for f in filas)}
    return resultado


def validar_fiado(cliente, monto, puede_fiar, puede_exceder):
    if not monto:
        return
    if not modulo_activo():
        raise ClienteError("El fiado no está activado.")
    if not puede_fiar:
        raise ClienteError("No tienes permiso para vender al fiado.")
    if cliente is None:
        raise ClienteError("Para fiar, elige o escribe el cliente.")
    limite = cliente.limite  # el suyo o el general
    if limite and puede_exceder and cliente.saldo + monto > limite:
        from core.bitacora import anotar  # va dentro de la transacción de la venta: si la venta no se hace, no queda

        anotar("fiado.sobre_limite", f"Fiado de S/ {monto:.2f} a {cliente}, que ya debía S/ {cliente.saldo:.2f} (límite S/ "
               f"{limite:.2f})", objeto=cliente)
    if limite and not puede_exceder:
        saldo = cliente.saldo
        if saldo + monto > limite:
            raise ClienteError(f"{cliente.nombre} ya debe S/ {saldo:.2f} y su límite es S/ {limite:.2f}. "
                               f"Puede fiársele hasta S/ {max(CERO, limite - saldo):.2f}.")
    atrasado = vencido(cliente)
    if atrasado and not puede_exceder:
        raise ClienteError(f"{cliente.nombre} tiene S/ {atrasado:.2f} vencido sin pagar. No se le puede fiar más sin el permiso "
                           "de pasar el límite: que primero pague lo vencido.")
    if atrasado:
        from core.bitacora import anotar

        anotar("fiado.con_vencido", f"Fiado de S/ {monto:.2f} a {cliente}, que tenía S/ {atrasado:.2f} vencido", objeto=cliente)


def registrar_abono(cliente, monto, metodo, usuario, nota="", referencia=""):
    from caja.servicios import CajaError, bloquear_abierta, sesion_para_vender
    from ventas.models import MetodoPago

    try:
        monto = Decimal(str(monto)).quantize(Decimal("0.01"))
    except (InvalidOperation, TypeError):
        raise ClienteError("Monto no válido.")
    if monto <= 0:
        raise ClienteError("El monto debe ser mayor que cero.")
    from core.models import Ajustes
    from ventas.models import NO_ES_DINERO

    if metodo not in MetodoPago.values or metodo in NO_ES_DINERO or metodo not in Ajustes.cargar().metodos_aceptados:
        raise ClienteError("Método de pago no válido.")
    from ventas.servicios import falta_operacion

    if error := falta_operacion(metodo, referencia):
        raise ClienteError(error)
    try:
        sesion = sesion_para_vender(usuario)
    except CajaError as e:
        raise ClienteError(str(e))
    with transaction.atomic():
        try:
            bloquear_abierta(sesion)
        except CajaError as e:
            raise ClienteError(str(e))
        Cliente.objects.select_for_update().get(pk=cliente.pk)  # evita dos pagos a la vez sobre la misma deuda
        saldo = cliente.saldo
        if monto > saldo:
            raise ClienteError(f"{cliente.nombre} solo debe S/ {saldo:.2f}.")
        abono = Abono.objects.create(cliente=cliente, monto=monto, metodo=metodo, usuario=usuario, sesion_caja=sesion,
                                     nota=str(nota or "")[:200], referencia=str(referencia or "")[:60])
        from .saldo import ganar_por_pago

        ganar_por_pago(abono)  # función Monedero: lo fiado da monedero cuando se paga
        return abono


def marcar_incobrable(cliente, monto, motivo, usuario):
    """El negocio da por perdida (toda o parte de) la deuda: deja de salir como pendiente, sin mover la caja.
    Lo que hace el contador con esa pérdida es aparte."""
    motivo = " ".join(str(motivo or "").split())[:200]
    if not motivo:
        raise ClienteError("Indica el motivo.")
    try:
        monto = Decimal(str(monto)).quantize(Decimal("0.01"))
    except (InvalidOperation, TypeError):
        raise ClienteError("Monto no válido.")
    with transaction.atomic():
        Cliente.objects.select_for_update().get(pk=cliente.pk)
        saldo = cliente.saldo
        if monto <= 0 or monto > saldo:
            raise ClienteError(f"El monto tiene que ser mayor que cero y hasta S/ {saldo:.2f}.")
        a = Abono.objects.create(cliente=cliente, monto=monto, metodo=INCOBRABLE, usuario=usuario, nota=f"Incobrable: {motivo}"[:200])
        from core.bitacora import anotar

        anotar("fiado.incobrable", f"S/ {monto:.2f} de {cliente} marcados incobrables: {motivo}", objeto=cliente, usuario=usuario)
        return a


def anular_abono(abono, usuario, motivo):
    from caja.servicios import CajaError, devolver_efectivo
    from ventas.models import MetodoPago

    motivo = " ".join(str(motivo or "").split())[:200]
    if not motivo:
        raise ClienteError("Indica el motivo.")
    with transaction.atomic():
        a = Abono.objects.select_for_update(of=("self",)).select_related("sesion_caja").get(pk=abono.pk)
        if a.anulado:
            raise ClienteError("Ese pago ya estaba anulado.")
        if a.metodo == A_SALDO:
            raise ClienteError("Eso no es un pago: es lo que pasó a saldo a favor al anular una venta.")
        if a.metodo == MetodoPago.EFECTIVO:  # si su caja ya cerró, sale de la caja abierta de quien anula
            try:
                devolver_efectivo(a.sesion_caja, a.monto, usuario, f"Anulación del pago {a.numero} de {a.cliente}: {motivo}")
            except CajaError as e:
                raise ClienteError(str(e))
        a.anulado, a.anulado_en, a.anulado_por, a.motivo_anulacion = True, timezone.now(), usuario, motivo
        a.save(update_fields=["anulado", "anulado_en", "anulado_por", "motivo_anulacion"])
        from .models import MovimientoSaldo
        from .saldo import quitar

        ganado = sum((m.monto for m in MovimientoSaldo.objects.filter(abono=a, tipo=MovimientoSaldo.Tipo.MONEDERO)), Decimal("0"))
        quitar(a.cliente_id, ganado, usuario, f"Pago {a.numero} anulado")
        from core.bitacora import anotar

        anotar("fiado.pago_anulado", f"Pago {a.numero} de {a.cliente} por S/ {a.monto:.2f} anulado: {motivo}", objeto=a, usuario=usuario)
    return a


def estado_de_cuenta(cliente, limite=200):
    """Movimientos en orden: ventas al fiado (+) y pagos (−), con el saldo acumulado."""
    from ventas.models import MetodoPago, Pago, Venta

    movs = []
    for p in (Pago.objects.filter(venta__cliente=cliente, metodo=MetodoPago.CREDITO, venta__estado=Venta.Estado.PAGADA)
              .select_related("venta")):
        movs.append({"fecha": p.venta.fecha, "tipo": "fiado", "detalle": f"Venta {p.venta.numero_str}", "monto": p.monto,
                     "venta": p.venta})
    for a in cliente.abonos.filter(anulado=False):
        movs.append({"fecha": a.fecha, "tipo": "pago", "detalle": f"Pago {a.numero} · {a.get_metodo_display()}", "monto": -a.monto,
                     "abono": a})
    movs.sort(key=lambda m: m["fecha"])
    saldo = CERO
    for m in movs:
        saldo += m["monto"]
        m["saldo"] = saldo
    return list(reversed(movs))[:limite]


# --- Cliente por celular: una sola forma para todo el sistema ------------------------------
# Delivery, Reservas, Citas (y lo que venga) buscan y registran al cliente con estas funciones,
# y la ficha del cliente muestra todo lo que hizo en el negocio.

def digitos(telefono):
    return "".join(c for c in str(telefono or "") if c.isdigit())


def _filtro_tel(campo, telefono):
    """Compara por los últimos 9 dígitos (987654321 = +51 987 654 321)."""
    d = digitos(telefono)
    return {f"{campo}__endswith": d[-9:]} if len(d) >= 6 else None


def por_celular(telefono):
    """El cliente registrado con ese celular (o None)."""
    f = _filtro_tel("telefono", telefono)
    return Cliente.objects.filter(activo=True, **f).order_by("-pk").first() if f else None


def recordar(nombre, telefono, direccion="", origen="", cliente=None):
    """Con el módulo Clientes: busca al cliente por celular o lo registra, y guarda su última dirección.
    Lo usan el delivery, las reservas, las citas… Sin el módulo (o sin celular) devuelve el cliente dado o None."""
    tel = "".join(c for c in str(telefono or "") if c.isdigit() or c == "+")[:20]
    if not modulo_activo() or len(digitos(tel)) < 6:
        return cliente
    cli = cliente if cliente is not None and digitos(cliente.telefono)[-9:] == digitos(tel)[-9:] else None
    cli = cli or por_celular(tel)
    nombre = " ".join(str(nombre or "").split())[:150]
    if cli is None:
        if not nombre:
            return None
        return Cliente.objects.create(tipo_documento=Cliente.TipoDocumento.SIN, nombre=nombre, telefono=tel, direccion=direccion or "",
                                      nota=f"Cliente de {origen}" if origen else "")
    cambios = []
    if direccion and cli.direccion != direccion:
        cli.direccion = direccion  # la última dirección queda para la próxima
        cambios.append("direccion")
    if not cli.telefono:
        cli.telefono = tel
        cambios.append("telefono")
    if cambios:
        cli.save(update_fields=cambios)
    return cli


def historial(telefono=None, cliente=None):
    """Todo lo que este cliente hizo en el negocio, por su celular (y su ficha, si está registrado).

    Sirve igual con o sin el módulo Clientes: busca en los pedidos, reservas y citas por el celular."""
    from core.permisos import modulos_activos

    cliente = cliente or (por_celular(telefono) if telefono else None)
    telefono = telefono or (cliente.telefono if cliente else "")
    modulos = modulos_activos()
    datos = {"nombre": cliente.nombre if cliente else "", "cliente_id": cliente.pk if cliente else None,
             "pedidos": 0, "reservas": 0, "llego": 0, "citas": 0, "no_vino": 0, "no_vino_reservas": 0, "no_vino_citas": 0}
    if cliente is not None:
        datos["direccion"] = cliente.direccion
        datos["compras"] = cliente.ventas.count()
        saldo = cliente.saldo
        if saldo > 0:
            datos["debe"] = f"{saldo:.2f}"
    ultimos = []  # (fecha, nombre) de lo más reciente, para proponer el nombre
    if "delivery" in modulos:
        from mesas.models import Cuenta

        f = _filtro_tel("telefono", telefono)
        if f:
            qs = Cuenta.objects.filter(tipo=Cuenta.Tipo.DELIVERY, **f).exclude(estado=Cuenta.Estado.ANULADA)
            datos["pedidos"] = qs.count()
            ultimo = qs.order_by("-abierta_en").first()
            if ultimo:
                from mesas.models import SIN_DIRECCION

                dir_ultimo = "" if ultimo.direccion == SIN_DIRECCION else ultimo.direccion
                misma = not datos.get("direccion") or datos["direccion"] == dir_ultimo
                if not datos.get("direccion"):
                    datos["direccion"] = dir_ultimo
                datos["referencia"] = ultimo.referencia
                if ultimo.ubicacion and misma:
                    datos["ubicacion"] = ultimo.ubicacion  # la ubicación exacta de la vez pasada (si sigue la misma dirección)
                ultimos.append((ultimo.abierta_en, ultimo.nombre))
    if "reservas" in modulos:
        from reservas.models import Reserva

        f = _filtro_tel("telefono", telefono)
        if f:
            qs = Reserva.objects.filter(**f)
            datos["reservas"] = qs.count()
            datos["llego"] = qs.filter(estado=Reserva.Estado.LLEGO).count()
            datos["no_vino_reservas"] = qs.filter(estado=Reserva.Estado.NO_VINO).count()
            ultima = qs.order_by("-fecha", "-hora").first()
            if ultima:
                ultimos.append((ultima.momento, ultima.nombre))
    if "citas" in modulos:
        from collections import Counter

        from citas.models import Cita
        from personal.models import Persona

        f = _filtro_tel("telefono", telefono)
        if f:
            qs = Cita.objects.filter(**f)
            datos["citas"] = qs.count()
            datos["no_vino_citas"] = qs.filter(estado=Cita.Estado.NO_VINO).count()
            ultima = qs.order_by("-fecha", "-inicio").first()
            if ultima:
                ultimos.append((ultima.momento, ultima.nombre))
            veces = Counter(qs.filter(estado__in=Cita.OCUPAN).values_list("profesional_id", flat=True))
            if veces:
                pid, n = veces.most_common(1)[0]
                p = Persona.objects.filter(pk=pid, activo=True).first()
                if p:
                    datos["preferido"] = {"id": p.pk, "nombre": p.nombre, "veces": n, "de": sum(veces.values())}
    if "pedidos" in modulos or "ordenes" in modulos:
        from encargos.models import Encargo

        f = _filtro_tel("telefono", telefono)
        if f:
            qs = Encargo.objects.filter(**f).exclude(estado=Encargo.Estado.CANCELADO)
            datos["encargos"] = qs.count()
            ultimo = qs.order_by("-creado").first()
            if ultimo:
                ultimos.append((ultimo.creado, ultimo.nombre))
    datos["no_vino"] = datos["no_vino_reservas"] + datos["no_vino_citas"]
    if not datos["nombre"] and ultimos:
        datos["nombre"] = max(ultimos, key=lambda x: x[0])[1]
    datos["conocido"] = bool(cliente or datos["pedidos"] or datos["reservas"] or datos["citas"] or datos.get("encargos"))
    return datos


# --- Clientes que dejaron de venir --------------------------------------------------------------------------------

def dejaron_de_venir(dias=60, hoy=None, limite=300):
    """Clientes que venían (2 veces o más) y no vuelven hace `dias` o más (hasta un año): para invitarlos a volver.
    Su última visita sale de todo el sistema: compras, citas atendidas, ingresos al gimnasio o paquete, pedidos y reservas.
    Devuelve [{cliente, ultima, que, dias, veces, gastado}], los que se fueron hace menos primero."""
    from django.db.models import Count, Max, Q

    hoy = hoy or timezone.localdate()
    fuentes = []  # (qs con cliente_id, campo de fecha, qué fue)
    from ventas.models import Venta

    fuentes.append((Venta.objects.exclude(estado=Venta.Estado.ANULADA).filter(cliente__isnull=False), "cliente_id", "fecha", "Compra"))
    from citas.models import Cita

    fuentes.append((Cita.objects.filter(estado=Cita.Estado.ATENDIDA, cliente__isnull=False), "cliente_id", "fecha", "Cita"))
    from cobranzas.models import Asistencia

    fuentes.append((Asistencia.objects.all(), "inscripcion__cliente_id", "fecha", "Ingreso"))
    from encargos.models import Encargo

    fuentes.append((Encargo.objects.exclude(tipo=Encargo.Tipo.COTIZACION).filter(cliente__isnull=False), "cliente_id", "creado", "Pedido"))
    from reservas.models import Reserva

    fuentes.append((Reserva.objects.filter(estado=Reserva.Estado.LLEGO, cliente__isnull=False), "cliente_id", "fecha", "Reserva"))

    datos = {}  # cliente_id: [última fecha, qué, veces]
    for qs, campo, fecha, que in fuentes:
        for fila in qs.values(campo).annotate(ultima=Max(fecha), n=Count("pk")):
            u = fila["ultima"]
            if u is None:
                continue
            u = timezone.localtime(u).date() if hasattr(u, "hour") else u
            d = datos.setdefault(fila[campo], [u, que, 0])
            if u > d[0]:
                d[0], d[1] = u, que
            d[2] = max(d[2], fila["n"])
    desde, hasta = hoy - timedelta(days=365), hoy - timedelta(days=dias)
    ids = [k for k, (u, _, n) in datos.items() if n >= 2 and desde <= u <= hasta]
    gastado = dict(Venta.objects.exclude(estado=Venta.Estado.ANULADA).filter(cliente_id__in=ids).values_list("cliente_id")
                   .annotate(t=Sum("total")))
    salida = []
    for c in Cliente.objects.filter(pk__in=ids, activo=True):
        u, que, n = datos[c.pk]
        salida.append({"cliente": c, "ultima": u, "que": que, "dias": (hoy - u).days, "veces": n, "gastado": gastado.get(c.pk) or CERO})
    salida.sort(key=lambda x: x["dias"])
    return salida[:limite]


def mensaje_volver(cliente, enlace=""):
    """WhatsApp para invitarlo a volver (con el enlace de la página para reservar, si el negocio la usa)."""
    from core.models import Ajustes

    nombre = cliente.nombre.split()[0].capitalize() if cliente.nombre else ""
    texto = (f"Hola{' ' + nombre if nombre else ''}, ¡te extrañamos en {Ajustes.cargar().nombre_mostrar}! Hace tiempo que no te vemos. "
             "Cuando quieras, aquí estamos.")
    return texto + (f"\nPuedes reservar aquí: {enlace}" if enlace else "")


# --- Buscador de clientes (sugerencias mientras se escribe, en todo el sistema) -----------------------------------

def buscar_clientes(q, qs=None):
    """Clientes registrados que coinciden con lo escrito: cada palabra en el nombre, o el DNI/RUC que empieza así,
    o los dígitos en el celular. Lo usan el cobro, Inscribir y las sugerencias."""
    from django.db.models import Q

    qs = Cliente.objects.filter(activo=True) if qs is None else qs
    for palabra in str(q or "").split():
        f = Q(nombre__icontains=palabra) | Q(numero_documento__startswith=palabra)
        d = digitos(palabra)
        if len(d) >= 4 and len(d) == len(palabra.replace("+", "")):
            f |= Q(telefono__contains=d)
        qs = qs.filter(f)
    return qs


def _registros(de):
    """(queryset, campo de fecha, «cita»/«citas», con dirección) de lo que guarda cada pantalla, o None."""
    if de == "citas":
        from citas.models import Cita
        from citas.servicios import SIN_NOMBRE

        return Cita.objects.exclude(nombre=SIN_NOMBRE), "fecha", ("cita", "citas"), False
    if de == "reservas":
        from reservas.models import Reserva

        return Reserva.objects.all(), "fecha", ("reserva", "reservas"), False
    if de in ("pedidos", "ordenes", "cotizaciones", "encargos"):
        from encargos.models import Encargo

        return Encargo.objects.all(), "creado", ("pedido", "pedidos"), False
    if de == "delivery":
        from mesas.models import Cuenta

        return Cuenta.objects.filter(tipo=Cuenta.Tipo.DELIVERY).exclude(estado=Cuenta.Estado.ANULADA), "abierta_en", ("pedido", "pedidos"), True
    return None


def sugerencias(q, de="", limite=8):
    """Lo que se parece a lo escrito (3 letras o 4 dígitos), para elegir y no volver a escribirlo:
    primero los clientes registrados (con el módulo Clientes), luego quienes ya vinieron a esa pantalla sin estar
    registrados (sus citas, reservas, pedidos). Una sola fila por celular. [{"id", "n", "tel", "dir", "pista"}]."""
    from django.db.models import Count, Max, Q

    q = " ".join(str(q or "").split())[:60]
    d = digitos(q)
    if len(q.replace(" ", "")) < 3 or (d and d == q.replace(" ", "").replace("+", "") and len(d) < 4):
        return []
    salida, vistos = [], set()

    def clave(nombre, tel):
        return digitos(tel)[-9:] or "n:" + nombre.lower()

    reg = _registros(de)
    if modulo_activo():
        for c in buscar_clientes(q).order_by("nombre")[:limite]:
            salida.append({"id": c.pk, "n": c.nombre, "tel": c.telefono, "dir": c.direccion, "pista": c.documento if c.numero_documento else ""})
            vistos.add(clave(c.nombre, c.telefono))
        if reg and salida:  # cuántas veces vino a esta pantalla (por su ficha o por su celular, como el historial)
            qs, fecha, (uno, varios), _ = reg
            for s in salida:
                f = Q(cliente_id=s["id"])
                if len(digitos(s["tel"])) >= 6:
                    f |= Q(telefono__endswith=digitos(s["tel"])[-9:])
                f = qs.filter(f).aggregate(n=Count("pk"), u=Max(fecha))
                if f["n"]:
                    u = timezone.localtime(f["u"]).date() if hasattr(f["u"], "hour") else f["u"]
                    s["pista"] = f"{f['n']} {uno if f['n'] == 1 else varios}, última {u:%d/%m/%Y}"
    if reg and len(salida) < limite:  # quienes vinieron sin estar registrados (o sin el módulo Clientes)
        qs, fecha, (uno, varios), con_dir = reg
        if modulo_activo():
            qs = qs.filter(cliente__isnull=True)
        filtro = Q()
        for palabra in q.split():
            f = Q(nombre__icontains=palabra)
            dp = digitos(palabra)
            if len(dp) >= 4:
                f |= Q(telefono__contains=dp)
            filtro &= f
        campos = ["nombre", "telefono", fecha] + (["direccion"] if con_dir else [])
        grupos = {}
        for r in qs.filter(filtro).order_by(f"-{fecha}").values(*campos)[:200]:
            k = clave(r["nombre"], r["telefono"])
            if k in vistos:
                continue
            g = grupos.setdefault(k, {"r": r, "n": 0})
            g["n"] += 1
        for g in list(grupos.values())[: limite - len(salida)]:
            r, n = g["r"], g["n"]
            u = r[fecha]
            u = timezone.localtime(u).date() if hasattr(u, "hour") else u
            dire = r.get("direccion", "")
            from mesas.models import SIN_DIRECCION

            salida.append({"id": None, "n": r["nombre"], "tel": r["telefono"], "dir": "" if dire == SIN_DIRECCION else dire,
                           "pista": f"{n} {uno if n == 1 else varios}, última {u:%d/%m/%Y}"})
    return salida[:limite]


def attrs_sugerir(de, nombre="#id_nombre", tel="#id_telefono", dire=""):
    """Los atributos que encienden el buscador de cliente (static/js/cliente.js) en un campo de formulario."""
    from django.urls import reverse

    a = {"data-sugerir": f"{reverse('clientes:sugerir')}?de={de}", "data-nombre": nombre, "data-tel": tel}
    if dire:
        a["data-dir"] = dire
    return a


# --- Cumpleaños (para saludar por WhatsApp) -----------------------------------------------------------------------

def leer_cumpleanos(texto):
    """«15/3», «15/03» o «15-03» → (15, 3); vacío → None. ValueError si no es una fecha válida."""
    texto = (texto or "").strip().replace("-", "/").replace(".", "/")
    if not texto:
        return None
    try:
        dia, mes = (int(x) for x in texto.split("/")[:2])
        date(2000, mes, dia)  # 2000 es bisiesto: acepta el 29/02
    except (ValueError, TypeError):
        raise ValueError("Escríbelo como día/mes, por ejemplo 15/03.")
    return dia, mes


def _fecha_cumple(c, anio):
    from calendar import isleap

    dia = 28 if (c.cumple_mes, c.cumple_dia) == (2, 29) and not isleap(anio) else c.cumple_dia
    return date(anio, c.cumple_mes, dia)


def cumpleanos(desde=None, dias=0, personal=False):
    """Quiénes cumplen entre `desde` (hoy) y `dias` después: clientes activos o, con `personal`, el personal activo.
    [{persona, cliente (solo clientes), fecha, hoy, saludado}], por fecha."""
    desde = desde or timezone.localdate()
    hasta = desde + timedelta(days=dias)
    if personal:
        from personal.models import Persona

        qs = Persona.objects.filter(activo=True)
    else:
        qs = Cliente.objects.filter(activo=True)
    filas = []
    for c in qs.filter(cumple_dia__isnull=False, cumple_mes__isnull=False):
        for anio in {desde.year, hasta.year}:
            f = _fecha_cumple(c, anio)
            if desde <= f <= hasta:
                filas.append({"persona": c, "cliente": None if personal else c, "fecha": f, "hoy": f == desde,
                              "saludado": not personal and c.saludado_anio == f.year})
    return sorted(filas, key=lambda x: (x["fecha"], x["persona"].nombre.lower()))


def mensaje_cumple(persona, del_equipo=False):
    from core.models import Ajustes

    nombre = persona.nombre.split()[0].capitalize() if persona.nombre else ""
    negocio = Ajustes.cargar().nombre_mostrar
    if del_equipo:
        return f"¡Feliz cumpleaños{', ' + nombre if nombre else ''}! Gracias por ser parte de {negocio}. Que tengas un gran día."
    return f"¡Feliz cumpleaños{', ' + nombre if nombre else ''}! Te saluda todo el equipo de {negocio}. Te esperamos para celebrarlo."


def marcar_saludado(cliente, anio=None):
    cliente.saludado_anio = anio or timezone.localdate().year
    cliente.save(update_fields=["saludado_anio"])
