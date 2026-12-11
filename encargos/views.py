import json

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from core.permisos import puede

from . import servicios as s
from .forms import AdelantoForm, EncargoForm
from .models import Adelanto, Encargo

CLASES = {"pedidos": Encargo.Tipo.PEDIDO, "ordenes": Encargo.Tipo.SERVICIO, "cotizaciones": Encargo.Tipo.COTIZACION}
NOMBRES = {"pedidos": ("Pedidos", "Nuevo pedido", "Pedido"), "ordenes": ("Órdenes de servicio", "Nueva orden", "Orden"),
           "cotizaciones": ("Cotizaciones", "Nueva cotización", "Cotización")}
DIAS_VALIDEZ = 15  # validez que se propone para una cotización


def _clase(tipo):
    return "ordenes" if tipo == Encargo.Tipo.SERVICIO else "pedidos"


def _exigir(user, clase, accion):
    """pedidos.ver / ordenes.gestionar…: el módulo apagado también deja sin permiso (lo resuelve `puede`)."""
    if not user.is_authenticated:
        raise PermissionDenied
    if clase == "cotizaciones" and accion == "cobrar":  # una cotización no cobra adelantos: se vende
        accion = "vender"
    if not puede(user, f"{clase}.{accion}"):
        raise PermissionDenied


def _encargo(request, pk, accion):
    e = get_object_or_404(Encargo.objects.select_related("tecnico", "venta", "creado_por"), pk=pk)
    _exigir(request.user, e.modulo, accion)
    return e


def _comp_post(request, pagos=None):
    """La solicitud de comprobante desde el formulario (comp_tipo, comp_doc…), con las mismas reglas que al vender."""
    from facturacion.servicios import preparar

    comp = {"tipo": request.POST.get("comp_tipo") or "N", "doc": request.POST.get("comp_doc", ""),
            "nombre": request.POST.get("comp_nombre", ""), "direccion": request.POST.get("comp_direccion", "")}
    return preparar({"comprobante": comp, "pagos": pagos or []})


def _comp_inicial(e=None):
    """Qué comprobante proponer: el de los adelantos si ya tienen; si no, el que el negocio usa por defecto."""
    from facturacion.servicios import activo

    if not activo():
        return "N"
    if e is not None:
        c = next((c for a in e.adelantos.all() if not a.anulado for c in a.comprobantes.all() if not c.es_nota), None)
        if c:
            return "F" if c.tipo == "01" else "B"
    from facturacion.models import Config

    return Config.cargar().por_defecto


def _metodos():
    from core.models import Ajustes
    from ventas.models import NO_ES_DINERO, MetodoPago

    aceptados = Ajustes.cargar().metodos_aceptados
    return [(k, v) for k, v in MetodoPago.choices if k in aceptados and k not in NO_ES_DINERO]


def _catalogo():
    """Lo que se puede encargar: productos y servicios activos (no combos con opciones), con su precio."""
    from productos.models import Variante

    vs = (Variante.objects.filter(activa=True, producto__activo=True, producto__es_insumo=False).select_related("producto")
          .order_by("producto__nombre", "orden"))
    return [{"id": v.pk, "n": v.nombre_completo, "c": v.codigo or "", "p": str(v.precio_venta), "f": v.producto.fraccionable} for v in vs]


def lista(request, clase):
    if clase not in CLASES:
        raise Http404
    _exigir(request.user, clase, "ver")
    tipo = CLASES[clase]
    ver = request.GET.get("ver", "abiertos")
    q = " ".join(request.GET.get("q", "").split())[:60]
    hoy = timezone.localdate()
    encargos = list(s.lista(tipo, ver, q, hoy))
    for e in encargos:
        e.es_atrasado = e.atrasado(hoy)
        e.wa = s.enlace_listo(e) if e.estado == Encargo.Estado.LISTO else ""
    if request.GET.get("excel"):
        from core.excel import descargar

        filas = [[e.numero_str, e.nombre, e.telefono, e.fecha_entrega, e.hora_entrega.strftime("%H:%M") if e.hora_entrega else "",
                  e.equipo, e.get_estado_display(), e.total, e.adelantado, e.saldo] for e in encargos]
        return descargar(clase, [(NOMBRES[clase][0], ["N°", "Cliente", "Celular", "Entrega", "Hora", "Equipo o prenda", "Estado",
                                                      "Total", "Adelantado", "Saldo"], filas)])
    return render(request, "encargos/lista.html", {
        "clase": clase, "tipo": tipo, "titulo": NOMBRES[clase][0], "nuevo": NOMBRES[clase][1], "encargos": encargos, "ver": ver,
        "q": q, "c": s.conteos(tipo, hoy), "hoy": hoy, "servicio": tipo == Encargo.Tipo.SERVICIO,
        "puede_gestionar": puede(request.user, f"{clase}.gestionar"), "puede_cobrar": puede(request.user, f"{clase}.{'vender' if clase == 'cotizaciones' else 'cobrar'}"),
    })


def form(request, clase=None, pk=None):
    e = None
    if pk:
        e = _encargo(request, pk, "gestionar")
        clase = e.modulo
        if not e.abierto:
            messages.error(request, "Este encargo ya se cerró: no se puede cambiar.")
            return redirect("encargos:detalle", pk=e.pk)
    elif clase not in CLASES:
        raise Http404
    _exigir(request.user, clase, "gestionar")
    tipo = CLASES[clase]
    servicio = tipo == Encargo.Tipo.SERVICIO
    cobrar = e is None and clase != "cotizaciones" and puede(request.user, f"{clase}.cobrar")
    metodos = _metodos()
    from facturacion.servicios import anticipos_activos

    anticipos = cobrar and anticipos_activos()
    inicial = {}
    if e is None and tipo == Encargo.Tipo.COTIZACION:
        from datetime import timedelta

        inicial = {"fecha_entrega": timezone.localdate() + timedelta(days=DIAS_VALIDEZ)}
    if e:
        inicial = {"telefono": e.telefono, "nombre": e.nombre, "fecha_entrega": e.fecha_entrega, "hora_entrega": e.hora_entrega,
                   "equipo": e.equipo, "detalle": e.detalle, "tecnico": e.tecnico_id, "nota": e.nota, "garantia_dias": e.garantia_dias or None}
    elif servicio:  # la garantía de la última orden (cada taller suele dar siempre la misma)
        inicial = {"garantia_dias": Encargo.objects.filter(tipo=tipo, garantia_dias__gt=0, garantia_de__isnull=True)
                   .order_by("-pk").values_list("garantia_dias", flat=True).first()}
    f = EncargoForm(request.POST or None, initial=inicial, servicio=servicio, cobrar=cobrar, metodos=metodos)
    if tipo == Encargo.Tipo.COTIZACION:
        f.fields["fecha_entrega"].label = "Válida hasta"
        del f.fields["hora_entrega"]
    error = ""
    previos = request.POST.get("items") or json.dumps(
        [{"variante": i.variante_id, "cantidad": f"{i.cantidad.normalize():f}", "precio": str(i.precio), "detalle": i.detalle}
         for i in e.items.all()] if e else [])
    if request.method == "POST" and f.is_valid():
        d = f.cleaned_data
        try:
            items = json.loads(d["items"] or "[]")
            if not isinstance(items, list):
                raise ValueError
        except ValueError:
            items = None
        if items is None:
            error = "Los productos no llegaron bien. Recarga la página."
        else:
            from facturacion.servicios import ComprobanteError, enviar_seguro

            try:
                sol = _comp_post(request) if (cobrar and d.get("adelanto") and anticipos) else None
                with transaction.atomic():  # si el adelanto no se puede cobrar (caja cerrada), no queda el encargo a medias
                    nuevo = s.guardar(d, items, request.user, encargo=e, tipo=tipo)
                    a = None
                    if cobrar and d.get("adelanto"):
                        a = s.cobrar_adelanto(nuevo, d["adelanto"], d.get("metodo"), request.user, d.get("referencia"), comprobante=sol)
                if a is not None:
                    enviar_seguro(getattr(a, "_comprobante", None))
                messages.success(request, f"{nuevo.get_tipo_display()} {nuevo.numero_str} guardado.")
                return redirect(reverse("encargos:detalle", args=[nuevo.pk]) + ("?nuevo=1" if e is None else ""))
            except (s.EncargoError, ComprobanteError) as ex:
                error = str(ex)
    return render(request, "encargos/form.html", {
        "form": f, "e": e, "clase": clase, "titulo": NOMBRES[clase][0], "nuevo": NOMBRES[clase][1], "servicio": servicio,
        "catalogo": _catalogo(), "items_previos": previos, "error": error, "cobrar": cobrar, "hoy": timezone.localdate(),
        "anticipos": anticipos, "comp_inicial": _comp_inicial(),
    })


def detalle(request, pk):
    e = _encargo(request, pk, "ver")
    clase = e.modulo
    adelantos = list(e.adelantos.select_related("usuario", "anulado_por").prefetch_related("comprobantes"))
    from facturacion.servicios import anticipos_activos
    from clientes.servicios import modulo_activo as con_clientes
    return render(request, "encargos/detalle.html", {
        "e": e, "clase": clase, "titulo": NOMBRES[clase][0], "items": list(e.items.all()), "adelantos": adelantos,
        "wa": s.enlace_cotizacion(e) if e.es_cotizacion and e.abierto else (s.enlace_listo(e) if e.estado == Encargo.Estado.LISTO else ""),
        "metodos": _metodos(), "puede_a_pedido": e.es_cotizacion and puede(request.user, "pedidos.gestionar"),
        "puede_gestionar": puede(request.user, f"{clase}.gestionar"), "puede_cobrar": puede(request.user, f"{clase}.{'vender' if clase == 'cotizaciones' else 'cobrar'}"),
        "anticipos": anticipos_activos(), "comp_inicial": _comp_inicial(e), "puede_saldo": bool(e.cliente_id) and con_clientes(),
        "nuevo": request.GET.get("nuevo") == "1", "estados": [(Encargo.Estado.PENDIENTE, "Recibido"), (Encargo.Estado.PROCESO, "En proceso"),
                                                             (Encargo.Estado.LISTO, "Listo")],
    })


@require_POST
def adelanto(request, pk):
    e = _encargo(request, pk, "cobrar")
    f = AdelantoForm(request.POST, metodos=_metodos())
    if not f.is_valid():
        messages.error(request, "Revisa el monto y cómo paga.")
    else:
        from facturacion.servicios import ComprobanteError, anticipos_activos, enviar_seguro

        try:
            sol = _comp_post(request) if anticipos_activos() else None
            a = s.cobrar_adelanto(e, f.cleaned_data["monto"], f.cleaned_data["metodo"], request.user, f.cleaned_data["referencia"],
                                  comprobante=sol)
            c = enviar_seguro(getattr(a, "_comprobante", None))
            messages.success(request, f"Adelanto de S/ {a.monto:.2f} registrado." + (f" {c.get_tipo_display()} {c.numero_str}." if c else ""))
        except (s.EncargoError, ComprobanteError) as ex:
            messages.error(request, str(ex))
    return redirect("encargos:detalle", pk=e.pk)


@require_POST
def anular_adelanto(request, pk):
    a = get_object_or_404(Adelanto.objects.select_related("encargo"), pk=pk)
    _exigir(request.user, a.encargo.modulo, "cobrar")
    try:
        a = s.anular_adelanto(a, request.user, request.POST.get("motivo"))
        _enviar_notas([a])
        messages.success(request, f"Adelanto {a.numero} anulado.")
    except s.EncargoError as ex:
        messages.error(request, str(ex))
    return redirect("encargos:detalle", pk=a.encargo_id)


def _enviar_notas(adelantos):
    from facturacion.servicios import enviar_seguro

    for a in adelantos:
        for n in getattr(a, "_notas", None) or []:
            enviar_seguro(n)


@require_POST
def estado(request, pk):
    e = _encargo(request, pk, "gestionar")
    try:
        e = s.cambiar_estado(e, request.POST.get("estado"), request.user)
        messages.success(request, f"{e.numero_str}: {e.get_estado_display()}.")
    except s.EncargoError as ex:
        messages.error(request, str(ex))
    destino = request.POST.get("next")
    if destino == "lista":
        return redirect(reverse("encargos:lista", args=[e.modulo]) + "?ver=" + request.POST.get("ver", "abiertos"))
    return redirect("encargos:detalle", pk=e.pk)


def entregar(request, pk):
    e = _encargo(request, pk, "cobrar")
    if not e.abierto:
        messages.error(request, "Este encargo ya se cerró.")
        return redirect("encargos:detalle", pk=e.pk)
    error = ""
    metodos = _metodos()
    fiar = bool(e.cliente_id) and puede(request.user, "clientes.fiar")
    if fiar:
        from clientes.servicios import modulo_activo
        from ventas.models import MetodoPago

        fiar = modulo_activo()
        if fiar:
            metodos.append((MetodoPago.CREDITO, "Fiado"))
    if request.method == "POST":
        from facturacion.servicios import ComprobanteError, enviar_seguro

        metodo = request.POST.get("metodo") or ""
        monto = request.POST.get("monto") or ""
        pagos = []
        if e.saldo > 0:
            pagos = [{"metodo": metodo, "monto": monto or str(e.saldo), "referencia": request.POST.get("referencia", "")}]
        try:
            sol = _comp_post(request, pagos)
            venta = s.entregar(e, request.user, pagos, token=request.POST.get("token") or None, comprobante=sol,
                               puede_fiar=fiar, puede_exceder_limite=puede(request.user, "clientes.limite"))
            if venta is None:  # garantía sin cobro
                messages.success(request, f"{e.numero_str} entregado por garantía, sin cobro.")
                return redirect("encargos:detalle", pk=e.pk)
            enviar_seguro(getattr(venta, "_comprobante", None))
            messages.success(request, f"{e.numero_str} {'vendida' if e.es_cotizacion else 'entregado'}. Venta {venta.numero_str}.")
            return redirect("ventas:ticket", pk=venta.pk)
        except (s.EncargoError, ComprobanteError) as ex:
            error = str(ex)
    import uuid

    return render(request, "encargos/entregar.html", {"e": e, "clase": e.modulo, "titulo": NOMBRES[e.modulo][0], "items": list(e.items.all()),
                                                      "metodos": metodos, "error": error, "token": uuid.uuid4().hex,
                                                      "comp_inicial": _comp_inicial(e)})


@require_POST
def garantia(request, pk):
    from core.models import Ajustes

    if not Ajustes.cargar().usa_garantias:
        raise Http404
    e = _encargo(request, pk, "gestionar")
    try:
        n = s.reclamo_garantia(e, request.user)
    except s.EncargoError as ex:
        messages.error(request, str(ex))
        return redirect("encargos:detalle", pk=e.pk)
    messages.success(request, f"Orden de garantía {n.numero_str} creada: anota cómo se recibe.")
    return redirect("encargos:editar", pk=n.pk)


@require_POST
def a_pedido(request, pk):
    """La cotización aceptada pasa a pedido (con adelanto y fecha de entrega)."""
    e = _encargo(request, pk, "gestionar")
    _exigir(request.user, "pedidos", "gestionar")
    from datetime import date

    try:
        fecha = date.fromisoformat(request.POST.get("fecha_entrega", ""))
    except ValueError:
        messages.error(request, "Indica la fecha de entrega del pedido.")
        return redirect("encargos:detalle", pk=e.pk)
    try:
        p = s.a_pedido(e, request.user, fecha)
        messages.success(request, f"{e.numero_str} pasó al pedido {p.numero_str}. Si deja adelanto, cóbralo aquí.")
        return redirect("encargos:detalle", pk=p.pk)
    except s.EncargoError as ex:
        messages.error(request, str(ex))
        return redirect("encargos:detalle", pk=e.pk)


@require_POST
def cancelar(request, pk):
    e = _encargo(request, pk, "gestionar")
    que = request.POST.get("adelanto", "devolver")
    if e.adelantado and not puede(request.user, f"{e.modulo}.cobrar"):
        messages.error(request, "Tiene adelanto: lo cancela quien puede cobrar (devuelve o retiene el dinero).")
        return redirect("encargos:detalle", pk=e.pk)
    try:
        hecho = s.cancelar(e, request.user, request.POST.get("motivo"), devolver=que == "devolver", a_saldo=que == "saldo")
        _enviar_notas([hecho])
        messages.success(request, f"{e.numero_str} cancelado.")
    except s.EncargoError as ex:
        messages.error(request, str(ex))
    return redirect("encargos:detalle", pk=e.pk)


def recepcion(request, pk):
    """Comprobante de recepción: hoja A4 (PDF si se puede) o ticket para la ticketera."""
    e = _encargo(request, pk, "ver")
    contexto = {"e": e, "items": list(e.items.all()), "adelantos": [a for a in e.adelantos.all() if not a.anulado]}
    if request.GET.get("formato") == "ticket":
        return render(request, "encargos/recepcion_ticket.html", contexto)
    from core.documentos import documento

    return documento(request, "encargos/recepcion_a4.html", contexto, f"{e.numero_str}")
