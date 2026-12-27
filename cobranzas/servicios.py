"""Inscribir, generar cuotas, cobrar, anular, dar de baja. Las reglas de cobranza están todas aquí."""
import calendar
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from core.utils import dias, enlace_whatsapp as _enlace_wa

from django.db import transaction
from django.db.models import Count, DecimalField, ExpressionWrapper, F, Max, Min, Q, Sum
from django.utils import timezone

from .models import CERO, Asistencia, Config, Congelamiento, Cuota, Inscripcion, Pago, PagoCuota, Plan

MESES = ["ene.", "feb.", "mar.", "abr.", "may.", "jun.", "jul.", "ago.", "set.", "oct.", "nov.", "dic."]
POR_BAJA = "Por baja"
_DEC = DecimalField(max_digits=12, decimal_places=2)
PENDIENTE = ExpressionWrapper(F("monto") + F("mora") - F("pagado"), output_field=_DEC)


class CobranzaError(Exception):
    pass


def modulo_activo():
    from core.permisos import modulos_activos

    return "cobranzas" in modulos_activos()


def _monto(valor, minimo=Decimal("0.01")):
    try:
        m = Decimal(str(valor).replace(",", ".")).quantize(Decimal("0.01"))
    except (InvalidOperation, TypeError, ValueError):
        raise CobranzaError("Monto no válido.")
    if m < minimo:
        raise CobranzaError("El monto debe ser mayor que cero." if minimo else "El monto no puede ser negativo.")
    return m


# --- Fechas y nombres de las cuotas ------------------------------------------------

def sumar_meses(fecha, meses, dia):
    total = fecha.month - 1 + meses
    anio, mes = fecha.year + total // 12, total % 12 + 1
    return date(anio, mes, min(dia, calendar.monthrange(anio, mes)[1]))


MESES_POR = {Plan.Frecuencia.MENSUAL: 1, Plan.Frecuencia.TRIMESTRAL: 3, Plan.Frecuencia.SEMESTRAL: 6, Plan.Frecuencia.ANUAL: 12}
NOMBRE_PERIODO = {Plan.Frecuencia.TRIMESTRAL: "Trimestre", Plan.Frecuencia.SEMESTRAL: "Semestre", Plan.Frecuencia.ANUAL: "Año"}


def siguiente_vence(insc, vence):
    """Cuándo vence la cuota que sigue a la que vence en `vence`: cada periodo cuenta desde el anterior, así que al
    congelar basta con correr las cuotas que vienen."""
    f = insc.plan.frecuencia
    if f == Plan.Frecuencia.SEMANAL:
        return vence + timedelta(days=7)
    if f == Plan.Frecuencia.QUINCENAL:
        return vence + timedelta(days=15)
    return sumar_meses(vence, MESES_POR.get(f, 1), insc.dia_pago)  # por meses: vence en su día de pago


def vence_cuota(insc, k):
    """Fecha en que vence la cuota k (1, 2, 3…), contando desde el inicio. La primera vence el día que empieza."""
    vence = insc.inicio
    if insc.plan.frecuencia != Plan.Frecuencia.UNICO:
        for _ in range(max(0, k - 1)):
            vence = siguiente_vence(insc, vence)
    return vence


def concepto_cuota(insc, k, vence):
    plan = insc.plan
    if plan.frecuencia == Plan.Frecuencia.UNICO:
        return plan.nombre[:80]
    if plan.num_cuotas:
        return f"Cuota {k} de {plan.num_cuotas}"
    if plan.frecuencia == Plan.Frecuencia.MENSUAL:
        return f"Mensualidad {MESES[vence.month - 1]} {vence.year}"
    if plan.frecuencia in NOMBRE_PERIODO:
        return f"{NOMBRE_PERIODO[plan.frecuencia]} desde {MESES[vence.month - 1]} {vence.year}"
    return f"{'Semana' if plan.frecuencia == Plan.Frecuencia.SEMANAL else 'Quincena'} del {vence:%d/%m}"


def total_cuotas(plan):
    """Cuántas cuotas tiene el plan en total (None = sin fin)."""
    if plan.frecuencia == Plan.Frecuencia.UNICO:
        return 1
    return plan.num_cuotas or None


def monto_cuota(insc, k, precio=None):
    """Lo que vale la cuota k: su precio, con el descuento de la promoción si es de sus primeras cuotas."""
    precio = insc.precio if precio is None else precio
    if insc.promo_pct and 1 <= k <= insc.promo_meses:
        return (precio * (100 - insc.promo_pct) / 100).quantize(Decimal("0.01"))
    return precio


def generar(insc, hoy=None, extra=0, desde=None, cfg=None):
    """Crea las cuotas que faltan: todas si el plan tiene un número fijo; si no tiene fin, las que ya vencieron o
    vencen pronto (según los días de aviso) y `extra` más para pagar por adelantado. Con `desde`, la primera cuota nueva
    vence ese día en vez de seguir a la anterior (al volver después de una baja). Devuelve cuántas creó."""
    if insc.estado == Inscripcion.Estado.BAJA:
        return 0
    hoy = hoy or timezone.localdate()
    hasta = hoy + timedelta(days=(cfg or Config.cargar()).dias_aviso)
    previa = insc.cuotas.filter(numero__gt=0).order_by("-numero").first()
    ultima, vence = (previa.numero, previa.vence) if previa else (0, None)
    tope = total_cuotas(insc.plan)
    nuevas = []
    k = ultima + 1
    while tope is None or k <= tope:
        if desde is not None:
            vence, desde = desde, None
        else:
            vence = insc.inicio if vence is None or insc.plan.frecuencia == Plan.Frecuencia.UNICO else siguiente_vence(insc, vence)
        if tope is None and k > 1 and vence > hasta and extra <= 0:
            break
        if tope is None and k > 1 and vence > hasta:
            extra -= 1
        nuevas.append(Cuota(inscripcion=insc, numero=k, concepto=concepto_cuota(insc, k, vence), vence=vence, monto=monto_cuota(insc, k),
                            nota=f"Promoción {insc.promo_pct}%" if monto_cuota(insc, k) != insc.precio else ""))
        k += 1
        if len(nuevas) > 400:  # por si acaso (una inscripción semanal muy antigua)
            break
    if nuevas:
        Cuota.objects.bulk_create(nuevas, ignore_conflicts=True)
    return len(nuevas)


def al_dia(hoy=None):
    """Lo que el sistema hace solo, cada vez que alguien mira la cobranza: genera las cuotas nuevas de los planes
    sin fin y, si está activada, pone la mora a las cuotas atrasadas. No necesita tareas programadas."""
    hoy = hoy or timezone.localdate()
    cfg = Config.cargar()
    hasta = hoy + timedelta(days=cfg.dias_aviso)
    pendientes = (Inscripcion.objects.filter(estado=Inscripcion.Estado.ACTIVA, plan__num_cuotas=0)
                  .exclude(plan__frecuencia=Plan.Frecuencia.UNICO).select_related("plan")
                  .annotate(ultima=Max("cuotas__vence", filter=Q(cuotas__numero__gt=0))))
    for insc in pendientes.filter(Q(ultima__isnull=True) | Q(ultima__lt=hasta)):
        # a quien su próxima cuota todavía no le toca no se le consulta nada (antes eran 2 consultas por socio en cada visita)
        if insc.ultima is not None and siguiente_vence(insc, insc.ultima) > hasta:
            continue
        generar(insc, hoy, cfg=cfg)
    # pases y paquetes con días de vigencia: terminan solos cuando se acaban sus días
    for insc in (Inscripcion.objects.filter(estado=Inscripcion.Estado.ACTIVA, plan__frecuencia=Plan.Frecuencia.UNICO,
                                            plan__duracion_dias__gt=0, inicio__lt=hoy).select_related("plan")):
        if vigencia(insc, hoy)["hasta"] < hoy:
            _revisar_terminada(insc)
    if cfg.cobra_mora:
        limite = hoy - timedelta(days=cfg.dias_gracia)
        (Cuota.objects.filter(anulada=False, mora=0, mora_perdonada=False, numero__gt=0, vence__lt=limite,
                              pagado__lt=F("monto"))
         .update(mora=cfg.mora_monto))


# --- Inscribir, cambiar y dar de baja -----------------------------------------------

def inscribir(cliente, plan, usuario, inicio=None, precio=None, dia_pago=None, alumno="", nota="", cobrar_matricula=True):
    if not plan.activo:
        raise CobranzaError("Ese plan está desactivado.")
    if cliente is None:
        raise CobranzaError("Elige o escribe el cliente.")
    inicio = inicio or timezone.localdate()
    precio = plan.precio if precio in (None, "") else _monto(precio, CERO)
    alumno = " ".join(str(alumno or "").split())[:120]
    if alumno.lower() == cliente.nombre.lower():
        alumno = ""
    repetida = Inscripcion.objects.filter(cliente=cliente, plan=plan, alumno=alumno, estado=Inscripcion.Estado.ACTIVA).first()
    if repetida:
        raise CobranzaError(f"{repetida.quien} ya está inscrito en {plan.nombre}.")
    # promoción para nuevos: solo quien nunca fue socio (en ningún plan); los que vuelven o cambian de plan no.
    # Con alumno (el hijo), cuenta ese alumno: el segundo hijo de un papá que ya paga sí es nuevo.
    nuevo = not Inscripcion.objects.filter(cliente=cliente, alumno=alumno).exists()
    promo = plan.promo_vigente() and nuevo
    with transaction.atomic():
        insc = Inscripcion.objects.create(cliente=cliente, plan=plan, precio=precio, inicio=inicio,
                                          dia_pago=dia_pago or inicio.day, alumno=alumno, nota=str(nota or "")[:200], usuario=usuario,
                                          promo_pct=plan.promo_pct if promo else 0, promo_meses=plan.promo_meses if promo else 0)
        if precio != plan.precio:
            from core.bitacora import anotar

            anotar("cobranza.precio_especial", f"{insc.quien} inscrito en {plan.nombre} a S/ {precio:.2f} (el plan cuesta S/ {plan.precio:.2f})",
                   objeto=insc, usuario=usuario, antes={"precio": plan.precio}, despues={"precio": precio})
        if plan.matricula and cobrar_matricula:
            Cuota.objects.create(inscripcion=insc, numero=0, concepto="Matrícula", vence=inicio, monto=plan.matricula)
        generar(insc)
    return insc


def cambiar_precio(insc, precio, usuario=None, anotar_cambio=True):
    """El precio nuevo vale para las cuotas que todavía no se pagaron nada y no han vencido, y para las que vengan."""
    precio = _monto(precio, CERO)
    with transaction.atomic():
        if anotar_cambio and precio != insc.precio:
            from core.bitacora import anotar

            anotar("cobranza.precio_especial", f"{insc.quien} ({insc.plan.nombre}): de S/ {insc.precio:.2f} a S/ {precio:.2f}",
                   objeto=insc, usuario=usuario, antes={"precio": insc.precio}, despues={"precio": precio})
        insc.precio = precio
        insc.save(update_fields=["precio"])
        n = 0
        for q in insc.cuotas.filter(numero__gt=0, pagado=0, anulada=False, vence__gte=timezone.localdate()):
            q.monto = monto_cuota(insc, q.numero)  # las de la promoción siguen con su descuento
            q.save(update_fields=["monto"])
            n += 1
    return n


def aplicar_precio_plan(plan, anterior, hoy=None):
    """El plan cambió de precio: lo cobran desde su próxima cuota sin pagar los inscritos (activos) que pagaban el precio
    del plan. Los que tienen precio especial o beca se quedan. Devuelve [{"insc", "desde", "wa"}] para avisarles."""
    hoy = hoy or timezone.localdate()
    salida = []
    for insc in (Inscripcion.objects.filter(plan=plan, estado=Inscripcion.Estado.ACTIVA, precio=anterior)
                 .select_related("cliente", "plan")):
        cambiar_precio(insc, plan.precio, anotar_cambio=False)  # el cambio del plan se anota una vez (cobranza.precio_plan)
        proxima = insc.cuotas.filter(numero__gt=0, pagado=0, anulada=False, vence__gte=hoy).order_by("vence").first()
        desde = proxima.vence if proxima else None
        texto = (f"Hola {insc.cliente.nombre.split()[0]}, te avisamos que "
                 + (f"desde el {desde:%d/%m/%Y} " if desde else "desde tu próximo pago ")
                 + f"{insc.plan.nombre}" + (f" ({insc.alumno})" if insc.alumno else "")
                 + f" será S/ {plan.precio:.2f}. ¡Gracias por seguir con nosotros!")
        salida.append({"insc": insc, "desde": desde,
                       "wa": _enlace_wa(insc.cliente.telefono, texto) if insc.cliente.whatsapp else ""})
    return salida


def dar_baja(insc, usuario, motivo=""):
    if insc.estado == Inscripcion.Estado.BAJA:
        raise CobranzaError("Ya estaba de baja.")
    hoy = timezone.localdate()
    with transaction.atomic():
        insc.estado, insc.fin, insc.motivo_baja = Inscripcion.Estado.BAJA, hoy, " ".join(str(motivo or "").split())[:200]
        insc.save(update_fields=["estado", "fin", "motivo_baja"])
        # Las cuotas que aún no vencen y no se pagaron se quitan; lo vencido se sigue debiendo
        n = insc.cuotas.filter(vence__gt=hoy, pagado=0, anulada=False).update(anulada=True, nota=POR_BAJA)
    return n


NO_VINO = "No vino"


def ya_no_vienen(hoy=None):
    """Mensualidades activas con una cuota vencida hace `dias_baja` días o más, sin pagar nada, y, si se usa Control de
    ingreso, sin haber entrado desde que venció. Es solo una sugerencia: alguien decide darlos de baja.
    Devuelve [{"insc", "desde", "deuda", "ultimo"}] del que dejó de venir hace más tiempo al más reciente."""
    from core.models import Ajustes

    dias = Config.cargar().dias_baja
    if not dias:
        return []
    hoy = hoy or timezone.localdate()
    limite = hoy - timedelta(days=dias)
    primeras = (Cuota.objects.filter(inscripcion__estado=Inscripcion.Estado.ACTIVA, inscripcion__plan__num_cuotas=0,
                                     numero__gt=0, anulada=False, pagado=0)
                .exclude(inscripcion__plan__frecuencia=Plan.Frecuencia.UNICO)
                .values("inscripcion").annotate(desde=Min("vence")).filter(desde__lte=limite))
    desde = {f["inscripcion"]: f["desde"] for f in primeras}
    if not desde:
        return []
    ultimos = {}
    if Ajustes.cargar().usa_ingreso:
        ultimos = dict(Asistencia.objects.filter(inscripcion__in=desde).values("inscripcion")
                       .annotate(u=Max("fecha")).values_list("inscripcion", "u"))
    salida = []
    for insc in Inscripcion.objects.filter(pk__in=desde).select_related("cliente", "plan"):
        u = ultimos.get(insc.pk)
        ultimo = timezone.localtime(u).date() if u else None
        if ultimo and ultimo >= desde[insc.pk]:
            continue  # vino después de que venció: no es que ya no venga, es que no paga
        deuda = sum((c.pendiente for c in insc.cuotas.filter(anulada=False)), CERO)
        salida.append({"insc": insc, "desde": desde[insc.pk], "deuda": deuda, "ultimo": ultimo})
    salida.sort(key=lambda x: x["desde"])
    return salida


def baja_por_ausencia(insc, usuario):
    """Lo da de baja porque ya no viene: las cuotas que no pagó nada y que vencieron después de la última vez que entró
    (o todas las que no pagó nada, si no se usa Control de ingreso) se exoneran con motivo «No vino». Lo que pagó en
    parte y la matrícula se siguen debiendo. Devuelve cuántas cuotas se exoneraron."""
    from core.models import Ajustes

    if not insc.activa:
        raise CobranzaError(f"{insc.quien} ya no está activo.")
    with transaction.atomic():
        cuotas = insc.cuotas.filter(numero__gt=0, anulada=False, pagado=0, vence__lte=timezone.localdate())
        if Ajustes.cargar().usa_ingreso:
            u = insc.asistencias.aggregate(u=Max("fecha"))["u"]
            if u:
                cuotas = cuotas.filter(vence__gt=timezone.localtime(u).date())
        n = 0
        for c in cuotas:
            exonerar(c, usuario, NO_VINO)
            n += 1
        dar_baja(insc, usuario, "Dejó de venir")
    return n


def tiene_precio_especial(insc):
    """Si su precio lo puso alguien a mano (descuento o beca): lo dice la última anotación de precio especial."""
    from core.models import Bitacora

    ultima = (Bitacora.objects.filter(accion="cobranza.precio_especial", objeto_tipo="inscripcion", objeto_id=str(insc.pk))
              .order_by("-n").values_list("despues", flat=True).first())
    try:
        return ultima is not None and Decimal(str(ultima.get("precio"))) == insc.precio
    except Exception:
        return False


def reactivar(insc, usuario=None):
    """Vuelve después de una baja. Si el plan no tiene fin (mensualidad), empieza de nuevo desde hoy: no se le cobran
    los meses que no vino, su día de pago pasa a ser hoy y paga el precio actual del plan, salvo que tenga precio especial
    o beca. Lo que debía antes de irse se sigue debiendo. Un plan con número fijo de cuotas retoma las que le faltaban."""
    if insc.estado != Inscripcion.Estado.BAJA:
        raise CobranzaError("La inscripción no está de baja.")
    hoy = timezone.localdate()
    with transaction.atomic():
        insc.estado, insc.fin, insc.motivo_baja = Inscripcion.Estado.ACTIVA, None, ""
        if not insc.plan.es_indefinido:
            insc.save(update_fields=["estado", "fin", "motivo_baja"])
            insc.cuotas.filter(anulada=True, nota=POR_BAJA).update(anulada=False, nota="")
            generar(insc)
            _revisar_terminada(insc)
            return
        antes = insc.precio
        if not (tiene_precio_especial(insc) and insc.precio < insc.plan.precio):
            insc.precio = insc.plan.precio
        insc.dia_pago = hoy.day
        insc.save(update_fields=["estado", "fin", "motivo_baja", "precio", "dia_pago"])
        # Si ya tenía generada una cuota que vence hoy o después (se fue y volvió el mismo día), esa sigue
        if insc.cuotas.filter(numero__gt=0, anulada=False, vence__gte=hoy).exists():
            generar(insc)
        else:
            generar(insc, desde=hoy)
        from core.bitacora import anotar

        anotar("cobranza.reactivar", f"{insc.quien} vuelve a {insc.plan.nombre} desde el {hoy:%d/%m/%Y} a S/ {insc.precio:.2f}",
               objeto=insc, usuario=usuario, antes={"precio": antes}, despues={"precio": insc.precio, "dia_pago": insc.dia_pago})


def adelantar(insc, n=1):
    """Genera los siguientes periodos para pagarlos por adelantado (solo planes sin fin)."""
    if not insc.activa:
        raise CobranzaError("La inscripción no está activa.")
    if not insc.plan.es_indefinido:
        raise CobranzaError("Este plan ya tiene todas sus cuotas generadas.")
    hoy = timezone.localdate()
    generar(insc, hoy)  # primero lo que toca
    return generar(insc, hoy, extra=max(1, min(int(n or 1), 12)))


@transaction.atomic
def exonerar(cuota, usuario, motivo):
    motivo = " ".join(str(motivo or "").split())[:200]
    if not motivo:
        raise CobranzaError("Indica el motivo.")
    cuota = Cuota.objects.select_for_update().select_related("inscripcion__plan", "inscripcion__cliente").get(pk=cuota.pk)  # no a la vez que un cobro
    if cuota.anulada:
        raise CobranzaError("Esa cuota ya estaba exonerada.")
    if cuota.pagada:
        raise CobranzaError("Esa cuota ya está pagada.")
    cuota.anulada = True
    cuota.nota = f"Exonerada por {usuario.get_full_name() or usuario.username}: {motivo}"[:200]
    cuota.save(update_fields=["anulada", "nota"])
    from core.bitacora import anotar

    anotar("cuota.exonerada", f"{cuota.concepto} de {cuota.inscripcion.quien} (S/ {cuota.pendiente:.2f}) exonerada: {motivo}",
           objeto=cuota.inscripcion, usuario=usuario)
    _revisar_terminada(cuota.inscripcion)


def quitar_mora(cuota, usuario=None, motivo=""):
    if not cuota.mora:
        raise CobranzaError("Esa cuota no tiene mora.")
    antes = cuota.mora
    cuota.mora = max(CERO, min(cuota.mora, cuota.pagado - cuota.monto))  # lo que ya pagó de mora no se devuelve
    cuota.mora_perdonada = True
    cuota.save(update_fields=["mora", "mora_perdonada"])
    from core.bitacora import anotar

    anotar("cuota.mora", f"Mora de {cuota.concepto} de {cuota.inscripcion.quien} perdonada (S/ {antes - cuota.mora:.2f})"
           + (f" · {m}" if (m := " ".join(str(motivo or "").split())[:200]) else ""),
           objeto=cuota.inscripcion, usuario=usuario)
    _revisar_terminada(cuota.inscripcion)


def _revisar_terminada(insc):
    """Un plan con número fijo de cuotas termina cuando no le queda nada por pagar."""
    if insc.plan.es_indefinido or insc.estado == Inscripcion.Estado.BAJA:
        return
    queda = insc.cuotas.filter(anulada=False, pagado__lt=F("monto") + F("mora")).exists()
    if not queda and insc.plan.frecuencia == Plan.Frecuencia.UNICO and insc.plan.duracion_dias:
        fin = vigencia(insc)["hasta"]  # un pase o paquete pagado sigue activo mientras dure
        queda = fin is not None and fin >= timezone.localdate()
    estado = Inscripcion.Estado.ACTIVA if queda else Inscripcion.Estado.TERMINADA
    if insc.estado != estado:
        insc.estado = estado
        insc.fin = None if queda else timezone.localdate()
        insc.save(update_fields=["estado", "fin"])


# --- Cobrar y anular -----------------------------------------------------------------

def pendientes(cliente):
    """Cuotas que le falta pagar al cliente, de la más antigua a la más nueva."""
    return (Cuota.objects.filter(inscripcion__cliente=cliente, anulada=False)
            .annotate(falta=PENDIENTE).filter(falta__gt=0).select_related("inscripcion__plan").order_by("vence", "numero", "id"))


def cobrar(cliente, cuotas_ids, monto, metodo, usuario, nota="", referencia="", comprobante=None):
    """Registra un pago y lo reparte entre las cuotas elegidas, empezando por la más antigua.
    Puede ser menos que el total (pago a cuenta). El dinero entra a la caja abierta de quien cobra.
    `comprobante` (facturacion.servicios.desde_formulario): boleta o factura del pago; queda en `pago._comprobante`."""
    from caja.servicios import CajaError, sesion_para_vender
    from core.models import Ajustes
    from ventas.models import MetodoPago

    monto = _monto(monto)
    if metodo == MetodoPago.CREDITO or metodo not in Ajustes.cargar().metodos_aceptados:
        raise CobranzaError("Método de pago no válido.")
    from ventas.servicios import falta_operacion

    if error := falta_operacion(metodo, referencia):
        raise CobranzaError(error)
    ids = [int(i) for i in cuotas_ids if str(i).isdigit()]
    if not ids:
        raise CobranzaError("Marca qué cuotas paga.")
    try:
        sesion = sesion_para_vender(usuario)
    except CajaError as e:
        raise CobranzaError(str(e))
    from caja.servicios import bloquear_abierta

    with transaction.atomic():
        try:
            bloquear_abierta(sesion)
        except CajaError as e:
            raise CobranzaError(str(e))
        cuotas = list(Cuota.objects.select_for_update().filter(pk__in=ids, inscripcion__cliente=cliente, anulada=False)
                      .order_by("vence", "numero", "id"))
        cuotas = [c for c in cuotas if c.pendiente > 0]
        if not cuotas:
            raise CobranzaError("Esas cuotas ya están pagadas.")
        total = sum((c.pendiente for c in cuotas), CERO)
        if monto > total:
            raise CobranzaError(f"Las cuotas marcadas suman S/ {total:.2f}; no se puede cobrar más.")
        pago = Pago.objects.create(cliente=cliente, monto=monto, metodo=metodo, usuario=usuario, sesion_caja=sesion,
                                   nota=str(nota or "")[:200], referencia=str(referencia or "")[:60])
        resto = monto
        for c in cuotas:
            if resto <= 0:
                break
            aplica = min(resto, c.pendiente)
            PagoCuota.objects.create(pago=pago, cuota=c, monto=aplica)
            c.pagado += aplica
            c.save(update_fields=["pagado"])
            resto -= aplica
        for insc in {c.inscripcion for c in cuotas}:
            _revisar_terminada(insc)
        if comprobante:
            from facturacion.servicios import crear_de_cuotas

            pago._comprobante = crear_de_cuotas(pago, comprobante, usuario)  # si falla, el cobro tampoco queda
    return pago


def anular_pago(pago, usuario, motivo):
    from caja.servicios import CajaError, devolver_efectivo
    from ventas.models import MetodoPago

    motivo = " ".join(str(motivo or "").split())[:200]
    if not motivo:
        raise CobranzaError("Indica el motivo.")
    with transaction.atomic():
        p = Pago.objects.select_for_update(of=("self",)).select_related("sesion_caja").get(pk=pago.pk)
        if p.anulado:
            raise CobranzaError("Ese pago ya estaba anulado.")
        if p.metodo == MetodoPago.EFECTIVO:
            try:
                devolver_efectivo(p.sesion_caja, p.monto, usuario, f"Anulación del recibo {p.numero} de {p.cliente}: {motivo}")
            except CajaError as e:
                raise CobranzaError(str(e))
        insc = set()
        for d in p.detalles.select_related("cuota__inscripcion__plan"):
            c = Cuota.objects.select_for_update().get(pk=d.cuota_id)
            c.pagado = max(CERO, c.pagado - d.monto)
            c.save(update_fields=["pagado"])
            insc.add(d.cuota.inscripcion)
        p.anulado, p.anulado_en, p.anulado_por, p.motivo_anulacion = True, timezone.now(), usuario, motivo
        p.save(update_fields=["anulado", "anulado_en", "anulado_por", "motivo_anulacion"])
        from core.bitacora import anotar

        anotar("cuota.pago_anulado", f"Recibo {p.numero} de {p.cliente} por S/ {p.monto:.2f} anulado: {motivo}", objeto=p, usuario=usuario)
        from facturacion.servicios import anular_de_cuotas

        p._notas = anular_de_cuotas(p, usuario, motivo)  # su boleta o factura, con nota de crédito
        for i in insc:
            _revisar_terminada(i)
    return p


# --- Consultas para las pantallas ----------------------------------------------------

def vencidas(hoy=None):
    hoy = hoy or timezone.localdate()
    return (Cuota.objects.filter(anulada=False, vence__lt=hoy).annotate(falta=PENDIENTE).filter(falta__gt=0)
            .select_related("inscripcion__cliente", "inscripcion__plan"))


def por_vencer(hoy=None, dias=None):
    hoy = hoy or timezone.localdate()
    dias = Config.cargar().dias_aviso if dias is None else dias
    return (Cuota.objects.filter(anulada=False, vence__gte=hoy, vence__lte=hoy + timedelta(days=dias),
                                 inscripcion__estado=Inscripcion.Estado.ACTIVA)
            .annotate(falta=PENDIENTE).filter(falta__gt=0)
            .select_related("inscripcion__cliente", "inscripcion__plan"))


def agrupar_por_cliente(cuotas, hoy=None):
    """[{cliente, cuotas, total, atraso, quienes}] ordenado por lo que más debe."""
    hoy = hoy or timezone.localdate()
    grupos = {}
    for c in cuotas:
        cli = c.inscripcion.cliente
        g = grupos.setdefault(cli.pk, {"cliente": cli, "cuotas": [], "total": CERO, "atraso": 0, "quienes": []})
        g["cuotas"].append(c)
        g["total"] += c.falta
        g["atraso"] = max(g["atraso"], (hoy - c.vence).days)
        if c.inscripcion.quien not in g["quienes"]:
            g["quienes"].append(c.inscripcion.quien)
    for g in grupos.values():
        g["cuotas"].sort(key=lambda c: (c.vence, c.numero))
    return sorted(grupos.values(), key=lambda g: (-g["total"], g["cliente"].nombre))


def mensaje(cliente, cuotas, hoy=None):
    """Texto del recordatorio por WhatsApp."""
    from core.models import Ajustes

    hoy = hoy or timezone.localdate()
    negocio = Ajustes.cargar().nombre_mostrar
    nombre = cliente.nombre.split()[0].title() if cliente.nombre else ""
    lineas = []
    total = CERO
    for c in cuotas:
        falta = getattr(c, "falta", None) or c.pendiente
        total += falta
        quien = f" de {c.inscripcion.alumno}" if c.inscripcion.alumno else ""
        cuando = f"venció el {c.vence:%d/%m}" if c.vence < hoy else ("vence hoy" if c.vence == hoy else f"vence el {c.vence:%d/%m}")
        lineas.append(f"• {c.concepto}{quien} ({c.inscripcion.plan.nombre}): S/ {falta:.2f}, {cuando}")
    texto = f"Hola {nombre}, te saludamos de {negocio}. Te recordamos lo pendiente:\n" + "\n".join(lineas)
    if len(lineas) > 1:
        texto += f"\nTotal: S/ {total:.2f}"
    return texto + "\n¡Gracias!"


def enlace_whatsapp(cliente, cuotas, hoy=None):
    if not cliente.whatsapp:
        return ""
    return _enlace_wa(cliente.telefono, mensaje(cliente, cuotas, hoy))


def resumen(hoy=None):
    """Números de la pantalla de inicio de Cobranzas."""
    hoy = hoy or timezone.localdate()
    inicio_mes = hoy.replace(day=1)
    venc = vencidas(hoy)
    pagos_mes = Pago.objects.filter(anulado=False, **dias("fecha", inicio_mes, hoy))
    return {
        "vencido": venc.aggregate(t=Sum("falta"))["t"] or CERO,
        "morosos": venc.values("inscripcion__cliente").distinct().count(),
        "por_vencer": por_vencer(hoy).aggregate(t=Sum("falta"))["t"] or CERO,
        "cobrado_mes": pagos_mes.aggregate(t=Sum("monto"))["t"] or CERO,
        "cobrado_hoy": pagos_mes.filter(**dias("fecha", hoy)).aggregate(t=Sum("monto"))["t"] or CERO,
        "activos": Inscripcion.objects.filter(estado=Inscripcion.Estado.ACTIVA).count(),
    }


# --- Gimnasios: vigencia, control de ingreso y congelar ------------------------------
# La vigencia sale de las mismas cuotas: cada cuota cubre su periodo (desde que vence hasta que vence la siguiente).
# El socio está al día mientras las cuotas pagadas (o exoneradas) lleguen hasta hoy. No hay una fecha aparte que cuadrar.

def _cubierta(q):
    """La cuota ya da derecho a entrar: pagada (la mora no cuenta) o exonerada (beca). La quitada por baja no."""
    return q.pagado >= q.monto or (q.anulada and q.nota != POR_BAJA)


def _congelados(insc):
    return list(insc.congelamientos.all())


def vigencia(insc, hoy=None):
    """Hasta cuándo puede entrar y el periodo pagado en el que está hoy.

    {"hasta": fecha o None (no vence), "desde": inicio del periodo de hoy, "fin_periodo": último día de ese periodo,
     "debe_desde": la primera cuota sin pagar (o None)}. Con `hasta` menor que el inicio, todavía no pagó nada."""
    hoy = hoy or timezone.localdate()
    plan = insc.plan
    cuotas = [q for q in insc.cuotas.all() if q.numero > 0]
    cuotas.sort(key=lambda q: q.numero)
    if plan.frecuencia == Plan.Frecuencia.UNICO:
        pagada = bool(cuotas) and _cubierta(cuotas[0])
        if not plan.duracion_dias:
            fin = None
        else:
            extra = sum(c.dias for c in _congelados(insc))
            fin = insc.inicio + timedelta(days=plan.duracion_dias - 1 + extra)
        return {"hasta": fin if pagada else insc.inicio - timedelta(days=1), "desde": insc.inicio, "fin_periodo": fin,
                "debe_desde": None if pagada else (cuotas[0] if cuotas else None)}
    hasta, desde, debe = insc.inicio - timedelta(days=1), insc.inicio, None
    for i, q in enumerate(cuotas):
        if not _cubierta(q):
            debe = q
            break
        siguiente = cuotas[i + 1].vence if i + 1 < len(cuotas) else siguiente_vence(insc, q.vence)
        hasta = siguiente - timedelta(days=1)
        if q.vence <= hoy:
            desde = q.vence
    # el periodo que contiene hoy (para contar clases), aunque no esté pagado
    fin_periodo = hasta
    for i, q in enumerate(cuotas):
        siguiente = cuotas[i + 1].vence if i + 1 < len(cuotas) else siguiente_vence(insc, q.vence)
        if q.vence <= hoy < siguiente:
            desde, fin_periodo = q.vence, siguiente - timedelta(days=1)
    return {"hasta": hasta, "desde": desde, "fin_periodo": fin_periodo, "debe_desde": debe}


def congelado_hoy(insc, hoy=None):
    hoy = hoy or timezone.localdate()
    return next((c for c in _congelados(insc) if c.desde <= hoy <= c.hasta), None)


def dia_mes(fecha, hoy):
    """«15/11» si es de este año; «15/11/2027» si no (un anual al día no debe parecer vencido)."""
    return f"{fecha:%d/%m}" if fecha.year == hoy.year else f"{fecha:%d/%m/%Y}"


def estado_ingreso(insc, hoy=None, cfg=None):
    """¿Puede entrar hoy? Lo que se muestra en la puerta:
    {"puede", "color" (success/warning/danger/secondary), "titulo", "detalle", "hasta", "clases", "quedan", "hoy_entro"}."""
    hoy = hoy or timezone.localdate()
    cfg = cfg or Config.cargar()
    v = vigencia(insc, hoy)
    e = {"puede": False, "color": "danger", "titulo": "", "detalle": "", "hasta": v["hasta"], "clases": insc.plan.clases,
         "quedan": None, "hoy_entro": None, "debe": CERO}
    entradas = [a for a in insc.asistencias.all() if timezone.localtime(a.fecha).date() == hoy]
    e["hoy_entro"] = timezone.localtime(entradas[0].fecha) if entradas else None
    deuda = sum((q.pendiente for q in insc.cuotas.all() if q.vence <= hoy), CERO)
    e["debe"] = deuda
    if insc.estado == Inscripcion.Estado.BAJA:
        e.update(color="secondary", titulo="De baja", detalle=f"Se dio de baja el {insc.fin:%d/%m/%Y}." if insc.fin else "")
        return e
    if insc.inicio > hoy:
        e.update(color="secondary", titulo=f"Empieza el {insc.inicio:%d/%m}")
        return e
    cong = congelado_hoy(insc, hoy)
    if cong:
        e.update(color="info", titulo=f"Congelado hasta el {dia_mes(cong.hasta, hoy)}", detalle=cong.motivo)
        return e
    hasta = v["hasta"]
    if hasta is not None and hasta < hoy:
        vencio = hasta + timedelta(days=1)
        if hasta >= insc.inicio or v["debe_desde"] is None:
            texto = f"Pagado hasta el {dia_mes(hasta, hoy)}"  # no «Venció el 23/12»: chocaba con «vence 24/12» de la cuota nueva
        else:
            texto = "Aún no paga"
        recurrente = insc.plan.frecuencia != Plan.Frecuencia.UNICO  # un pase o paquete vencido no tiene tolerancia
        if recurrente and (hoy - vencio).days < cfg.dias_tolerancia and hasta >= insc.inicio:
            e.update(puede=True, color="warning", titulo=texto,
                     detalle=f"Puede entrar hasta el {vencio + timedelta(days=cfg.dias_tolerancia - 1):%d/%m} (tolerancia). Recuérdale pagar.")
        else:
            e.update(titulo=texto, detalle=f"Debe S/ {deuda:.2f}" if deuda else "")
            return e
    if insc.plan.clases:
        usadas = sum(1 for a in insc.asistencias.all() if v["desde"] <= timezone.localtime(a.fecha).date() <= (v["fin_periodo"] or hoy))
        e["quedan"] = max(0, insc.plan.clases - usadas)
        if e["quedan"] == 0 and not e["hoy_entro"]:
            e.update(puede=False, color="danger", titulo="Ya usó sus clases",
                     detalle=f"Usó las {insc.plan.clases} de este periodo" + (f" (hasta el {v['fin_periodo']:%d/%m})." if v["fin_periodo"] else "."))
            return e
    if e["color"] != "warning":
        e["puede"] = True
    if e["color"] == "warning":
        pass  # en tolerancia: ya tiene su título
    elif hasta is None:
        e.update(color="success", titulo="Al día")
    elif (hasta - hoy).days < 3:
        e.update(color="warning", titulo=f"Al día hasta el {dia_mes(hasta, hoy)}", detalle="Vence pronto: recuérdale renovar.")
    else:
        e.update(color="success", titulo=f"Al día hasta el {dia_mes(hasta, hoy)}")
    if e["quedan"] is not None:
        e["detalle"] = (e["detalle"] + " " if e["detalle"] else "") + (f"Le queda 1 clase." if e["quedan"] == 1 else f"Le quedan {e['quedan']} clases.")
    return e


def para_ingreso(inscripciones):
    """Las inscripciones con lo que hace falta para mostrarlas en la puerta (pocas consultas)."""
    return (inscripciones.select_related("cliente", "plan")
            .prefetch_related("cuotas", "congelamientos", "asistencias"))


def ingresos_de_pases(venta, usuario, nombre=""):
    """Pase diario vendido (en Vender o desde Ingreso): cada pase es alguien que entra hoy como visitante."""
    from core.models import Ajustes

    if not Ajustes.cargar().usa_ingreso:
        return 0
    n = int(sum((i.cantidad for i in venta.items.all() if i.variante.producto.da_ingreso), 0))
    nombre = " ".join(str(nombre or (venta.cliente.nombre if venta.cliente_id else "") or venta.cliente_nombre or "").split())[:50]
    for k in range(n):
        Asistencia.objects.create(venta=venta, usuario=usuario, fecha=venta.fecha, nombre=(nombre or "Visitante") + (f" (+{k})" if k else ""),
                                  nota="Pase diario")
    return n


def registrar_ingreso(insc, usuario, permitir=False, nota="", hoy=None):
    """Anota que el socio entró. Si no está al día, solo entra con `permitir` y un motivo (queda en la bitácora).
    Una vez por día: si ya entró hoy, no se cuenta de nuevo (no gasta otra clase)."""
    from core.bitacora import anotar

    e = estado_ingreso(insc, hoy)
    if e["hoy_entro"]:
        raise CobranzaError(f"{insc.quien} ya entró hoy a las {e['hoy_entro']:%H:%M}.")
    nota = " ".join(str(nota or "").split())[:200]
    if not e["puede"]:
        if insc.estado == Inscripcion.Estado.BAJA:
            raise CobranzaError(f"{insc.quien} está de baja.")
        if not permitir:
            raise CobranzaError(f"{insc.quien}: {e['titulo'].lower()}. Para dejarlo pasar igual, indica el motivo.")
        if not nota:
            raise CobranzaError("Indica el motivo para dejarlo pasar (por ejemplo: «paga a la salida»).")
    a = Asistencia.objects.create(inscripcion=insc, usuario=usuario, con_permiso=not e["puede"], nota=nota)
    if not e["puede"]:
        anotar("socio.ingreso_sin_pago", f"{insc.quien} ({insc.plan.nombre}) entró sin estar al día: {e['titulo']}. Motivo: {nota}",
               objeto=insc, usuario=usuario)
    return a


def codigo_carne(insc):
    """Lo que lleva el QR del carné: SOCIO-<id>-<firma>. La firma evita que alguien invente el código de otro."""
    from django.core.signing import Signer

    return f"SOCIO-{insc.pk}-{Signer(salt='carne').signature(str(insc.pk))[:8]}"


def lineas_recibo(pago, nombre_negocio, url=""):
    """El recibo una sola vez: qué cuotas pagó, cuánto, cómo y el enlace de su boleta o factura si hay. De aquí salen el
    mensaje de WhatsApp y la imagen para compartir (core.recibo)."""
    lineas = [("titulo", nombre_negocio), ("sub", f"Recibo {pago.numero} · {timezone.localtime(pago.fecha):%d/%m/%Y %H:%M}")]
    if pago.anulado:
        lineas.append(("aviso", "ANULADO"))
    lineas.append(("",))
    for d in pago.detalles.all():
        i = d.cuota.inscripcion
        lineas.append(("item", f"{d.cuota.concepto} · {i.plan.nombre}" + (f" ({i.alumno})" if i.alumno else ""), f"S/ {d.monto:.2f}"))
    lineas.append(("total", f"Pagó ({pago.get_metodo_display()})", f"S/ {pago.monto:.2f}"))
    if url:  # el enlace público al recibo va primero: WhatsApp hace la vista previa del primer enlace
        lineas += [("",), ("enlace", "Ver tu recibo", url)]
    cp = next((c for c in pago.comprobantes.all() if not c.es_nota and c.enlace_pdf), None)
    if cp:
        lineas += [("",), ("enlace", f"Tu {cp.get_tipo_display().lower()} {cp.numero_str}", cp.enlace_pdf)]
    lineas += [("",), ("nota", "¡Gracias!")]
    return lineas


def texto_recibo(pago, nombre_negocio, url=""):
    """El recibo como mensaje de WhatsApp (con `url`, el enlace al recibo con su vista previa)."""
    from core.recibo import a_texto

    return a_texto(lineas_recibo(pago, nombre_negocio, url))


def token_mi_carne(insc):
    """Lo que va en el enlace «Mi carné» (público, sin usuario): <id>-<firma>. No se puede adivinar el de otro socio."""
    from django.core.signing import Signer

    return f"{insc.pk}-{Signer(salt='mi-carne').signature(str(insc.pk))[:12]}"


def por_token_mi_carne(token):
    import re

    m = re.fullmatch(r"(\d+)-([\w-]{12})", str(token or ""))
    if not m:
        return None
    insc = Inscripcion.objects.filter(pk=int(m.group(1))).select_related("cliente", "plan").first()
    return insc if insc and token_mi_carne(insc) == token else None


def entra_solo(e, hoy=None):
    """Al escanear el carné en la puerta, ¿se registra el ingreso sin pulsar nada? Solo si está al día (no en tolerancia
    ni vencido) y no entró ya hoy."""
    hoy = hoy or timezone.localdate()
    return e["puede"] and not e["hoy_entro"] and (e["hasta"] is None or e["hasta"] >= hoy)


def por_codigo(texto):
    """La inscripción de un código de carné leído con la cámara o el lector (o None)."""
    import re

    m = re.fullmatch(r"\s*SOCIO-(\d+)-([\w-]{8})\s*", str(texto or ""), re.I)
    if not m:
        return None
    insc = Inscripcion.objects.filter(pk=int(m.group(1))).first()
    return insc if insc and codigo_carne(insc).upper() == str(texto).strip().upper() else None


def dias_congelados(insc, anio):
    return sum(min(c.hasta, date(anio, 12, 31)).toordinal() - max(c.desde, date(anio, 1, 1)).toordinal() + 1
               for c in insc.congelamientos.all() if c.desde.year <= anio <= c.hasta.year)


def _correr(insc, despues_de, dias):
    """Corre `dias` las cuotas que vencen después de `despues_de` (y el día de pago de los planes por meses)."""
    cuotas = list(insc.cuotas.filter(numero__gt=0, vence__gt=despues_de))
    for q in cuotas:
        q.vence += timedelta(days=dias)
    if cuotas:
        Cuota.objects.bulk_update(cuotas, ["vence"])
        if insc.plan.frecuencia in MESES_POR:
            insc.dia_pago = min(cuotas, key=lambda q: q.vence).vence.day
            insc.save(update_fields=["dia_pago"])


def congelar(insc, desde, dias, motivo, usuario, hoy=None):
    """Pausa la membresía `dias` días desde `desde`: esos días no entra y todo lo que vence después se corre."""
    from core.bitacora import anotar

    hoy = hoy or timezone.localdate()
    cfg = Config.cargar()
    if not cfg.congelar_dias:
        raise CobranzaError("Congelar no está permitido (Cobranzas → Configuración).")
    if insc.estado == Inscripcion.Estado.BAJA:
        raise CobranzaError("La inscripción está de baja.")
    if insc.plan.frecuencia == Plan.Frecuencia.UNICO and not insc.plan.duracion_dias:
        raise CobranzaError("Este plan no vence: no hace falta congelarlo.")
    motivo = " ".join(str(motivo or "").split())[:200]
    if not motivo:
        raise CobranzaError("Indica el motivo (viaje, lesión…).")
    try:
        dias = int(dias)
    except (TypeError, ValueError):
        raise CobranzaError("Indica cuántos días.")
    if desde is None or desde < hoy:
        raise CobranzaError("El congelamiento empieza hoy o después.")
    usados = dias_congelados(insc, desde.year)
    libres = cfg.congelar_dias - usados
    if dias < 1 or dias > libres:
        raise CobranzaError(f"Puede congelar hasta {libres} día{'s' if libres != 1 else ''} más este año (usó {usados} de {cfg.congelar_dias})."
                            if libres > 0 else f"Ya usó sus {cfg.congelar_dias} días de congelamiento de este año.")
    hasta = desde + timedelta(days=dias - 1)
    if any(c.desde <= hasta and desde <= c.hasta for c in insc.congelamientos.all()):
        raise CobranzaError("Ya tiene un congelamiento en esas fechas.")
    with transaction.atomic():
        if insc.plan.es_indefinido:  # que exista la cuota que vence después del congelamiento, para correrla
            for _ in range(24):
                ultima = insc.cuotas.filter(numero__gt=0).order_by("-numero").first()
                if ultima and ultima.vence > desde:
                    break
                generar(insc, hoy, extra=1)
        c = Congelamiento.objects.create(inscripcion=insc, desde=desde, hasta=hasta, motivo=motivo, usuario=usuario)
        if insc.plan.frecuencia != Plan.Frecuencia.UNICO:
            _correr(insc, desde, dias)
        anotar("socio.congelado", f"{insc.quien} ({insc.plan.nombre}): congelado del {desde:%d/%m/%Y} al {hasta:%d/%m/%Y}. {motivo}",
               objeto=insc, usuario=usuario)
    return c


def descongelar(cong, usuario, hoy=None):
    """Vuelve antes: el congelamiento termina ayer (o se quita si aún no empezaba) y lo que se corrió de más regresa."""
    from core.bitacora import anotar

    hoy = hoy or timezone.localdate()
    if cong.hasta < hoy:
        raise CobranzaError("Ese congelamiento ya terminó.")
    insc = cong.inscripcion
    nuevo_hasta = hoy - timedelta(days=1)
    sobran = (cong.hasta - max(nuevo_hasta, cong.desde - timedelta(days=1))).days
    with transaction.atomic():
        if insc.plan.frecuencia != Plan.Frecuencia.UNICO:
            _correr(insc, cong.hasta, -sobran)
        if nuevo_hasta < cong.desde:
            cong.delete()
        else:
            cong.hasta = nuevo_hasta
            cong.save(update_fields=["hasta"])
        anotar("socio.congelado", f"{insc.quien} ({insc.plan.nombre}): volvió antes; se devolvieron {sobran} día{'s' if sobran != 1 else ''}.",
               objeto=insc, usuario=usuario)
    return sobran



# --- Paquetes de sesiones (spa, fisioterapia, estética): cada cita del servicio usa una ---------------------------------

def paquete_para(cliente, servicio, hoy=None):
    """La inscripción con un paquete vigente de ese servicio y sesiones por usar (la que vence antes), o None."""
    if cliente is None or servicio is None:
        return None
    hoy = hoy or timezone.localdate()
    for insc in para_ingreso(Inscripcion.objects.filter(cliente=cliente, plan__servicio=servicio, estado=Inscripcion.Estado.ACTIVA)
                             .order_by("inicio", "id")):
        e = estado_ingreso(insc, hoy)
        if e["quedan"] and (e["puede"] or e["hoy_entro"]):
            insc.quedan = e["quedan"]
            return insc
    return None


def usar_sesion(insc, usuario, nota="", hoy=None):
    """Descuenta una sesión del paquete (queda como un ingreso). A diferencia del gimnasio, puede usar dos en el mismo día."""
    e = estado_ingreso(insc, hoy)
    if not e["quedan"]:
        raise CobranzaError(f"{insc.quien} ya usó todas las sesiones de su paquete.")
    if not (e["puede"] or e["hoy_entro"]):
        raise CobranzaError(f"{insc.quien}: {e['titulo'].lower()}.")
    return Asistencia.objects.create(inscripcion=insc, usuario=usuario, nota=" ".join(str(nota or "").split())[:200])


def cobrado(desde, hasta):
    """Lo cobrado en cuotas (pagos no anulados) en el periodo: el ingreso de academias y gimnasios. No es una venta, pero
    los reportes lo suman como ingreso (reportes.servicios.resumen). {"total", "n", "metodos": {método: {"total", "n"}}}."""
    t = {"total": CERO, "n": 0, "metodos": {}}
    for r in (Pago.objects.filter(anulado=False, **dias("fecha", desde, hasta)).values("metodo")
              .annotate(s=Sum("monto"), n=Count("id"))):
        t["metodos"][r["metodo"]] = {"total": r["s"] or CERO, "n": r["n"]}
        t["total"] += r["s"] or CERO
        t["n"] += r["n"]
    return t
