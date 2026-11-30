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

CLASES = {"pedidos": Encargo.Tipo.PEDIDO, "ordenes": Encargo.Tipo.SERVICIO}
NOMBRES = {"pedidos": ("Pedidos", "Nuevo pedido", "Pedido"), "ordenes": ("Órdenes de servicio", "Nueva orden", "Orden")}


def _clase(tipo):
    return "ordenes" if tipo == Encargo.Tipo.SERVICIO else "pedidos"


def _exigir(user, clase, accion):
    """pedidos.ver / ordenes.gestionar…: el módulo apagado también deja sin permiso (lo resuelve `puede`)."""
    if not user.is_authenticated:
        raise PermissionDenied
    if not puede(user, f"{clase}.{accion}"):
        raise PermissionDenied


def _encargo(request, pk, accion):
    e = get_object_or_404(Encargo.objects.select_related("tecnico", "venta", "creado_por"), pk=pk)
    _exigir(request.user, e.modulo, accion)
    return e


def _metodos():
    from core.models import Ajustes
    from ventas.models import NO_ES_DINERO, MetodoPago

    aceptados = Ajustes.cargar().metodos_aceptados
    return [(k, v) for k, v in MetodoPago.choices if k in aceptados and k not in NO_ES_DINERO]


def _catalogo():
    """Lo que se puede encargar: productos y servicios activos (no combos con opciones), con su precio."""
    from productos.models import Variante

    vs = (Variante.objects.filter(activa=True, producto__activo=True).select_related("producto")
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
        "puede_gestionar": puede(request.user, f"{clase}.gestionar"), "puede_cobrar": puede(request.user, f"{clase}.cobrar"),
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
    cobrar = e is None and puede(request.user, f"{clase}.cobrar")
    metodos = _metodos()
    inicial = {}
    if e:
        inicial = {"telefono": e.telefono, "nombre": e.nombre, "fecha_entrega": e.fecha_entrega, "hora_entrega": e.hora_entrega,
                   "equipo": e.equipo, "detalle": e.detalle, "tecnico": e.tecnico_id, "nota": e.nota}
    f = EncargoForm(request.POST or None, initial=inicial, servicio=servicio, cobrar=cobrar, metodos=metodos)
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
            try:
                with transaction.atomic():  # si el adelanto no se puede cobrar (caja cerrada), no queda el encargo a medias
                    nuevo = s.guardar(d, items, request.user, encargo=e, tipo=tipo)
                    if cobrar and d.get("adelanto"):
                        s.cobrar_adelanto(nuevo, d["adelanto"], d.get("metodo"), request.user, d.get("referencia"))
                messages.success(request, f"{nuevo.get_tipo_display()} {nuevo.numero_str} guardado.")
                return redirect(reverse("encargos:detalle", args=[nuevo.pk]) + ("?nuevo=1" if e is None else ""))
            except s.EncargoError as ex:
                error = str(ex)
    return render(request, "encargos/form.html", {
        "form": f, "e": e, "clase": clase, "titulo": NOMBRES[clase][0], "nuevo": NOMBRES[clase][1], "servicio": servicio,
        "catalogo": _catalogo(), "items_previos": previos, "error": error, "cobrar": cobrar, "hoy": timezone.localdate(),
    })


def detalle(request, pk):
    e = _encargo(request, pk, "ver")
    clase = e.modulo
    adelantos = list(e.adelantos.select_related("usuario", "anulado_por"))
    return render(request, "encargos/detalle.html", {
        "e": e, "clase": clase, "titulo": NOMBRES[clase][0], "items": list(e.items.all()), "adelantos": adelantos,
        "wa": s.enlace_listo(e) if e.estado == Encargo.Estado.LISTO else "", "metodos": _metodos(),
        "puede_gestionar": puede(request.user, f"{clase}.gestionar"), "puede_cobrar": puede(request.user, f"{clase}.cobrar"),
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
        try:
            a = s.cobrar_adelanto(e, f.cleaned_data["monto"], f.cleaned_data["metodo"], request.user, f.cleaned_data["referencia"])
            messages.success(request, f"Adelanto de S/ {a.monto:.2f} registrado.")
        except s.EncargoError as ex:
            messages.error(request, str(ex))
    return redirect("encargos:detalle", pk=e.pk)


@require_POST
def anular_adelanto(request, pk):
    a = get_object_or_404(Adelanto.objects.select_related("encargo"), pk=pk)
    _exigir(request.user, a.encargo.modulo, "cobrar")
    try:
        s.anular_adelanto(a, request.user, request.POST.get("motivo"))
        messages.success(request, f"Adelanto {a.numero} anulado.")
    except s.EncargoError as ex:
        messages.error(request, str(ex))
    return redirect("encargos:detalle", pk=a.encargo_id)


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
    if request.method == "POST":
        metodo = request.POST.get("metodo") or ""
        monto = request.POST.get("monto") or ""
        pagos = []
        if e.saldo > 0:
            pagos = [{"metodo": metodo, "monto": monto or str(e.saldo), "referencia": request.POST.get("referencia", "")}]
        try:
            venta = s.entregar(e, request.user, pagos, token=request.POST.get("token") or None)
            messages.success(request, f"{e.numero_str} entregado. Venta {venta.numero_str}.")
            return redirect("ventas:ticket", pk=venta.pk)
        except s.EncargoError as ex:
            error = str(ex)
    import uuid

    return render(request, "encargos/entregar.html", {"e": e, "clase": e.modulo, "titulo": NOMBRES[e.modulo][0], "items": list(e.items.all()),
                                                      "metodos": metodos, "error": error, "token": uuid.uuid4().hex})


@require_POST
def cancelar(request, pk):
    e = _encargo(request, pk, "gestionar")
    devolver = request.POST.get("adelanto", "devolver") != "retener"
    if e.adelantado and not puede(request.user, f"{e.modulo}.cobrar"):
        messages.error(request, "Tiene adelanto: lo cancela quien puede cobrar (devuelve o retiene el dinero).")
        return redirect("encargos:detalle", pk=e.pk)
    try:
        s.cancelar(e, request.user, request.POST.get("motivo"), devolver=devolver)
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
