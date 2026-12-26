"""Tomar, cobrar adelantos, avanzar, entregar y cancelar encargos (pedidos y órdenes de servicio). Todo pasa por aquí."""
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.db.models import DecimalField, OuterRef, Q, Subquery, Sum, Value
from django.db.models.functions import Coalesce
from django.utils import timezone

from .models import CERO, Adelanto, Encargo, EncargoItem

E = Encargo.Estado
MAX_ITEMS = 60


class EncargoError(Exception):
    pass


def _monto(valor, campo="Monto", minimo=CERO):
    try:
        d = Decimal(str(valor).replace(",", ".").strip()).quantize(Decimal("0.01"))
    except (InvalidOperation, AttributeError, ValueError):
        raise EncargoError(f"{campo}: no es un número válido.")
    if not d.is_finite() or d < minimo:
        raise EncargoError(f"{campo}: valor no permitido.")
    return d


def _cantidad(valor):
    try:
        d = Decimal(str(valor).replace(",", ".").strip())
    except (InvalidOperation, AttributeError, ValueError):
        raise EncargoError("Cantidad no válida.")
    if not d.is_finite() or d <= 0 or d > 100000:
        raise EncargoError("La cantidad debe ser mayor que cero.")
    return d.quantize(Decimal("0.001"))


def con_adelantado(qs):
    """Anota `_adelantado` (lo adelantado vigente) para no consultar encargo por encargo."""
    suma = (Adelanto.objects.filter(encargo=OuterRef("pk"), anulado=False).values("encargo")
            .annotate(t=Sum("monto")).values("t"))
    return qs.annotate(_adelantado=Coalesce(Subquery(suma, output_field=DecimalField(max_digits=12, decimal_places=2)),
                                            Value(CERO), output_field=DecimalField(max_digits=12, decimal_places=2)))


def _items(items, vacio=False, puede_bajar=True, ya=None):
    """[{"variante", "cantidad", "precio", "detalle"}] → líneas validadas. El precio es el acordado con el cliente.
    `vacio`: se acepta sin líneas (orden de garantía: no se cobra nada)."""
    from productos.models import Variante

    if not items and vacio:
        return []
    if not items:
        raise EncargoError("Agrega al menos un producto o servicio.")
    if len(items) > MAX_ITEMS:
        raise EncargoError("Demasiados productos en un solo encargo.")
    ids = []
    for it in items:
        try:
            ids.append(int(it["variante"]))
        except (KeyError, TypeError, ValueError):
            raise EncargoError("Producto no válido.")
    variantes = Variante.objects.select_related("producto").in_bulk(ids)
    lineas = []
    for it, vid in zip(items, ids):
        v = variantes.get(vid)
        if v is None:
            raise EncargoError("Uno de los productos ya no existe. Recarga la página.")
        cantidad = _cantidad(it.get("cantidad") if it.get("cantidad") not in (None, "") else 1)  # 0 no es «1»
        if not v.producto.fraccionable and cantidad != cantidad.to_integral_value():
            raise EncargoError(f"{v.nombre_completo} se vende por unidades enteras.")
        precio = v.precio_venta if it.get("precio") in (None, "") else _monto(it["precio"], f"Precio de {v.nombre_completo}")
        if precio < v.precio_venta and not puede_bajar and precio < (ya or {}).get(v.pk, v.precio_venta):  # como en Vender: bajar el precio necesita permiso
            raise EncargoError(f"{v.nombre_completo} cuesta S/ {v.precio_venta:.2f}. Un precio menor lo pone quien tiene permiso de "
                               "cambiar precios (Administración).")
        lineas.append({"v": v, "cantidad": cantidad, "precio": precio, "lista": v.precio_venta, "subtotal": (precio * cantidad).quantize(Decimal("0.01")),
                       "detalle": " ".join(str(it.get("detalle") or "").split())[:150]})
    return lineas


def guardar(datos, items, usuario, encargo=None, tipo=Encargo.Tipo.PEDIDO, precios_aprobados=False):
    """Crea o cambia un encargo. `datos`: nombre, telefono, fecha_entrega, hora_entrega, nota, equipo, detalle, tecnico.
    Lo ya entregado o cancelado no se cambia; el total no puede quedar por debajo de lo adelantado."""
    from clientes.servicios import recordar

    nombre = " ".join(str(datos.get("nombre") or "").split())[:150]
    if not nombre:
        raise EncargoError("Escribe el nombre del cliente.")
    fecha = datos.get("fecha_entrega")
    if not fecha:
        raise EncargoError("Indica la fecha de entrega.")
    from core.permisos import puede

    ya = {}  # al editar, los precios que ya tenía (aprobados antes) se pueden dejar como están
    for i in (encargo.items.all() if encargo is not None else []):
        ya[i.variante_id] = min(ya.get(i.variante_id, i.precio), i.precio)
    lineas = _items(items, vacio=bool(encargo is not None and encargo.garantia_de_id),
                    puede_bajar=precios_aprobados or puede(usuario, "ventas.precio"), ya=ya)
    total = sum((l["subtotal"] for l in lineas), CERO)
    telefono = "".join(c for c in str(datos.get("telefono") or "") if c.isdigit() or c == "+")[:20]
    with transaction.atomic():
        if encargo is None:
            if fecha < timezone.localdate():
                raise EncargoError("La fecha de entrega ya pasó.")
            from ventas.models import Correlativo

            e = Encargo(tipo=tipo, creado_por=usuario, numero=Correlativo.siguiente(f"encargo_{tipo}"))
        else:
            e = Encargo.objects.select_for_update().get(pk=encargo.pk)
            if not e.abierto:
                raise EncargoError("Este encargo ya se cerró: no se puede cambiar.")
            if total < e.adelantado:
                raise EncargoError(f"El total no puede quedar por debajo de lo adelantado (S/ {e.adelantado:.2f}).")
        e.nombre, e.telefono, e.fecha_entrega = nombre, telefono, fecha
        e.hora_entrega = datos.get("hora_entrega") or None
        e.nota = " ".join(str(datos.get("nota") or "").split())[:300]
        e.equipo = " ".join(str(datos.get("equipo") or "").split())[:150]
        e.detalle = str(datos.get("detalle") or "").strip()[:1000]
        e.tecnico = datos.get("tecnico") or None
        if "garantia_dias" in datos:  # solo llega con la función «garantias» encendida
            e.garantia_dias = datos.get("garantia_dias") or 0
        e.total = total
        e.cliente = recordar(nombre, telefono, origen=e.get_tipo_display().lower(), cliente=e.cliente)
        e.save()
        e.items.all().delete()  # las líneas se reemplazan: lo que vale es lo acordado ahora (el historial va en la bitácora)
        EncargoItem.objects.bulk_create([
            EncargoItem(encargo=e, variante=l["v"], descripcion=l["v"].nombre_completo[:200], detalle=l["detalle"], cantidad=l["cantidad"],
                        precio=l["precio"], subtotal=l["subtotal"]) for l in lineas])
        from core.bitacora import anotar

        bajados = [f"{l['v'].nombre_completo} S/ {l['lista']:.2f} → S/ {l['precio']:.2f}" for l in lineas if l["precio"] < l["lista"]]
        anotar("encargo.creado" if encargo is None else "encargo.modificado",
               f"{e.get_tipo_display()} {e.numero_str} de {e.nombre} para el {e.fecha_entrega:%d/%m/%Y} por S/ {e.total:.2f}"
               + (f". Precio rebajado: {', '.join(bajados)}" if bajados else ""),
               objeto=e, usuario=usuario, despues={"total": e.total, "entrega": e.fecha_entrega, "precios_rebajados": bajados})
    return e


def cobrar_adelanto(encargo, monto, metodo, usuario, referencia="", comprobante=None):
    """El adelanto entra a la caja abierta de quien cobra, como un pago de fiado. No puede pasar de lo que falta.
    `comprobante`: la solicitud de boleta o factura del adelanto (facturacion.servicios.preparar), si el negocio la usa."""
    from caja.servicios import CajaError, bloquear_abierta, sesion_para_vender
    from core.models import Ajustes
    from ventas.models import NO_ES_DINERO
    from ventas.servicios import falta_operacion

    monto = _monto(monto, minimo=Decimal("0.01"))
    if metodo in NO_ES_DINERO or metodo not in Ajustes.cargar().metodos_aceptados:
        raise EncargoError("Método de pago no válido.")
    if error := falta_operacion(metodo, referencia):
        raise EncargoError(error)
    try:
        sesion = sesion_para_vender(usuario)
    except CajaError as e:
        raise EncargoError(str(e))
    with transaction.atomic():
        try:
            bloquear_abierta(sesion)
        except CajaError as e:
            raise EncargoError(str(e))
        e = Encargo.objects.select_for_update().get(pk=encargo.pk)
        if not e.abierto:
            raise EncargoError("Este encargo ya se cerró.")
        if e.es_cotizacion:
            raise EncargoError("Una cotización no recibe adelantos: pásala a pedido o véndela.")
        if monto > e.saldo:
            raise EncargoError(f"Falta pagar S/ {e.saldo:.2f}: el adelanto no puede ser mayor.")
        a = Adelanto.objects.create(encargo=e, monto=monto, metodo=metodo, usuario=usuario, sesion_caja=sesion,
                                    referencia=str(referencia or "").strip()[:60])
        if comprobante:
            from facturacion.servicios import ComprobanteError, crear_anticipo

            try:
                a._comprobante = crear_anticipo(a, comprobante, usuario)
            except ComprobanteError as ex:
                raise EncargoError(str(ex))
        from core.bitacora import anotar

        anotar("encargo.adelanto", f"Adelanto {a.numero} de S/ {monto:.2f} ({a.get_metodo_display()}) a {e.numero_str} de {e.nombre}",
               objeto=e, usuario=usuario)
    return a


def anular_adelanto(adelanto, usuario, motivo):
    """El adelanto deja de contar. Si era efectivo de un turno ya cerrado, sale de la caja abierta de quien anula."""
    from ventas.models import MetodoPago

    motivo = " ".join(str(motivo or "").split())[:200]
    if not motivo:
        raise EncargoError("Indica el motivo.")
    with transaction.atomic():
        a = Adelanto.objects.select_for_update(of=("self",)).select_related("encargo", "sesion_caja").get(pk=adelanto.pk)
        if a.anulado:
            raise EncargoError("Ese adelanto ya estaba anulado.")
        if not a.encargo.abierto:
            raise EncargoError("El encargo ya se cerró: el adelanto quedó en su venta o en su cancelación.")
        _anular(a, usuario, motivo, MetodoPago)
        from core.bitacora import anotar

        anotar("encargo.adelanto_anulado", f"Adelanto {a.numero} de S/ {a.monto:.2f} de {a.encargo.numero_str} anulado: {motivo}",
               objeto=a.encargo, usuario=usuario)
    return a


def _anular(a, usuario, motivo, MetodoPago):
    from caja.servicios import CajaError, devolver_efectivo

    _nota_del_anticipo(a, usuario, motivo)
    if a.metodo == MetodoPago.EFECTIVO:
        try:
            devolver_efectivo(a.sesion_caja, a.monto, usuario, f"Devolución del adelanto {a.numero} de {a.encargo.numero_str}: {motivo}")
        except CajaError as e:
            raise EncargoError(str(e))
    a.anulado, a.anulado_en, a.anulado_por, a.motivo_anulacion = True, timezone.now(), usuario, motivo
    a.save(update_fields=["anulado", "anulado_en", "anulado_por", "motivo_anulacion"])


def _nota_del_anticipo(a, usuario, motivo):
    """Si el adelanto tenía boleta o factura, sale su nota de crédito (el dinero vuelve o pasa a saldo)."""
    if not a.comprobantes.exists():
        return
    from facturacion.servicios import anular_anticipo

    a._notas = anular_anticipo(a, usuario, motivo)


SIGUIENTE = {E.PENDIENTE: E.PROCESO, E.PROCESO: E.LISTO}


def cambiar_estado(encargo, estado, usuario):
    """Recibido → En proceso → Listo (y de vuelta, si se marcó por error). Entregar y cancelar van aparte."""
    if estado not in (E.PENDIENTE, E.PROCESO, E.LISTO) or encargo.es_cotizacion:
        raise EncargoError("Estado no válido.")
    with transaction.atomic():
        e = Encargo.objects.select_for_update().get(pk=encargo.pk)
        if not e.abierto:
            raise EncargoError("Este encargo ya se cerró.")
        if e.estado == estado:
            return e
        antes = e.get_estado_display()
        e.estado = estado
        e.listo_en = timezone.now() if estado == E.LISTO else None
        e.save(update_fields=["estado", "listo_en"])
        from core.bitacora import anotar

        anotar("encargo.estado", f"{e.numero_str} de {e.nombre}: {antes} → {e.get_estado_display()}", objeto=e, usuario=usuario)
    return e


def entregar(encargo, usuario, pagos, puede_fiar=False, puede_exceder_limite=False, token=None, comprobante=None):
    """Se entrega y se registra la venta por el total: lo adelantado entra como pago «Adelanto» (ya está en la caja) y el
    resto con los pagos que se den. El stock se descuenta aquí, al entregar. `comprobante`: la solicitud de boleta o factura
    (facturacion.servicios.preparar); si los adelantos ya tenían la suya, esta los descuenta. La venta queda con
    `venta._comprobante` para enviarlo después de guardar."""
    from ventas.servicios import VentaInvalida, registrar_venta

    e = Encargo.objects.get(pk=encargo.pk)
    if not e.abierto:
        raise EncargoError("Este encargo ya se cerró.")
    if e.garantia_de_id and not e.items.exists():  # garantía sin nada que cobrar: se entrega sin venta
        return _entregar_sin_venta(e, usuario)
    adelantado = e.adelantado
    items = [{"variante": i.variante_id, "cantidad": str(i.cantidad), "precio": str(i.precio),
              "opciones_foto": [{"n": i.detalle}] if i.detalle else []} for i in e.items.all()]

    def despues(venta):
        x = Encargo.objects.select_for_update().get(pk=e.pk)
        if not x.abierto:
            raise VentaInvalida("Este encargo ya se entregó o se canceló.")
        if x.adelantado != adelantado:
            raise VentaInvalida("Los adelantos cambiaron mientras cobrabas. Vuelve a abrir el encargo.")
        x.estado, x.entregado_en, x.venta = E.ENTREGADO, timezone.now(), venta
        x.save(update_fields=["estado", "entregado_en", "venta"])
        if (quien := _atendio(x)) is not None:
            venta.atendio_persona = quien
            venta.save(update_fields=["atendio_persona"])
        from core.bitacora import anotar

        anotar("encargo.entregado", f"{x.numero_str} de {x.nombre} entregado: venta {venta.numero_str} por S/ {venta.total:.2f}"
               + (f" (adelanto S/ {adelantado:.2f})" if adelantado else ""), objeto=x, usuario=usuario)

    from facturacion.servicios import ComprobanteError, crear

    try:
        with transaction.atomic():  # si el comprobante no se puede armar, no se entrega
            venta = registrar_venta(usuario, items, pagos, cliente_nombre=e.nombre, cliente_id=e.cliente_id if _con_clientes() else None,
                                    nota=f"{e.get_tipo_display()} {e.numero_str}"[:200], token=token, desde_pedido=True, despues=despues,
                                    puede_fiar=puede_fiar, puede_exceder_limite=puede_exceder_limite, adelanto=adelantado)
            venta._comprobante = crear(venta, comprobante, usuario)
            return venta
    except (VentaInvalida, ComprobanteError) as ex:
        raise EncargoError(str(ex))


def _entregar_sin_venta(e, usuario):
    from core.bitacora import anotar

    with transaction.atomic():
        x = Encargo.objects.select_for_update().get(pk=e.pk)
        if not x.abierto:
            raise EncargoError("Este encargo ya se cerró.")
        x.estado, x.entregado_en = E.ENTREGADO, timezone.now()
        x.save(update_fields=["estado", "entregado_en"])
        anotar("encargo.entregado", f"{x.numero_str} de {x.nombre} entregado por garantía, sin cobro", objeto=x, usuario=usuario)
    return None


def reclamo_garantia(orden, usuario, hoy=None):
    """El equipo volvió dentro de la garantía: nueva orden enlazada, sin nada que cobrar (se le pueden agregar repuestos
    que no cubre la garantía)."""
    from core.bitacora import anotar
    from ventas.models import Correlativo

    hoy = hoy or timezone.localdate()
    if not orden.es_servicio or not orden.en_garantia(hoy):
        raise EncargoError("Esta orden no está en garantía.")
    with transaction.atomic():
        abierta = orden.reclamos.filter(estado__in=(E.PENDIENTE, E.PROCESO, E.LISTO)).first()
        if abierta:
            raise EncargoError(f"Ya hay una orden de garantía abierta: {abierta.numero_str}.")
        n = Encargo.objects.create(
            tipo=Encargo.Tipo.SERVICIO, numero=Correlativo.siguiente(f"encargo_{Encargo.Tipo.SERVICIO}"), creado_por=usuario,
            cliente=orden.cliente, nombre=orden.nombre, telefono=orden.telefono, fecha_entrega=hoy, equipo=orden.equipo,
            tecnico=orden.tecnico, nota=f"Garantía de {orden.numero_str}", garantia_de=orden)
        anotar("encargo.creado", f"Orden de garantía {n.numero_str} de {orden.numero_str} ({orden.nombre})", objeto=n, usuario=usuario)
    return n


def _con_clientes():
    from clientes.servicios import modulo_activo

    return modulo_activo()


def _atendio(e):
    """Quien hizo el trabajo sale como «atendió» (comisiones), si el negocio usa esa función."""
    from core.models import Ajustes

    if e.tecnico_id and Ajustes.cargar().usa_atendio:
        return e.tecnico  # Persona
    return None


def cancelar(encargo, usuario, motivo, devolver=True, a_saldo=False):
    """Cancela sin borrar. Con el adelanto: `devolver` lo anula (el efectivo sale de caja si era de un turno cerrado);
    `a_saldo` lo deja como saldo a favor del cliente (el dinero se queda en la caja; lo usa en otra compra); si no, el negocio
    se queda con el adelanto (queda como cobrado)."""
    from ventas.models import MetodoPago

    motivo = " ".join(str(motivo or "").split())[:200]
    if not motivo:
        raise EncargoError("Indica el motivo.")
    with transaction.atomic():
        e = Encargo.objects.select_for_update().get(pk=encargo.pk)
        if not e.abierto:
            raise EncargoError("Este encargo ya se cerró.")
        vigentes = list(e.adelantos.select_for_update(of=("self",)).select_related("sesion_caja", "encargo").filter(anulado=False))
        total_adel = sum((a.monto for a in vigentes), CERO)
        if a_saldo and total_adel:
            from clientes.models import MovimientoSaldo
            from clientes.saldo import abonar

            if not (e.cliente_id and _con_clientes()):
                raise EncargoError("Para dejarlo como saldo a favor, el encargo tiene que ser de un cliente registrado.")
            abonar(e.cliente, total_adel, MovimientoSaldo.Tipo.ADELANTO, usuario, f"Adelanto de {e.numero_str} (cancelado)")
            devolver = False
        elif devolver:
            for a in vigentes:
                _anular(a, usuario, f"Cancelación: {motivo}", MetodoPago)
        e._notas = [n for a in vigentes for n in (getattr(a, "_notas", None) or [])]
        e.estado, e.cancelado_en, e.cancelado_por, e.motivo_cancelacion = E.CANCELADO, timezone.now(), usuario, motivo
        e.adelanto_a_saldo = bool(total_adel) and a_saldo
        e.adelanto_retenido = bool(total_adel) and not devolver and not a_saldo
        e.save(update_fields=["estado", "cancelado_en", "cancelado_por", "motivo_cancelacion", "adelanto_retenido", "adelanto_a_saldo"])
        from core.bitacora import anotar

        que = "devuelto" if devolver else ("pasó a saldo a favor" if a_saldo else "retenido")
        anotar("encargo.cancelado", f"{e.numero_str} de {e.nombre} cancelado: {motivo}"
               + (f" (adelanto S/ {total_adel:.2f} {que})" if total_adel else ""), objeto=e, usuario=usuario)
    return e


def a_pedido(cotizacion, usuario, fecha_entrega):
    """La cotización aceptada pasa a pedido (con lo mismo y su precio); queda como «Pasó a pedido»."""
    if not cotizacion.es_cotizacion:
        raise EncargoError("Solo una cotización pasa a pedido.")
    with transaction.atomic():
        c = Encargo.objects.select_for_update().get(pk=cotizacion.pk)
        if not c.abierto:
            raise EncargoError("Esta cotización ya se cerró.")
        items = [{"variante": i.variante_id, "cantidad": str(i.cantidad), "precio": str(i.precio), "detalle": i.detalle} for i in c.items.all()]
        p = guardar({"nombre": c.nombre, "telefono": c.telefono, "fecha_entrega": fecha_entrega, "nota": c.nota}, items, usuario,
                    tipo=Encargo.Tipo.PEDIDO, precios_aprobados=True)  # los precios ya se aprobaron en la cotización
        p.origen = c
        p.cliente = p.cliente or c.cliente
        p.save(update_fields=["origen", "cliente"])
        c.estado, c.entregado_en = E.ENTREGADO, timezone.now()
        c.save(update_fields=["estado", "entregado_en"])
        from core.bitacora import anotar

        anotar("encargo.estado", f"{c.numero_str} de {c.nombre} pasó a pedido {p.numero_str}", objeto=c, usuario=usuario)
    return p


def mensaje_cotizacion(e):
    from core.models import Ajustes

    lineas = [f"Hola {e.nombre}, le saluda {Ajustes.cargar().nombre_mostrar}. Esta es su cotización {e.numero_str}:", ""]
    for i in e.items.all():
        lineas.append(f"- {i.cantidad.normalize():f} x {i.descripcion}{f' ({i.detalle})' if i.detalle else ''}: S/ {i.subtotal}")
    lineas += ["", f"Total: S/ {e.total}", f"Válida hasta el {e.fecha_entrega:%d/%m/%Y}."]
    if e.nota:
        lineas.append(e.nota)
    return "\n".join(lineas)


def enlace_cotizacion(e):
    from core.utils import enlace_whatsapp

    return enlace_whatsapp(e.telefono, mensaje_cotizacion(e)) if e.telefono else ""


def al_anular_venta(sender, venta, usuario, motivo, **kwargs):
    """Si se anula la venta de la entrega, el encargo vuelve a «Listo» con sus adelantos (el dinero sigue en la caja)."""
    for e in Encargo.objects.select_for_update().filter(venta=venta):
        e.estado, e.venta, e.entregado_en = (E.PENDIENTE if e.es_cotizacion else E.LISTO), None, None
        e.save(update_fields=["estado", "venta", "entregado_en"])
        from core.bitacora import anotar

        anotar("encargo.estado", f"{e.numero_str} vuelve a «{e.estado_texto}»: se anuló su venta {venta.numero_str}", objeto=e, usuario=usuario)


# --- Consultas para las pantallas ----------------------------------------------------

def lista(tipo, ver="abiertos", q="", hoy=None):
    hoy = hoy or timezone.localdate()
    qs = Encargo.objects.filter(tipo=tipo).select_related("tecnico")
    if q:
        for palabra in q.split():
            qs = qs.filter(Q(nombre__icontains=palabra) | Q(telefono__icontains=palabra) | Q(equipo__icontains=palabra)
                           | Q(nota__icontains=palabra) | Q(numero=palabra if palabra.isdigit() else -1))
        return con_adelantado(qs).order_by("-creado")[:60]
    abiertos = [E.PENDIENTE, E.PROCESO, E.LISTO]
    if ver == "cerrados":
        return con_adelantado(qs.filter(estado__in=[E.ENTREGADO, E.CANCELADO])).order_by("-creado")[:100]
    if ver == "atrasados":  # en cotizaciones: las vencidas
        qs = qs.filter(fecha_entrega__lt=hoy, estado__in=[E.PENDIENTE, E.PROCESO])
    elif tipo == Encargo.Tipo.COTIZACION:  # vigentes: las que aún no vencen
        qs = qs.filter(estado__in=abiertos, fecha_entrega__gte=hoy)
    elif ver == "hoy":
        qs = qs.filter(fecha_entrega=hoy, estado__in=abiertos)
    elif ver == "listos":
        qs = qs.filter(estado=E.LISTO)
    else:
        qs = qs.filter(estado__in=abiertos)
    return con_adelantado(qs).order_by("fecha_entrega", "hora_entrega", "id")


def conteos(tipo, hoy=None):
    hoy = hoy or timezone.localdate()
    abiertos = Encargo.objects.filter(tipo=tipo, estado__in=[E.PENDIENTE, E.PROCESO, E.LISTO])
    return {"abiertos": abiertos.count(), "hoy": abiertos.filter(fecha_entrega=hoy).count(),
            "listos": abiertos.filter(estado=E.LISTO).count(),
            "atrasados": abiertos.filter(fecha_entrega__lt=hoy).exclude(estado=E.LISTO).count(),
            "manana": abiertos.filter(fecha_entrega=hoy + timedelta(days=1)).count()}


def mensaje_listo(e):
    from core.models import Ajustes

    negocio = Ajustes.cargar().nombre_mostrar
    que = e.equipo or ", ".join(i.descripcion for i in e.items.all()[:3])
    falta = f" Saldo por pagar: S/ {e.saldo:.2f}." if e.saldo else ""
    return (f"Hola {e.nombre}, le saluda {negocio}. Su {'orden' if e.es_servicio else 'pedido'} {e.numero_str} ({que}) ya está "
            f"listo para recoger.{falta} ¡Lo esperamos!")


def enlace_listo(e):
    from core.utils import enlace_whatsapp

    return enlace_whatsapp(e.telefono, mensaje_listo(e)) if e.telefono else ""


def por_entregar():
    """Adelantos de pedidos y órdenes que aún no se entregan: el dinero ya está en la caja, pero todavía no es venta (si
    cancelan, puede haber que devolverlo). Para Reportes."""
    abiertos = Encargo.objects.filter(estado__in=[E.PENDIENTE, E.PROCESO, E.LISTO])
    qs = Adelanto.objects.filter(anulado=False, encargo__in=abiertos)
    total = qs.aggregate(t=Sum("monto"))["t"] or CERO
    return {"total": Decimal(total).quantize(Decimal("0.01")), "n": qs.values("encargo").distinct().count(), "abiertos": abiertos.count()}
