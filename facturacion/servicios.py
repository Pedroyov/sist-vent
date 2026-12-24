"""Emitir, enviar y anular comprobantes electrónicos.

Uso desde una venta (punto de venta o mesas):
    sol = solicitud(datos.get("comprobante"))       # None = nota de venta
    revisar_antes(sol, credito)                       # datos del cliente, antes de registrar la venta
    with transaction.atomic():
        venta = registrar_venta(...)
        comp = crear(venta, sol, usuario)             # numera y arma; si algo falla, la venta tampoco se guarda
    enviar_seguro(comp)                               # fuera de la transacción: si no hay internet, queda pendiente
"""
import logging
from datetime import date as date_cls, timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.db import transaction
from django.utils import timezone

from .conectores import ErrorConexion, conector
from .models import Comprobante, Config, Serie

log = logging.getLogger(__name__)
C2 = Decimal("0.01")
LIMITE_BOLETA_SIN_DNI = Decimal("700")
UNIDADES = {"KG": "KGM", "LT": "LTR", "MT": "MTR", "SRV": "ZZ"}
# Plazo para que SUNAT (u OSE) reciba boletas, facturas y sus notas: hasta el 3.er día calendario siguiente a la emisión
# (R.S. 000003-2023/SUNAT). Pasado ese día, el comprobante pierde validez.
PLAZO_SUNAT_DIAS = 3
POR_ENVIAR = [Comprobante.Estado.PENDIENTE, Comprobante.Estado.ENVIADO]


class ComprobanteError(Exception):
    pass


def activo():
    from core.permisos import modulos_activos

    return "facturacion" in modulos_activos()


def _r(x, q=C2):
    return Decimal(x).quantize(q, rounding=ROUND_HALF_UP)


# --- Datos del cliente -----------------------------------------------------------------

def solicitud(datos):
    """{"tipo": "B"|"F"|"N", "doc", "nombre", "direccion"} -> dict limpio, o None si es nota de venta."""
    if not isinstance(datos, dict) or not activo():
        return None
    tipo = str(datos.get("tipo") or "").upper()
    if tipo not in ("B", "F"):
        return None
    doc = "".join(ch for ch in str(datos.get("doc") or "") if ch.isalnum()).upper()[:15]
    from datetime import date

    try:
        vence = date.fromisoformat(str(datos.get("vence") or "")) if datos.get("vence") else None
    except ValueError:
        vence = "mal"
    try:
        cuotas = max(1, min(int(datos.get("cuotas") or 1), 12))
    except (TypeError, ValueError):
        cuotas = 1
    return {"tipo": tipo, "doc": doc, "nombre": " ".join(str(datos.get("nombre") or "").split())[:150],
            "direccion": " ".join(str(datos.get("direccion") or "").split())[:200], "vence": vence, "cuotas": cuotas}


def tipo_documento(doc):
    """El código de SUNAT según el número: 8 dígitos DNI (1), 11 dígitos RUC (6), otro carné de extranjería (4)."""
    if not doc:
        return "-"
    if doc.isdigit() and len(doc) == 8:
        return "1"
    if doc.isdigit() and len(doc) == 11:
        return "6"
    return "4"


def preparar(datos):
    """Desde el JSON del cobro: la solicitud del comprobante. Revisa los datos antes de registrar la venta.

    - Con el módulo de facturación: boleta o factura electrónica (o None = nota de venta).
    - Sin el módulo: si el cliente pide boleta o factura, el negocio la hace aparte. La venta queda como nota de venta
      y se anota lo que pidió ({"aparte": True, ...}) para la lista «Boletas y facturas por hacer».
    - En los dos casos se guarda el celular del cliente (para mandarle el comprobante por WhatsApp)."""
    comp = datos.get("comprobante")
    celular = _celular(comp)
    sol = solicitud(comp)
    if sol is None and not activo():
        sol = _aparte(comp)
    credito = any(isinstance(p, dict) and p.get("metodo") == "CRE" for p in datos.get("pagos") or [])
    if sol and sol.get("aparte"):
        _revisar_cliente(sol)
    else:
        revisar_antes(sol, credito)
    if celular:
        sol = dict(sol or {"tipo": "N", "aparte": True}, celular=celular)
    return sol


def desde_formulario(post, pagos=None):
    """La solicitud de comprobante de un formulario normal (comp_tipo, comp_doc, comp_nombre, comp_direccion), con las mismas
    reglas que al vender. La usan los adelantos de pedidos y el cobro de cuotas."""
    comp = {"tipo": post.get("comp_tipo") or "N", "doc": post.get("comp_doc", ""), "nombre": post.get("comp_nombre", ""),
            "direccion": post.get("comp_direccion", "")}
    return preparar({"comprobante": comp, "pagos": pagos or []})


def propuesta():
    """Qué comprobante marcar de entrada en un cobro: el que el negocio puso en Facturación (N sin el módulo)."""
    return Config.cargar().por_defecto if activo() else "N"


def _celular(datos):
    from core.utils import numero_whatsapp

    texto = str((datos or {}).get("celular") or "").strip() if isinstance(datos, dict) else ""
    if not texto:
        return ""
    if len(numero_whatsapp(texto)) < 9:
        raise ComprobanteError("El celular no es válido (9 dígitos, empieza con 9).")
    return texto[:15]


def _aparte(datos):
    """Boleta o factura que el negocio hace por su cuenta (sin el módulo de facturación)."""
    if not isinstance(datos, dict) or str(datos.get("tipo") or "").upper() not in ("B", "F"):
        return None
    doc = "".join(ch for ch in str(datos.get("doc") or "") if ch.isalnum()).upper()[:11]
    return {"tipo": str(datos["tipo"]).upper(), "doc": doc, "nombre": " ".join(str(datos.get("nombre") or "").split())[:150],
            "direccion": " ".join(str(datos.get("direccion") or "").split())[:200], "aparte": True}


def _revisar_cliente(sol):
    """Los datos que pide SUNAT para una factura o boleta (los mismos con o sin el módulo)."""
    from clientes.documentos import ruc_valido

    if sol["tipo"] == "F":
        if not (sol["doc"].isdigit() and len(sol["doc"]) == 11 and ruc_valido(sol["doc"])):
            raise ComprobanteError("Para la factura escribe un RUC válido (11 dígitos).")
        if not sol["nombre"]:
            raise ComprobanteError("Para la factura escribe la razón social.")
        if not sol["direccion"]:
            raise ComprobanteError("Para la factura escribe la dirección fiscal del cliente.")
    elif sol["doc"] and sol["doc"].isdigit() and (len(sol["doc"]) < 8 or len(sol["doc"]) == 10):
        # un DNI con un dígito de menos (o de más) no debe salir como carné de extranjería (que tiene 9 o 12)
        raise ComprobanteError("El DNI tiene 8 dígitos (el RUC, 11). Revisa el número.")
    elif sol["doc"] and not sol["nombre"]:
        raise ComprobanteError("Escribe el nombre del cliente junto con su documento.")


def anotar_aparte(venta, sol):
    """Guarda en la venta el celular y, sin el módulo de facturación, la boleta o factura que pidió el cliente."""
    campos = []
    if sol.get("celular"):
        venta.cliente_celular = sol["celular"]
        campos.append("cliente_celular")
    if sol.get("aparte") and sol.get("tipo") in ("B", "F"):
        venta.pide_comprobante = sol["tipo"]
        venta.cliente_direccion = sol["direccion"]
        campos += ["pide_comprobante", "cliente_direccion"]
        if sol["doc"]:
            venta.cliente_documento, venta.cliente_nombre = sol["doc"], sol["nombre"] or venta.cliente_nombre
            campos += ["cliente_documento", "cliente_nombre"]
    if campos:
        venta.save(update_fields=campos)


def revisar_antes(sol, credito=False):
    """Lo que se puede revisar antes de vender (para no registrar una venta que no se podrá facturar)."""
    if not sol or sol.get("tipo") == "N":  # nota de venta (a lo más trae el celular)
        return
    from core.models import Ajustes

    if not Ajustes.cargar().ruc:
        raise ComprobanteError("Falta el RUC del negocio (Datos del negocio) para emitir comprobantes.")
    _revisar_cliente(sol)
    if sol["tipo"] == "F":
        if credito:
            if not Config.cargar().credito_activo:
                raise ComprobanteError("La factura al crédito no está activada (Configuración → Facturación). Emite boleta o cobra al contado.")
            if sol.get("vence") == "mal" or (sol.get("vence") and sol["vence"] <= timezone.localdate()):
                raise ComprobanteError("La fecha de pago de la factura al crédito tiene que ser posterior a hoy.")


# --- Armado ------------------------------------------------------------------------------

def _linea(descripcion, codigo, unidad, cantidad, t, afectacion, pct, bolsas=0, icbper=Decimal("0")):
    """Una línea del comprobante por un importe `t` (con todo incluido). Si son bolsas de plástico, del importe sale primero el
    ICBPER (bolsas × S/ 0.50) y del resto, el IGV."""
    tasa = pct / Decimal("100") if afectacion == Config.Afectacion.GRAVADO else Decimal("0")
    impuesto_bolsas = min(_r(icbper * bolsas), t) if bolsas else Decimal("0")
    neto = t - impuesto_bolsas
    precio = (neto / cantidad).quantize(Decimal("0.0000000001"))
    sub = _r(neto / (1 + tasa))
    linea = {"descripcion": descripcion[:250], "codigo": codigo, "unidad": unidad, "cantidad": f"{cantidad.normalize():f}",
             "precio_unitario": f"{precio:f}", "valor_unitario": f"{(precio / (1 + tasa)).quantize(Decimal('0.0000000001')):f}",
             "subtotal": f"{sub:.2f}", "igv": f"{neto - sub:.2f}", "total": f"{t:.2f}", "afectacion": afectacion}
    if impuesto_bolsas:
        linea.update({"bolsas": int(bolsas), "icbper": f"{impuesto_bolsas:.2f}"})
    return linea


def _linea_de_item(i, t, cantidad, config, pct):
    p = i.variante.producto
    unidad = "ZZ" if p.es_servicio else UNIDADES.get(p.unidad, "NIU")
    return _linea(i.descripcion, i.variante.codigo or "", unidad, cantidad, t, p.afectacion_igv(config.afectacion), pct,
                  bolsas=cantidad if p.es_bolsa else 0, icbper=config.icbper)


def lineas(venta, config, pct=None):
    """Las líneas con su IGV (cada producto con su afectación: gravado, exonerado o inafecto). El descuento de la venta se
    reparte entre las líneas; las cortesías (S/ 0) no van."""
    todos = list(venta.items.select_related("variante__producto").order_by("id"))
    if any(i.variante.producto.es_bolsa and i.subtotal <= 0 for i in todos):  # regalada, el ICBPER se debe igual
        raise ComprobanteError(f"La bolsa de plástico paga S/ {config.icbper:.2f} de impuesto aunque la regales: cóbrala o quítala de la venta.")
    items = [i for i in todos if i.subtotal > 0]
    if not items:
        raise ComprobanteError("La venta no tiene nada que facturar (todo fue cortesía).")
    pct = config.igv_de_ventas(timezone.localdate(venta.fecha)) if pct is None else pct
    total = _r(venta.total)
    suma = sum((i.subtotal for i in items), Decimal("0"))
    out, acumulado = [], Decimal("0")
    for n, i in enumerate(items):
        t = total - acumulado if n == len(items) - 1 else _r(i.subtotal * total / suma)
        acumulado += t
        out.append(_linea_de_item(i, t, i.cantidad, config, pct))
    return out


def serie_para(venta, campo, config):
    """La serie de la caja donde se cobró la venta o el adelanto (Caja 1 → B001, Barra → B002) o la general."""
    sesion = getattr(venta, "sesion_caja", None)
    punto = sesion.punto if sesion and sesion.punto_id else None
    return punto.serie(campo, config) if punto else getattr(config, campo)


def _numerar(codigo):
    Serie.objects.get_or_create(codigo=codigo)
    s = Serie.objects.select_for_update().get(codigo=codigo)
    s.ultimo += 1
    s.save(update_fields=["ultimo"])
    return s.ultimo


def _totales(detalle):
    """Totales del comprobante, cada línea en su columna (gravada, exonerada o inafecta). Las líneas de anticipo (adelantos ya
    facturados) restan."""
    signo = lambda i: -1 if i.get("anticipo") else 1  # noqa: E731
    suma = lambda campo, afectacion=None: sum((signo(i) * Decimal(i.get(campo) or "0") for i in detalle  # noqa: E731
                                               if afectacion is None or i["afectacion"] == afectacion), Decimal("0"))
    return {"gravada": suma("subtotal", "G"), "exonerada": suma("subtotal", "E"), "inafecta": suma("subtotal", "I"),
            "igv": suma("igv"), "icbper": suma("icbper"), "total": suma("total")}


def crear(venta, sol, usuario):
    """Numera y arma el comprobante de una venta recién registrada (dentro de su transacción)."""
    if not sol:
        return None
    anotar_aparte(venta, sol)
    if sol.get("aparte") or sol.get("tipo") == "N":
        return None
    ya = venta.comprobantes.exclude(tipo=Comprobante.Tipo.NOTA_CREDITO).exclude(estado=Comprobante.Estado.RECHAZADO).first()
    if ya:  # la misma venta enviada dos veces (se reintentó con el mismo token)
        return ya
    config = Config.cargar()
    if not config.lista:
        raise ComprobanteError("La facturación no está configurada (falta la ruta o el token del proveedor).")
    total = _r(venta.total)
    tipo_doc = tipo_documento(sol["doc"])
    if sol["tipo"] == "B" and total > LIMITE_BOLETA_SIN_DNI and tipo_doc == "-":
        raise ComprobanteError(f"Para una boleta de más de S/ {LIMITE_BOLETA_SIN_DNI:.0f} se necesita el DNI del cliente.")
    if sol["tipo"] == "B" and tipo_doc != "-" and not sol["nombre"]:
        raise ComprobanteError("Escribe el nombre del cliente junto con su documento.")
    pct = config.igv_de_ventas(timezone.localdate(venta.fecha))
    detalle = lineas(venta, config, pct)
    anticipos = _anticipos_de(venta, sol["tipo"])
    if anticipos:
        detalle += anticipos  # se descuentan: el comprobante de la entrega es por lo que falta
    serie = serie_para(venta, "serie_factura" if sol["tipo"] == "F" else "serie_boleta", config)
    credito = {}
    fiado = _r(sum((p.monto for p in venta.pagos.filter(metodo="CRE")), Decimal("0")))
    if sol["tipo"] == "F" and fiado > 0:
        vence = sol.get("vence") if isinstance(sol.get("vence"), date_cls) else timezone.localdate() + timedelta(days=config.credito_dias)
        credito = {"forma_pago": "CRE", "pendiente": fiado, "cuotas": plan_cuotas(fiado, vence, sol.get("cuotas") or 1)}
    return Comprobante.objects.create(**credito,
        venta=venta, tipo=Comprobante.Tipo.FACTURA if sol["tipo"] == "F" else Comprobante.Tipo.BOLETA, serie=serie,
        numero=_numerar(serie), fecha=timezone.localdate(venta.fecha), cliente_tipo_doc=tipo_doc, cliente_doc=sol["doc"],
        cliente_nombre=sol["nombre"], cliente_direccion=sol["direccion"], igv_pct=pct, detalle=detalle,
        proveedor=config.proveedor, usuario=usuario, **_totales(detalle))


def _linea_anticipo(monto, config, descripcion, pct):
    """Una línea por el monto adelantado (servicio, cantidad 1), con su IGV según la afectación del negocio."""
    return _linea(descripcion, "", "ZZ", Decimal("1"), _r(monto), config.afectacion, pct)


def vigente(c):
    return c.estado != Comprobante.Estado.RECHAZADO and not c.anulado


def _anticipos_de(venta, tipo):
    """Los comprobantes de los adelantos del encargo que se entrega en esta venta, como líneas que restan.
    Solo se regulariza en el mismo tipo: un adelanto con boleta se descuenta en boleta; con factura, en factura."""
    try:
        from encargos.models import Adelanto
    except LookupError:
        return []
    config = Config.cargar()
    out = []
    for a in Adelanto.objects.filter(encargo__venta=venta, anulado=False).prefetch_related("comprobantes"):
        for c in a.comprobantes.all():
            if c.es_nota or not vigente(c):
                continue
            if c.tipo != (Comprobante.Tipo.FACTURA if tipo == "F" else Comprobante.Tipo.BOLETA):
                raise ComprobanteError(f"El adelanto se dio con {c.get_tipo_display().lower()} ({c.numero_str}): la entrega va con el mismo "
                                       "tipo de comprobante.")
            linea = _linea_anticipo(a.monto, config, f"Anticipo {c.numero_str}", c.igv_pct)
            linea.update({"anticipo": True, "anticipo_serie": c.serie, "anticipo_numero": c.numero})
            out.append(linea)
    return out


def crear_anticipo(adelanto, sol, usuario):
    """Boleta o factura por el adelanto de un pedido u orden (anticipo). Dentro de la transacción del cobro."""
    if not sol or sol.get("tipo") not in ("B", "F") or sol.get("aparte"):
        return None
    config = Config.cargar()
    if not config.lista:
        raise ComprobanteError("La facturación no está configurada (falta la ruta o el token del proveedor).")
    tipo_doc = tipo_documento(sol["doc"])
    if sol["tipo"] == "B" and _r(adelanto.monto) > LIMITE_BOLETA_SIN_DNI and tipo_doc == "-":
        raise ComprobanteError(f"Para una boleta de más de S/ {LIMITE_BOLETA_SIN_DNI:.0f} se necesita el DNI del cliente.")
    e = adelanto.encargo
    pct = config.igv_de_ventas(timezone.localdate(adelanto.fecha))
    detalle = [_linea_anticipo(adelanto.monto, config, f"Anticipo de {e.get_tipo_display().lower()} {e.numero_str}", pct)]
    serie = serie_para(adelanto, "serie_factura" if sol["tipo"] == "F" else "serie_boleta", config)
    return Comprobante.objects.create(
        adelanto=adelanto, tipo=Comprobante.Tipo.FACTURA if sol["tipo"] == "F" else Comprobante.Tipo.BOLETA, serie=serie,
        numero=_numerar(serie), fecha=timezone.localdate(adelanto.fecha), cliente_tipo_doc=tipo_doc, cliente_doc=sol["doc"],
        cliente_nombre=sol["nombre"], cliente_direccion=sol["direccion"], igv_pct=pct, detalle=detalle,
        proveedor=config.proveedor, usuario=usuario, **_totales(detalle))


def crear_de_cuotas(pago, sol, usuario):
    """Boleta o factura por un pago de cuotas (mensualidades, matrículas): una línea por cada cuota pagada, como servicio, con la
    afectación del negocio. Dentro de la transacción del cobro: si no se puede emitir, el cobro tampoco queda."""
    if not sol or sol.get("tipo") not in ("B", "F") or sol.get("aparte"):
        return None
    config = Config.cargar()
    if not config.lista:
        raise ComprobanteError("La facturación no está configurada (falta la ruta o el token del proveedor).")
    tipo_doc = tipo_documento(sol["doc"])
    if sol["tipo"] == "B" and _r(pago.monto) > LIMITE_BOLETA_SIN_DNI and tipo_doc == "-":
        raise ComprobanteError(f"Para una boleta de más de S/ {LIMITE_BOLETA_SIN_DNI:.0f} se necesita el DNI del cliente.")
    pct = config.igv_de_ventas(timezone.localdate(pago.fecha))
    detalle = []
    for d in pago.detalles.select_related("cuota__inscripcion__plan").order_by("id"):
        q = d.cuota
        texto = f"{q.concepto} - {q.inscripcion.plan.nombre}" + (f" ({q.inscripcion.alumno})" if q.inscripcion.alumno else "")
        if d.monto < q.total:
            texto += " (a cuenta)"
        detalle.append(_linea(texto, "", "ZZ", Decimal("1"), _r(d.monto), config.afectacion, pct))
    if not detalle:
        return None
    serie = serie_para(pago, "serie_factura" if sol["tipo"] == "F" else "serie_boleta", config)
    return Comprobante.objects.create(
        pago_cuota=pago, tipo=Comprobante.Tipo.FACTURA if sol["tipo"] == "F" else Comprobante.Tipo.BOLETA, serie=serie,
        numero=_numerar(serie), fecha=timezone.localdate(pago.fecha), cliente_tipo_doc=tipo_doc, cliente_doc=sol["doc"],
        cliente_nombre=sol["nombre"], cliente_direccion=sol["direccion"], igv_pct=pct, detalle=detalle,
        proveedor=config.proveedor, usuario=usuario, **_totales(detalle))


def anular_de_cuotas(pago, usuario, motivo):
    """Al anular un recibo de cuotas: nota de crédito para su boleta o factura vigente."""
    return [nota_credito(c, motivo, usuario) for c in pago.comprobantes.filter(tipo__in=[Comprobante.Tipo.BOLETA, Comprobante.Tipo.FACTURA])
            if vigente(c)]


def anular_anticipo(adelanto, usuario, motivo):
    """Al anular o devolver un adelanto: nota de crédito para su comprobante vigente."""
    return [nota_credito(c, motivo, usuario) for c in adelanto.comprobantes.filter(tipo__in=[Comprobante.Tipo.BOLETA, Comprobante.Tipo.FACTURA])
            if vigente(c)]


def anticipos_activos():
    return activo() and Config.cargar().anticipos


def nota_credito_parcial(original, lineas_devueltas, motivo, usuario):
    """Nota de crédito por lo devuelto de una venta (motivo SUNAT 07: devolución por ítem).
    `lineas_devueltas` = [(VentaItem, cantidad, importe)]; el importe ya trae su parte del descuento."""
    config = Config.cargar()
    serie = serie_para(original.origen, "serie_nc_factura" if original.tipo == Comprobante.Tipo.FACTURA else "serie_nc_boleta", config)
    # cada línea con la afectación con que salió en el comprobante (si el producto cambió después, manda el comprobante)
    antes = {(x.get("codigo"), x.get("descripcion")): x.get("afectacion") for x in original.detalle or [] if not x.get("anticipo")}
    detalle = []
    for i, cantidad, importe in lineas_devueltas:
        if importe <= 0:
            continue
        linea = _linea_de_item(i, _r(importe), cantidad, config, original.igv_pct)  # la tasa del comprobante que corrige
        if antes.get((linea["codigo"], linea["descripcion"])) not in (None, linea["afectacion"]):
            p = i.variante.producto
            linea = _linea(i.descripcion, linea["codigo"], linea["unidad"], cantidad, _r(importe), antes[(linea["codigo"], linea["descripcion"])],
                           original.igv_pct, bolsas=cantidad if p.es_bolsa else 0, icbper=config.icbper)
        detalle.append(linea)
    if not detalle:
        return None
    campos = {k: getattr(original, k) for k in ("cliente_tipo_doc", "cliente_doc", "cliente_nombre", "cliente_direccion", "igv_pct")}
    return Comprobante.objects.create(venta=original.venta, tipo=Comprobante.Tipo.NOTA_CREDITO, serie=serie, numero=_numerar(serie),
                                      fecha=timezone.localdate(), modifica=original, motivo=(motivo or "Devolución por ítem")[:200],
                                      tipo_nota=7, detalle=detalle, proveedor=config.proveedor, usuario=usuario,
                                      **campos, **_totales(detalle))


def plan_cuotas(monto, primera, n=1, cada_dias=30):
    """Reparte lo que se fió en n cuotas iguales (la última cuadra los céntimos), una cada `cada_dias` desde `primera`."""
    base = (monto / n).quantize(Decimal("0.01"), rounding="ROUND_DOWN")
    return [{"n": i + 1, "fecha": (primera + timedelta(days=cada_dias * i)).isoformat(),
             "monto": f"{(monto - base * (n - 1)) if i == n - 1 else base:.2f}"} for i in range(n)]


def nota_credito(original, motivo, usuario):
    """Anula un comprobante con una nota de crédito por el total (motivo SUNAT 01: anulación de la operación)."""
    config = Config.cargar()
    serie = serie_para(original.origen, "serie_nc_factura" if original.tipo == Comprobante.Tipo.FACTURA else "serie_nc_boleta", config)
    campos = {k: getattr(original, k) for k in ("cliente_tipo_doc", "cliente_doc", "cliente_nombre", "cliente_direccion", "igv_pct",
                                                "gravada", "exonerada", "inafecta", "igv", "icbper", "total", "detalle")}
    return Comprobante.objects.create(venta=original.venta, adelanto=original.adelanto, pago_cuota=original.pago_cuota,
                                      tipo=Comprobante.Tipo.NOTA_CREDITO, serie=serie,
                                      numero=_numerar(serie), fecha=timezone.localdate(), modifica=original,
                                      motivo=(motivo or "Anulación de la operación")[:200],
                                      proveedor=config.proveedor, usuario=usuario, **campos)


# --- Envío -------------------------------------------------------------------------------

def enviar(c):
    """Envía (o consulta, si ya se envió) y guarda la respuesta. Lanza ErrorConexion si no hay respuesta."""
    from core.models import Ajustes

    if c.estado == Comprobante.Estado.ACEPTADO:
        return c
    if c.es_nota and c.modifica.estado in (Comprobante.Estado.PENDIENTE,):
        enviar(c.modifica)  # primero el comprobante que se anula
    con = conector(Config.cargar() if Config.cargar().proveedor == c.proveedor else _config_de(c), Ajustes.cargar().ruc)
    c.intentos += 1
    try:
        res = con.consultar(c) if c.estado == Comprobante.Estado.ENVIADO else con.emitir(c)
    except ErrorConexion as e:
        c.mensaje = str(e)[:500]
        c.save(update_fields=["intentos", "mensaje"])
        raise
    c.estado, c.mensaje = res.estado, res.mensaje[:500]
    c.enlace_pdf, c.enlace_xml = res.enlace_pdf or c.enlace_pdf, res.enlace_xml or c.enlace_xml
    c.hash, c.qr = res.hash or c.hash, res.qr or c.qr
    c.enviado_en = c.enviado_en or timezone.now()
    c.save()
    return c


def _config_de(c):
    """Si se cambió de proveedor, lo ya emitido se sigue consultando con el que lo emitió (misma ruta y token)."""
    config = Config.cargar()
    config.proveedor = c.proveedor
    return config


def enviar_seguro(c):
    """Para usar justo después de vender: nunca rompe la venta. Devuelve el comprobante (o None)."""
    if c is None:
        return None
    try:
        enviar(c)
    except ErrorConexion:
        pass
    except Exception:  # noqa: BLE001  (cualquier sorpresa del proveedor: queda pendiente para reintentar)
        log.exception("Error al enviar %s", c)
        Comprobante.objects.filter(pk=c.pk).update(mensaje="Error inesperado al enviar; se reintentará.")
    c.refresh_from_db()
    if c.estado not in POR_ENVIAR:  # hay internet: de paso van 2 atrasados como mucho (con más, el cajero esperaría).
        reenviar_pendientes(limite=2, excluir=c.pk)  # El resto lo reenvía la tarea programada o el botón Reenviar.
    return c


def vence_envio(c):
    """Último día en que SUNAT acepta el comprobante."""
    return c.fecha + timedelta(days=PLAZO_SUNAT_DIAS)


def atrasados(minutos=60):
    """Comprobantes que siguen sin respuesta de SUNAT pasado un rato desde que se emitieron (los más urgentes primero)."""
    return (Comprobante.objects.filter(estado__in=POR_ENVIAR, creado__lt=timezone.now() - timedelta(minutes=minutos))
            .order_by("fecha", "id"))


def reenviar_pendientes(limite=30, excluir=None):
    """Pendientes y enviados sin respuesta: se intentan de nuevo (los más antiguos primero). Devuelve (ok, fallidos).
    Corre con `python manage.py reenviar_comprobantes` (tarea programada) y, de 2 en 2, después de cada envío que sí tuvo respuesta."""
    ok = mal = 0
    for c in Comprobante.objects.filter(estado__in=POR_ENVIAR).exclude(pk=excluir).order_by("id")[:limite]:
        try:
            enviar(c)
            ok += 1
        except Exception:  # noqa: BLE001
            mal += 1
    return ok, mal


def anular_por_venta(venta, usuario, motivo):
    """Al anular una venta: nota de crédito para cada comprobante suyo que siga vigente."""
    notas = []
    for c in venta.comprobantes.filter(tipo__in=[Comprobante.Tipo.BOLETA, Comprobante.Tipo.FACTURA]).exclude(estado=Comprobante.Estado.RECHAZADO):
        if not c.anulado:
            notas.append(nota_credito(c, motivo, usuario))
    return notas
