"""Bienes del negocio (función «bienes»): máquinas, equipos y muebles. Única puerta para registrarlos, darlos de baja,
calcular lo que valen hoy y su mantenimiento.

- Su **compra no es gasto**: el dinero sale (de una caja o fuera de caja, motivo «Equipo, máquina o mueble») y se ve en el
  flujo de dinero, pero no resta en la ganancia; el bien suma al capital (reportes.finanzas.valor_hoy).
- **Valor hoy:** lo que costó menos una parte igual por cada mes que pasó, hasta llegar a cero al terminar los años que dura.
- **Mantenimiento:** es gasto (tipo «Mantenimiento y reparaciones»), ligado al bien. Cada gasto ligado, o «Revisado sin costo»,
  cuenta como la última revisión; la próxima toca a los meses que se indicaron.
"""
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from django.db import transaction
from django.utils import timezone

from .models import Bien, MovimientoCaja, SesionCaja, TipoGasto
from .servicios import CajaError, gasto_fuera_de_caja, movimiento

CERO = Decimal("0")
CENT = Decimal("0.01")
DE_MI_CAJA, FUERA, YA_LO_TENIA = "caja", "fuera", "tenia"
TIPO_MANTENIMIENTO = "Mantenimiento y reparaciones"


def _meses(desde, hasta):
    """Meses completos entre dos fechas."""
    m = (hasta.year - desde.year) * 12 + hasta.month - desde.month
    if hasta.day < desde.day:
        m -= 1
    return max(m, 0)


def _sumar_meses(d, n):
    m = d.month - 1 + n
    a, m = d.year + m // 12, m % 12 + 1
    dias = [31, 29 if a % 4 == 0 and (a % 100 or a % 400 == 0) else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][m - 1]
    return date(a, m, min(d.day, dias))


def por_mes(b):
    """Lo que pierde de valor cada mes."""
    return (b.costo / (b.vida_anios * 12)).quantize(CENT, ROUND_HALF_UP)


def valor(b, hoy=None):
    """Lo que vale hoy. Dado de baja o anulado: nada."""
    if not b.activo:
        return CERO
    hoy = hoy or timezone.localdate()
    meses = _meses(b.fecha_compra, hoy)
    total = b.vida_anios * 12
    if meses >= total:
        return CERO
    return (b.costo * (total - meses) / total).quantize(CENT, ROUND_HALF_UP)


def proxima_revision(b):
    """Cuándo toca revisarlo: desde la última revisión o, si nunca se anotó, desde que se compró o se registró (lo más
    reciente: un equipo viejo recién registrado no aparece atrasado de golpe). Sin «revisar cada»: None."""
    if not b.mantener_cada or not b.activo:
        return None
    base = b.revisado_en or max(b.fecha_compra, timezone.localtime(b.creado_en).date() if b.creado_en else b.fecha_compra)
    return _sumar_meses(base, b.mantener_cada)


def activos():
    return Bien.objects.filter(anulado=False, baja_en__isnull=True)


def total(hoy=None):
    """Lo que valen hoy todos los bienes (para el capital)."""
    return sum((valor(b, hoy) for b in activos()), CERO)


def por_revisar(hoy=None, dias=0):
    """Los bienes a los que ya les toca mantenimiento (o les toca en los próximos `dias`), el más atrasado primero."""
    hoy = hoy or timezone.localdate()
    filas = [(proxima_revision(b), b) for b in activos().exclude(mantener_cada__isnull=True)]
    return [b for p, b in sorted(filas, key=lambda x: x[0]) if (p - hoy).days <= dias]


def tipo_mantenimiento():
    return TipoGasto.objects.filter(nombre=TIPO_MANTENIMIENTO, activo=True).first()


def _anotar(accion, texto, b, usuario):
    from core.bitacora import anotar

    anotar(accion, texto, objeto=b, usuario=usuario)


def _caja_de(usuario):
    s = SesionCaja.abierta_de(usuario)
    if s is None:
        raise CajaError("No tienes una caja abierta. Ábrela o elige «Fuera de caja».")
    return s


def registrar(usuario, pago, nombre, fecha_compra, costo, vida_anios=5, detalle="", mantener_cada=None, revisado_en=None):
    """Un bien nuevo. `pago`: de mi caja (sale del cajón y cuenta en su cuadre), fuera de caja (transferencia, Yape, dinero de
    la casa) o ya lo tenía (comprado antes de usar el sistema: no mueve dinero)."""
    if fecha_compra > timezone.localdate():
        raise CajaError("La fecha de compra no puede ser futura.")
    if pago not in (DE_MI_CAJA, FUERA, YA_LO_TENIA):
        raise CajaError("Indica cómo se pagó.")
    if revisado_en and (revisado_en > timezone.localdate() or revisado_en < fecha_compra):
        raise CajaError("La última revisión debe ser entre la compra y hoy.")
    with transaction.atomic():
        b = Bien.objects.create(nombre=" ".join(nombre.split()), detalle=detalle, fecha_compra=fecha_compra, costo=costo,
                                vida_anios=vida_anios, mantener_cada=mantener_cada, revisado_en=revisado_en, creado_por=usuario)
        concepto = f"Compra: {b.nombre}"
        if pago == DE_MI_CAJA:
            movimiento(_caja_de(usuario), MovimientoCaja.Tipo.EGRESO, costo, concepto, usuario, MovimientoCaja.Categoria.BIEN, bien=b)
        elif pago == FUERA:
            gasto_fuera_de_caja(costo, concepto, usuario, MovimientoCaja.Categoria.BIEN, fecha_compra, bien=b)
        como = {DE_MI_CAJA: "de su caja", FUERA: "fuera de caja", YA_LO_TENIA: "ya lo tenía"}[pago]
        _anotar("bien.nuevo", f"Bien «{b.nombre}» de S/ {costo:.2f} ({como})", b, usuario)
    return b


def compra(b):
    """El movimiento con que se pagó (None si ya lo tenía)."""
    return b.movimientos.filter(categoria=MovimientoCaja.Categoria.BIEN, tipo=MovimientoCaja.Tipo.EGRESO).first()


def revisado(b, fecha, usuario=None, anotar=False):
    """Cuenta como la última revisión si es más reciente que la anterior."""
    if b.revisado_en is None or fecha > b.revisado_en:
        b.revisado_en = fecha
        b.save(update_fields=["revisado_en"])
    if anotar:
        _anotar("bien.revisado", f"Bien «{b.nombre}» revisado el {fecha:%d/%m/%Y} (sin costo)", b, usuario)


def mantenimiento(b, usuario, fecha, detalle, monto=None, pago=FUERA):
    """Registra un mantenimiento. Con monto es un gasto (tipo «Mantenimiento y reparaciones») ligado al bien, de la caja o
    fuera de caja; sin monto solo anota la revisión."""
    if not b.activo:
        raise CajaError("Ese bien ya no está en uso.")
    if fecha > timezone.localdate():
        raise CajaError("La fecha no puede ser futura.")
    detalle = " ".join((detalle or "").split())
    if not monto:
        revisado(b, fecha, usuario, anotar=True)
        return None
    concepto = f"Mantenimiento: {b.nombre}" + (f" – {detalle}" if detalle else "")
    C = MovimientoCaja.Categoria
    if pago == DE_MI_CAJA:
        m = movimiento(_caja_de(usuario), MovimientoCaja.Tipo.EGRESO, monto, concepto, usuario, C.GASTO,
                       tipo_gasto=tipo_mantenimiento(), bien=b)
    else:
        m = gasto_fuera_de_caja(monto, concepto, usuario, C.GASTO, fecha, tipo_gasto=tipo_mantenimiento(), bien=b)
    return m


def dar_de_baja(b, usuario, motivo, detalle="", venta=None, a_mi_caja=False):
    """Deja de usarse: ya no suma al capital ni pide mantenimiento; su historia queda. Si se vendió y el dinero entró a la
    caja, entra como ingreso de esa caja."""
    if motivo not in Bien.Baja.values:
        raise CajaError("Indica por qué.")
    with transaction.atomic():
        b = Bien.objects.select_for_update().get(pk=b.pk)
        if not b.activo:
            raise CajaError("Ese bien ya no está en uso.")
        if venta and motivo == Bien.Baja.VENDIDO and a_mi_caja:
            movimiento(_caja_de(usuario), MovimientoCaja.Tipo.INGRESO, venta, f"Venta: {b.nombre}", usuario,
                       MovimientoCaja.Categoria.BIEN, bien=b)
        b.baja_en, b.baja_motivo, b.baja_por = timezone.localdate(), motivo, usuario
        b.baja_detalle = " ".join((detalle or "").split())[:150]
        if venta and motivo == Bien.Baja.VENDIDO:
            b.baja_detalle = (f"En S/ {venta:.2f}. " + b.baja_detalle).strip()[:150]
        b.save(update_fields=["baja_en", "baja_motivo", "baja_por", "baja_detalle"])
        _anotar("bien.baja", f"Bien «{b.nombre}» dado de baja: {b.get_baja_motivo_display()}. {b.baja_detalle}".strip(), b, usuario)
    return b


def anular(b, usuario, motivo):
    """Registrado por error. Si se pagó fuera de caja, ese pago también se anula; lo que salió de una caja queda en su cierre
    (si el dinero no salió, se corrige con «Meter dinero»)."""
    motivo = " ".join(str(motivo or "").split())[:200]
    if not motivo:
        raise CajaError("Indica el motivo.")
    with transaction.atomic():
        b = Bien.objects.select_for_update().get(pk=b.pk)
        if b.anulado:
            raise CajaError("Ese bien ya estaba anulado.")
        if b.movimientos.filter(categoria=MovimientoCaja.Categoria.GASTO, anulado=False).exists():
            raise CajaError("Tiene mantenimientos registrados: dalo de baja en lugar de anularlo.")
        ahora = timezone.now()
        b.anulado, b.anulado_en, b.anulado_por, b.motivo_anulacion = True, ahora, usuario, motivo
        b.save(update_fields=["anulado", "anulado_en", "anulado_por", "motivo_anulacion"])
        pago = compra(b)
        de_caja = None
        if pago and not pago.anulado:
            if pago.sesion_id is None:
                pago.anulado, pago.anulado_en, pago.anulado_por, pago.motivo_anulacion = True, ahora, usuario, f"Bien anulado: {motivo}"
                pago.save(update_fields=["anulado", "anulado_en", "anulado_por", "motivo_anulacion"])
            else:
                de_caja = pago.sesion
        _anotar("bien.anulado", f"Bien «{b.nombre}» anulado: {motivo}", b, usuario)
    return de_caja
