import json
from datetime import date, timedelta

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Count, Prefetch, Q
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import content_disposition_header
from django.views.decorators.http import require_POST

from core.permisos import permiso_requerido, puede
from core.utils import dias, enlace_whatsapp, entero, url_segura
from productos.models import Categoria, GrupoOpciones, Opcion, Producto, Variante
from productos.servicios import minimo_disponible, nivel_porciones, ordenar_grupos

from .models import MetodoPago, Venta
from .servicios import VentaInvalida, anular_venta, armar_lineas, registrar_venta, resumen

User = get_user_model()
MAX_CATALOGO = 5000


DIAS_MAS_VENDIDOS = 60


def mas_vendidos(dias=DIAS_MAS_VENDIDOS):
    """{producto_id: en cuántas ventas salió} en los últimos días (sin anuladas). Sirve para mostrar primero lo que más
    se vende: en Vender, en las mesas y en el delivery."""
    from .models import VentaItem

    desde = timezone.now() - timedelta(days=dias)
    filas = (VentaItem.objects.filter(venta__fecha__gte=desde).exclude(venta__estado=Venta.Estado.ANULADA)
             .values("variante__producto").annotate(n=Count("venta", distinct=True)))
    return {f["variante__producto"]: f["n"] for f in filas}


def _catalogo():
    """Productos activos con sus variantes, para buscar y vender sin ir al servidor en cada tecla.
    Van primero los más vendidos de los últimos 60 días; luego el resto por nombre."""
    from core.models import Ajustes

    ajustes = Ajustes.cargar()
    con_ub = ajustes.usa_ubicaciones
    productos = (Producto.objects.filter(activo=True, es_insumo=False).select_related("categoria")
                 .prefetch_related(Prefetch("variantes", queryset=Variante.objects.filter(activa=True), to_attr="vars"), "componentes",
                                   Prefetch("grupos", queryset=GrupoOpciones.objects.filter(activo=True).prefetch_related(
                                       Prefetch("opciones", queryset=Opcion.objects.filter(activa=True))), to_attr="grs"),
                                   *(["ubicaciones__almacen"] if con_ub else []))
                 .order_by("nombre")[:MAX_CATALOGO])
    veces = mas_vendidos()
    datos = []
    for p in sorted(productos, key=lambda p: (-veces.get(p.pk, 0), p.nombre.lower())):
        if not p.vars:
            continue
        datos.append({
            "id": p.pk, "n": p.nombre, "c": p.categoria_id, "s": p.es_servicio, "f": p.fraccionable,
            "u": "" if p.es_servicio else p.get_unidad_display().lower(), "img": p.imagen.url if p.imagen else "",
            "v": [{"id": v.pk, "n": v.nombre, "cod": v.codigo, "p": str(v.precio_venta),
                   "st": f"{v.stock.normalize():f}" if p.maneja_stock else None} for v in p.vars],
            "ag": p.agotado,
            "q": p.porciones_hoy,  # porciones que quedan hoy (None = sin límite)
            "ub": ", ".join(str(s) for s in p.ubicaciones.all()) if con_ub else "",  # dónde está (almacén · sección)
            "qn": nivel_porciones(p.porciones_hoy),  # "pocas" (amarillo) / "muy_pocas" (rojo)
            "k": [{"id": c.pk, "n": c.nombre, "q": c.quitable, "g": c.cambiar_con_id} for c in p.componentes.all()] if ajustes.usa_lleva else [],
            "g": [{"id": g.pk, "n": g.nombre.removeprefix(f"{p.nombre}: "), "min": minimo_disponible(g), "max": g.maximo, "r": g.regla,
                   "o": [{"id": o.pk, "n": o.nombre, "p": str(o.precio), "ag": o.agotada, "d": o.por_defecto} for o in g.opciones.all()]}
                  for g in ordenar_grupos(p.grs)] if ajustes.usa_opciones or p.es_combo else [],
        })
    return datos


@permiso_requerido("ventas.vender")
def pos(request):
    categorias = Categoria.objects.filter(activa=True, productos__activo=True).distinct()
    from caja.servicios import CajaError, sesion_para_vender
    from core.models import Ajustes

    try:
        sesion_para_vender(request.user)
        falta_caja = False
    except CajaError:
        falta_caja = True
    agregar = [int(x) for x in request.GET.get("agregar", "").split(",") if x.strip().isdigit()][:10]
    citas, citas_texto, n_por_cobrar, atendio_inicial = [], "", 0, None
    personas_atienden = []
    ajustes_pos = Ajustes.cargar()
    # «Quién atendió»: con la función, siempre; sin ella, solo si se cobra un servicio (corte, masaje…) sin cita
    atendio_servicio = not ajustes_pos.usa_atendio and ajustes_pos.usa_servicios
    if ajustes_pos.usa_atendio or atendio_servicio:
        from personal.models import Persona

        qs_personas = Persona.objects.filter(activo=True)
        if atendio_servicio:
            qs_personas = qs_personas.filter(atiende_citas=True)
        personas_atienden = list(qs_personas.only("pk", "nombre"))
    from core.permisos import modulo_activo

    if modulo_activo(request.user, "citas"):
        from citas.models import Cita
        from citas.servicios import contar_por_cobrar

        ids = [int(x) for x in request.GET.get("citas", "").split(",") if x.strip().isdigit()][:20]
        if ids:
            lista = list(Cita.objects.filter(pk__in=ids, estado=Cita.Estado.ATENDIDA, cobrada=False, servicio__isnull=False)
                         .select_related("profesional"))
            citas = [c.pk for c in lista]
            agregar = [c.servicio_id for c in lista] + agregar
            if lista:
                nombres = " + ".join(dict.fromkeys(c.nombre for c in lista))  # varias cuentas cobradas juntas: todos los nombres
                citas_texto = f"{nombres}: " + ", ".join(f"{c.servicio_nombre} ({c.profesional.nombre})" for c in lista)
                quienes = {c.profesional_id for c in lista}
                atendio_inicial = quienes.pop() if len(quienes) == 1 else None
        n_por_cobrar = contar_por_cobrar()
    ajustes = Ajustes.cargar()
    pedido, pedido_lineas, n_pedidos = None, [], 0
    if ajustes.usa_pedido_caja:  # «Vendedor envía a caja»: la cajera carga el pedido con su número
        from .models import PedidoCaja
        from .pedidos_caja import para_vender, pendientes

        if entero(request.GET.get("pedido")):
            pedido = PedidoCaja.objects.filter(pk=entero(request.GET.get("pedido"))).select_related("vendedor").first()
            if pedido and (pedido.estado != PedidoCaja.Estado.PENDIENTE or pedido.vencido):
                messages.warning(request, f"El pedido {pedido.codigo} ya no está por cobrar ({pedido.estado_texto.lower()}).")
                pedido = None
            if pedido:
                pedido_lineas = para_vender(pedido)
                persona = getattr(pedido.vendedor, "persona", None)
                if persona and persona.activo:
                    atendio_inicial = persona.pk
        n_pedidos = pendientes().count()
    return render(request, "ventas/pos.html", {
        "pedido_caja": ajustes.usa_pedido_caja, "pedido": pedido, "pedido_lineas": pedido_lineas, "n_pedidos": n_pedidos,
        "falta_caja": falta_caja,
        "catalogo": _catalogo(),
        "cotiza": Ajustes.cargar().usa_precios or Ajustes.cargar().usa_promociones,  # el precio de cada línea lo da el servidor
        "categorias": [{"id": c.pk, "n": c.nombre} for c in categorias],
        "puede_precio": puede(request.user, "ventas.precio"),
        "con_delivery": Ajustes.cargar().delivery_activo and puede(request.user, "delivery.atender"),
        # ?agregar=12,15 → llega con esos productos en la venta (por ejemplo, el servicio de una cita atendida)
        "agregar": agregar, "citas": citas, "citas_texto": citas_texto, "n_por_cobrar": n_por_cobrar,
        # ?pase=1&nombre=… (Ingreso de socios → Pase diario): abre el cobro con el nombre del visitante
        "pase_nombre": json.dumps(" ".join(request.GET.get("nombre", "").split())[:60]) if request.GET.get("pase") else "null",
        "personas_atienden": personas_atienden, "atendio_inicial": atendio_inicial, "atendio_servicio": atendio_servicio,
    })


def lineas_json(lineas):
    """Lo que la pantalla necesita de cada línea cotizada (listas de precios y promociones)."""
    return [{"precio": f"{l['precio']:.2f}", "regla": l["regla"] if l["precio"] == l["lista"] else "",
             "promo": f"{l['promo'].nombre} ({l['promo'].etiqueta})" if l["promo"] else "", "desc": f"{l['promo_desc']:.2f}",
             "importe": f"{l['importe']:.2f}"} for l in lineas]


@permiso_requerido("ventas.vender")
def balanza(request):
    """La etiqueta de la balanza leída en Vender → {"vid", "cantidad"} (o {"error"}; {} si no es de la balanza)."""
    from productos.balanza import BalanzaError, leer

    try:
        r = leer(request.GET.get("c"))
    except BalanzaError as e:
        return JsonResponse({"error": str(e)})
    if r is None:
        return JsonResponse({})
    v, cantidad = r
    return JsonResponse({"vid": v.pk, "cantidad": f"{cantidad:f}"})


@permiso_requerido("ventas.vender")
@require_POST
def cotizar(request):
    """Precios y promociones de lo que está en Vender, calculados aquí (lo mismo que se cobrará)."""
    try:
        datos = json.loads(request.body or b"{}")
        lineas, subtotal = armar_lineas(datos.get("items") or [], cliente_id=entero(datos.get("cliente_id")),
                                        puede_cambiar_precio=puede(request.user, "ventas.precio"))
    except (ValueError, AttributeError, VentaInvalida) as e:
        return JsonResponse({"error": str(e) if isinstance(e, VentaInvalida) else "Datos no válidos."}, status=400)
    return JsonResponse({"lineas": lineas_json(lineas), "subtotal": f"{subtotal:.2f}"})


@permiso_requerido("ventas.vender")
@require_POST
def registrar(request):
    try:
        datos = json.loads(request.body or b"{}")
        if not isinstance(datos, dict):
            raise ValueError
    except ValueError:
        return JsonResponse({"error": "Datos no válidos."}, status=400)
    from django.db import transaction

    from facturacion.servicios import ComprobanteError, crear, enviar_seguro, preparar

    try:
        sol = preparar(datos)
        with transaction.atomic():  # si el comprobante no se puede armar, la venta tampoco se guarda
            _citas_sin_cobrar(datos)
            venta = registrar_venta(
                request.user, datos.get("items") or [], datos.get("pagos") or [], datos.get("descuento") or 0,
                datos.get("cliente_nombre", ""), datos.get("cliente_documento", ""), datos.get("nota", ""),
                token=str(datos.get("token") or "")[:40] or None,
                puede_cambiar_precio=puede(request.user, "ventas.precio"), propina=datos.get("propina") or 0,
                cliente_id=entero(datos.get("cliente_id")), puede_fiar=puede(request.user, "clientes.fiar"),
                puede_exceder_limite=puede(request.user, "clientes.limite"),
            )
            comprobante = crear(venta, sol, request.user)
            if entero(datos.get("atendio")):
                from core.models import Ajustes
                from personal.models import Persona

                a = Ajustes.cargar()
                if a.usa_atendio or a.usa_servicios and venta.items.filter(variante__producto__tipo=Producto.Tipo.SERVICIO).exists():
                    venta.atendio_persona = Persona.objects.filter(pk=entero(datos.get("atendio")), activo=True).first()
                    venta.save(update_fields=["atendio_persona"])
            if entero(datos.get("pedido")):  # nota de pedido de una vendedora: queda cobrada y ella como quien atendió
                from .pedidos_caja import cobrado

                cobrado(entero(datos.get("pedido")), venta, request.user)
            ids_citas = [entero(x) for x in (datos.get("citas") or []) if entero(x)][:20]
            if ids_citas:  # servicios de peluquería / spa que se cobraron en esta venta
                from citas.servicios import marcar_cobradas

                marcar_cobradas(ids_citas, venta)
    except (VentaInvalida, ComprobanteError) as e:
        return JsonResponse({"error": str(e)}, status=400)
    enviar_seguro(comprobante)
    return JsonResponse({"ok": True, "numero": venta.numero_str, "url": reverse("ventas:ticket", args=[venta.pk]) + "?nueva=1",
                         "vuelto": str(venta.vuelto)})


def _puede_ver(user, venta):
    return puede(user, "ventas.ver") or venta.usuario_id == user.pk


def _citas_sin_cobrar(datos):
    """Dos pestañas o dos cajas cobrando los mismos servicios: el segundo cobro se detiene (el mismo token sí pasa: es un reintento)."""
    ids = [entero(x) for x in (datos.get("citas") or []) if entero(x)][:20]
    if not ids:
        return
    from citas.models import Cita

    token = str(datos.get("token") or "")[:40]
    # se bloquean solo las citas (PostgreSQL no bloquea a través de la venta, que puede estar vacía)
    cobradas = [c for c in Cita.objects.select_for_update().filter(pk__in=ids) if c.cobrada]
    tokens = dict(Venta.objects.filter(pk__in=[c.venta_id for c in cobradas if c.venta_id]).values_list("pk", "token"))
    ya = [c for c in cobradas if not token or tokens.get(c.venta_id) != token]
    if ya:
        donde = f" en la venta {ya[0].venta.numero_str}" if ya[0].venta_id else ""
        raise VentaInvalida(f"{ya[0].servicio_nombre or 'Ese servicio'} de {ya[0].nombre} ya se cobró{donde}. Revisa «Por cobrar».")


def _trabajo(user):
    """Tras cobrar: volver a su pantalla de trabajo (Ahora, Ingreso…) en vez de «Nueva venta», salvo que sea Vender."""
    from core.pantalla import pantalla_trabajo

    t = pantalla_trabajo(user)
    return t if t and t[0] != reverse("ventas:pos") else None


@permiso_requerido("ventas.vender", "ventas.ver")
def ticket(request, pk):
    venta = get_object_or_404(Venta.objects.select_related("usuario", "anulada_por", "atendio", "cliente").prefetch_related("items", "pagos"), pk=pk)
    if not _puede_ver(request.user, venta):
        raise PermissionDenied
    from core.models import Ajustes

    from core.recibo import a_texto, enlace

    texto = a_texto(lineas_ticket(venta, Ajustes.cargar(), enlace(request, "v", venta.pk)))
    volver = request.GET.get("volver", "")
    from .devoluciones import por_que_no

    devoluciones = list(venta.devoluciones.select_related("usuario", "autorizo", "nota_credito").prefetch_related("items__item"))
    return render(request, "ventas/ticket.html", {
        "v": venta, "nueva": request.GET.get("nueva") == "1", "devoluciones": devoluciones,
        "se_puede_devolver": not venta.anulada and not por_que_no(venta),
        "volver": url_segura(request, volver, ""), "trabajo": _trabajo(request.user),
        # con el celular que dio el cliente al cobrar, directo a su chat; si no, WhatsApp pregunta a quién mandarlo
        "wa_enlace": enlace_whatsapp(venta.cliente_celular, texto) or enlace_whatsapp(None, texto),
        "ver_costos": puede(request.user, "productos.costos"),
        "monedero": _monedero(venta),
    })


def _monedero(venta):
    from clientes.saldo import del_ticket

    return None if venta.anulada else del_ticket(venta)


@permiso_requerido("ventas.vender", "ventas.ver")
def imprimir(request, pk):
    venta = get_object_or_404(Venta.objects.select_related("usuario", "atendio").prefetch_related("items", "pagos"), pk=pk)
    if not _puede_ver(request.user, venta):
        raise PermissionDenied
    return render(request, "impresion/ticket.html", {"v": venta, "deuda": venta.cliente.saldo if venta.cliente_id and venta.fiado else None,
                                                     "monedero": _monedero(venta)})


def _rango(request):
    hoy = timezone.localdate()
    try:
        desde = date.fromisoformat(request.GET.get("desde") or "")
    except ValueError:
        desde = hoy
    try:
        hasta = date.fromisoformat(request.GET.get("hasta") or "")
    except ValueError:
        hasta = desde if request.GET.get("desde") else hoy
    if hasta < desde:
        desde, hasta = hasta, desde
    return desde, hasta


def _filtrar(request):
    desde, hasta = _rango(request)
    ventas = Venta.objects.filter(**dias("fecha", desde, hasta)).select_related("usuario")
    solo_mias = not puede(request.user, "ventas.ver")
    usuario = entero(request.GET.get("usuario"))
    if solo_mias:
        ventas = ventas.filter(usuario=request.user)
    elif usuario:
        ventas = ventas.filter(usuario_id=usuario)
    cliente = entero(request.GET.get("cliente"))
    if cliente:
        ventas = ventas.filter(cliente_id=cliente)
    categoria = entero(request.GET.get("categoria"))  # desde Reportes → Productos (tocar una categoría)
    if categoria:
        ventas = ventas.filter(pk__in=Venta.objects.filter(items__variante__producto__categoria_id=categoria).values("pk"))
    caja = entero(request.GET.get("caja"))
    if caja:
        ventas = ventas.filter(sesion_caja_id=caja)
    metodo = request.GET.get("metodo", "")
    if metodo in MetodoPago.values:
        ventas = ventas.filter(pagos__metodo=metodo).distinct()
    estado = request.GET.get("estado", "")
    if estado in Venta.Estado.values:
        ventas = ventas.filter(estado=estado)
    q = request.GET.get("q", "").strip()
    if q:
        filtro = Q(cliente_nombre__icontains=q) | Q(cliente_documento__icontains=q) | Q(items__descripcion__icontains=q)
        if q.isdigit():
            filtro |= Q(numero=int(q))
        ventas = ventas.filter(filtro).distinct()
    f = {"caja": caja, "desde": desde, "hasta": hasta, "usuario": usuario, "metodo": metodo, "estado": estado, "q": q, "solo_mias": solo_mias,
         "cliente": cliente, "categoria": categoria}
    return ventas, f


@permiso_requerido("ventas.vender", "ventas.ver", "mesas.cobrar")
def lista(request):
    ventas, f = _filtrar(request)
    if request.GET.get("excel") and _ciego_en_ventas(request.user):
        raise PermissionDenied
    if request.GET.get("excel"):
        return _excel(ventas)
    r = resumen(ventas)
    pagina = Paginator(ventas.prefetch_related("pagos").annotate(n_dev=Count("devoluciones")).order_by("-fecha", "-numero"), 40).get_page(request.GET.get("page"))
    query = request.GET.copy()
    query.pop("page", None)
    hoy = timezone.localdate()
    return render(request, "ventas/lista.html", {
        "pagina": pagina, "f": f, "r": r, "query": query, "metodos": MetodoPago.choices, "estados": Venta.Estado.choices,
        "usuarios": User.objects.filter(ventas__isnull=False).distinct().order_by("first_name") if not f["solo_mias"] else [],
        "atajos": [("Hoy", hoy, hoy), ("Ayer", hoy - timedelta(days=1), hoy - timedelta(days=1)),
                   ("7 días", hoy - timedelta(days=6), hoy), ("Este mes", hoy.replace(day=1), hoy)],
        "ver_costos": puede(request.user, "productos.costos") and not f["solo_mias"],
        "ciego": _ciego_en_ventas(request.user),
        "cliente_filtro": Venta.cliente.field.related_model.objects.filter(pk=f["cliente"]).first() if f["cliente"] else None,
        "categoria_filtro": Categoria.objects.filter(pk=f["categoria"]).first() if f["categoria"] else None,
    })


def _ciego_en_ventas(user):
    """Cierre ciego: mientras su caja está abierta, el cajero no ve los totales de lo vendido (con ellos sabría cuánto efectivo
    debería haber antes de contar). Quien supervisa (caja.ver) sí los ve."""
    from caja.models import SesionCaja
    from core.models import Ajustes

    return (Ajustes.cargar().cierre_ciego and not puede(user, "caja.ver")
            and SesionCaja.abierta_de(user) is not None)


def _excel(ventas):
    """Excel de ventas, por partes: las ventas se leen de a 2 000 (con sus pagos) y se escriben sin juntarlas en memoria."""
    from core.excel import descargar

    def filas():
        qs = ventas.select_related("usuario").prefetch_related("pagos").order_by("-fecha", "-numero")
        for k, v in enumerate(qs.iterator(chunk_size=2000)):
            if k >= 50000:
                break
            f = timezone.localtime(v.fecha)
            yield [v.numero_str, f.strftime("%d/%m/%Y"), f.strftime("%H:%M"), v.get_estado_display(), v.cliente_nombre,
                   v.cliente_documento, v.subtotal, v.descuento, v.total,
                   ", ".join(f"{p.get_metodo_display()} {p.monto}" for p in v.pagos.all()),
                   v.usuario.get_full_name() or v.usuario.username, v.motivo_anulacion]

    return descargar("ventas", [("Ventas", ["N°", "Fecha", "Hora", "Estado", "Cliente", "DNI/RUC", "Subtotal", "Descuento", "Total", "Pagos",
                                            "Vendedor", "Motivo anulación"], filas())])


@permiso_requerido("ventas.anular")
@require_POST
def anular(request, pk):
    venta = get_object_or_404(Venta, pk=pk)
    try:
        v = anular_venta(venta, request.user, request.POST.get("motivo"))
        messages.success(request, f"Venta {venta.numero_str} anulada. Lo vendido volvió al stock."
                         + (f" Lo que el cliente ya había pagado (S/ {v.a_saldo:.2f}) quedó como saldo a favor." if getattr(v, "a_saldo", 0) else ""))
        if getattr(v, "cuenta_reabierta", None):
            messages.info(request, f"{v.cuenta_reabierta.titulo} volvió a quedar por cobrar.")
            return redirect("mesas:cuenta", pk=v.cuenta_reabierta.pk)
    except VentaInvalida as e:
        messages.error(request, str(e))
    return redirect("ventas:ticket", pk=pk)


@permiso_requerido("ventas.vender", "ventas.ver")
def devolver(request, pk):
    """Devolver uno o varios productos de una venta. Quien no tiene el permiso, lo hace con la clave de un supervisor."""
    from decimal import Decimal

    from core.autorizacion import AutorizacionError, autorizar

    from . import devoluciones as dv
    from .models import Devolucion

    venta = get_object_or_404(Venta.objects.select_related("cliente", "usuario"), pk=pk)
    if not _puede_ver(request.user, venta):
        raise PermissionDenied
    if error := dv.por_que_no(venta):
        messages.error(request, error)
        return redirect("ventas:ticket", pk=pk)
    lineas = dv.lineas(venta)
    if request.method == "POST":
        pedido = [{"item": l["item"].pk, "cantidad": request.POST.get(f"c_{l['item'].pk}") or "0",
                   "al_stock": request.POST.get(f"merma_{l['item'].pk}") != "1"} for l in lineas]
        try:
            autorizo = autorizar(request, "ventas.devolver", request.POST.get("sup_usuario"), request.POST.get("sup_clave"))
            d = dv.devolver(venta, pedido, request.POST.get("reembolso"), request.user, request.POST.get("motivo"), autorizo)
        except (AutorizacionError, dv.VentaInvalida) as e:
            messages.error(request, str(e))
        else:
            if d.nota_credito_id:
                from facturacion.servicios import enviar_seguro

                enviar_seguro(d.nota_credito)
            a_deuda = getattr(d, "a_deuda", 0)
            como = (f"S/ {a_deuda:.2f} se descontó de lo que debía" + (f" y S/ {d.total - a_deuda:.2f}: {d.get_reembolso_display().lower()}" if d.total > a_deuda else "")
                    if a_deuda else d.get_reembolso_display().lower())
            messages.success(request, f"Devolución registrada: S/ {d.total:.2f} ({como})."
                             + (f" Nota de crédito {d.nota_credito.numero_str}." if d.nota_credito_id else ""))
            return redirect("ventas:ticket", pk=pk)
    opciones = [(k, t) for k, t in Devolucion.Reembolso.choices
                if (k != Devolucion.Reembolso.DEUDA or (venta.cliente_id and venta.cliente.saldo > 0))
                and (k != Devolucion.Reembolso.SALDO or venta.cliente_id)]
    from caja.models import SesionCaja

    return render(request, "ventas/devolver.html", {
        "v": venta, "lineas": lineas, "opciones": opciones, "puede": puede(request.user, "ventas.devolver"),
        "caja_abierta": SesionCaja.abierta_de(request.user) is not None, "ya": dv.devuelto_total(venta),
        "queda": venta.total - dv.devuelto_total(venta),
    })


# --- Boletas y facturas hechas aparte (sin el módulo de facturación) ----------------

def lineas_ticket(venta, negocio, url=""):
    """El ticket una sola vez: de aquí salen el mensaje de WhatsApp y la imagen para compartir (core.recibo).
    `url`: el enlace público al ticket (va primero entre los enlaces: WhatsApp hace la vista previa del primero)."""
    lineas = [("titulo", negocio.nombre_mostrar), ("sub", f"Venta N° {venta.numero_str} · {timezone.localtime(venta.fecha):%d/%m/%Y %H:%M}")]
    if venta.anulada:
        lineas.append(("aviso", "ANULADA"))
    lineas.append(("",))
    for i in venta.items.all():
        lineas.append(("item", f"{i.cantidad.normalize():f} x {i.descripcion}", f"S/ {i.subtotal}"))
    if venta.descuento:
        lineas.append(("item", "Descuento", f"-S/ {venta.descuento}"))
    lineas.append(("total", "Total", f"S/ {venta.total}"))
    if venta.propina:
        lineas.append(("item", "Propina", f"S/ {venta.propina}"))
    if url:
        lineas += [("",), ("enlace", "Ver tu ticket", url)]
    if negocio.nota_ticket:
        lineas += [("",), ("nota", negocio.nota_ticket)]
    comp = next((c for c in venta.comprobantes.all() if c.enlace_pdf and c.tipo != "07"), None)  # boleta/factura electrónica
    if comp:
        lineas += [("",), ("enlace", "Tu comprobante", comp.enlace_pdf)]
    return lineas


@permiso_requerido("ventas.vender", "ventas.ver")
def ticket_imagen(request, pk):
    """El ticket como imagen, para mandarlo como archivo por WhatsApp desde el menú Compartir del celular."""
    from core.models import Ajustes
    from core.recibo import respuesta_png

    venta = get_object_or_404(Venta.objects.prefetch_related("items", "comprobantes"), pk=pk)
    if not _puede_ver(request.user, venta):
        raise PermissionDenied
    negocio = Ajustes.cargar()
    return respuesta_png(lineas_ticket(venta, negocio), f"ticket-{venta.numero_str}.png", "Sistema PyrSoft" if negocio.ticket_pyrsoft else "")


def texto_comprobante(venta, numero=""):
    """Mensaje de WhatsApp para mandarle al cliente su boleta o factura (el archivo se adjunta en WhatsApp)."""
    from core.models import Ajustes

    tipo = (venta.get_pide_comprobante_display() or "comprobante").lower()
    nombre = (venta.cliente_nombre or "").split(" ")[0]
    return (f"Hola{' ' + nombre if nombre else ''}, te enviamos tu {tipo}{' ' + numero if numero else ''} "
            f"por S/ {venta.total} de *{Ajustes.cargar().nombre_mostrar}*. ¡Gracias por tu compra!")


@permiso_requerido("ventas.ver")
def por_hacer(request):
    """Las ventas cobradas como nota de venta en las que el cliente pidió boleta o factura: se hacen aparte, se anota el
    número y se le mandan por WhatsApp."""
    if request.method == "POST":
        v = get_object_or_404(Venta, pk=entero(request.POST.get("venta")), pide_comprobante__in=("B", "F"))
        numero = " ".join(request.POST.get("numero", "").split()).upper()[:30]
        from core.bitacora import anotar

        if request.POST.get("accion") == "deshacer":
            Venta.objects.filter(pk=v.pk).update(comprobante_aparte="", comprobante_aparte_en=None, comprobante_aparte_por=None)
            anotar("venta.comprobante_aparte", f"Venta {v.numero_str}: se deshizo «{v.comprobante_aparte}» (vuelve a por hacer)", objeto=v)
            messages.info(request, f"La venta {v.numero_str} volvió a «por hacer».")
            return redirect(f"{reverse('ventas:por_hacer')}?ver=hechos")
        if not numero:
            messages.error(request, "Escribe el número de la boleta o factura que hiciste (ej.: B001-123).")
            return redirect("ventas:por_hacer")
        Venta.objects.filter(pk=v.pk).update(comprobante_aparte=numero, comprobante_aparte_en=timezone.now(), comprobante_aparte_por=request.user)
        anotar("venta.comprobante_aparte", f"Venta {v.numero_str}: {v.get_pide_comprobante_display().lower()} {numero} hecha aparte", objeto=v)
        messages.success(request, f"{v.get_pide_comprobante_display()} {numero} anotada.")
        return redirect(f"{reverse('ventas:por_hacer')}?ver=hechos&enviar={v.pk}")
    hechos = request.GET.get("ver") == "hechos"
    qs = Venta.objects.filter(pide_comprobante__in=("B", "F")).exclude(estado=Venta.Estado.ANULADA).select_related("comprobante_aparte_por")
    qs = qs.filter(comprobante_aparte_en__isnull=not hechos).order_by("-comprobante_aparte_en" if hechos else "fecha")
    if request.GET.get("excel"):
        from core.excel import descargar

        filas = [(timezone.localtime(v.fecha).strftime("%d/%m/%Y %H:%M"), v.numero_str, v.get_pide_comprobante_display(), v.cliente_documento,
                  v.cliente_nombre, v.cliente_direccion, v.cliente_celular, v.total, v.comprobante_aparte) for v in qs[:2000]]
        return descargar("comprobantes_por_hacer", [("Por hacer" if not hechos else "Hechos", ["Fecha", "Venta", "Pidió", "DNI / RUC", "Nombre",
                         "Dirección", "Celular", "Total", "N° hecho"], filas)])
    ventas = list(qs[:200])
    for v in ventas:
        v.wa = enlace_whatsapp(v.cliente_celular, texto_comprobante(v, v.comprobante_aparte)) if v.cliente_celular else ""
    return render(request, "ventas/por_hacer.html", {
        "ventas": ventas, "hechos": hechos, "enviar": entero(request.GET.get("enviar")),
        "n_pendientes": Venta.objects.filter(pide_comprobante__in=("B", "F"), comprobante_aparte_en__isnull=True).exclude(estado=Venta.Estado.ANULADA).count(),
    })


# --- Conciliación con el banco ----------------------------------------------------

@permiso_requerido("ventas.conciliar")
def conciliar(request):
    from reportes.servicios import ATAJOS, periodo

    from .conciliacion import pendientes, resumen

    desde, hasta, atajo = periodo(request, defecto="7d")
    filas = resumen(desde, hasta)
    if request.GET.get("excel"):
        from core.excel import descargar
        from core.templatetags.sis import nombre

        estados = {"ok": "Cuadra", "diferencia": "Con diferencia", "pendiente": "Sin conciliar"}
        return descargar("conciliacion", [("Conciliación", ["Día", "Método", "Cobros", "Según el sistema", "Según el banco", "Diferencia",
                                                            "Estado", "Concilió", "Nota"],
                                           [[f["dia"], m["nombre"], m["n"], m["sistema"], m["conc"].banco if m["conc"] else "",
                                             m["conc"].diferencia if m["conc"] else "", estados[m["estado"]],
                                             nombre(m["conc"].usuario, "") if m["conc"] else "", m["conc"].nota if m["conc"] else ""]
                                            for f in filas for m in f["metodos"]])])
    return render(request, "ventas/conciliar.html", {"filas": filas, "desde": desde, "hasta": hasta, "atajo": atajo,
                                                     "atajos": ATAJOS, "pendientes": pendientes()})


@permiso_requerido("ventas.conciliar")
def conciliar_dia(request, fecha, metodo):
    from .conciliacion import ELECTRONICOS, ConciliacionError, conciliar as guardar, marcar_no_llego, operaciones, quitar_no_llego, totales
    from .models import Conciliacion, NoLlego

    try:
        dia = date.fromisoformat(fecha)
    except ValueError:
        dia = None
    if dia is None or metodo not in ELECTRONICOS:
        return redirect("ventas:conciliar")
    c = Conciliacion.objects.filter(fecha=dia, metodo=metodo).select_related("usuario").first()
    if request.method == "POST":
        accion = request.POST.get("accion")
        try:
            if accion == "guardar":
                c = guardar(dia, metodo, request.POST.get("banco", ""), request.user, request.POST.get("nota", ""))
                messages.success(request, "Conciliado: cuadra exacto." if c.diferencia == 0 else
                                 f"Guardado con {'sobrante' if c.diferencia > 0 else 'faltante'} de S/ {abs(c.diferencia):.2f}. "
                                 "Revisa abajo cuál cobro no aparece en el banco.")
            elif accion in ("no_llego", "quitar") and c and request.POST.get("tipo") in NoLlego.Tipo.values:
                tipo, oid = request.POST["tipo"], entero(request.POST.get("id"))
                if accion == "no_llego":
                    marcar_no_llego(c, tipo, oid, request.user)
                else:
                    quitar_no_llego(c, tipo, oid, request.user)
        except ConciliacionError as e:
            messages.error(request, str(e))
        return redirect("ventas:conciliar_dia", fecha=fecha, metodo=metodo)
    ops = operaciones(dia, metodo)
    sistema = totales(dia, dia).get((dia, metodo), {}).get("total", 0)
    no_llego = sum((o["monto"] for o in ops if o["no_llego"]), 0)
    from decimal import Decimal

    from core.models import Ajustes

    pct = Ajustes.cargar().comision(metodo)
    return render(request, "ventas/conciliar_dia.html", {
        "dia": dia, "metodo": metodo, "nombre": MetodoPago(metodo).label, "c": c, "ops": ops, "sistema": sistema,
        "no_llego": no_llego, "sin_explicar": (c.diferencia + no_llego) if c else None,
        "cambio": bool(c and c.sistema != sistema), "pct": pct, "deposita": Decimal(sistema) - (Decimal(sistema) * pct / 100).quantize(Decimal("0.01")),
    })


# --- Nota de pedido para caja (función «Vendedor envía a caja») --------------------------------------------------

def _exigir_pedido_caja():
    from core.models import Ajustes

    if not Ajustes.cargar().usa_pedido_caja:
        raise Http404


@permiso_requerido("ventas.vender")
@require_POST
def enviar_caja(request):
    """La vendedora envía lo que armó en Vender: queda un número del día para cobrarlo en caja."""
    _exigir_pedido_caja()
    from .pedidos_caja import enviar

    try:
        datos = json.loads(request.body or b"{}")
        p = enviar(request.user, datos.get("items") or [], datos.get("nota", ""), puede_cambiar_precio=puede(request.user, "ventas.precio"))
    except (ValueError, AttributeError):
        return JsonResponse({"error": "Datos no válidos."}, status=400)
    except VentaInvalida as e:
        return JsonResponse({"error": str(e)}, status=400)
    return JsonResponse({"ok": True, "codigo": p.codigo, "total": f"{p.total:.2f}", "url": reverse("ventas:pedido_ticket", args=[p.pk])})


@permiso_requerido("ventas.vender")
def pedidos_caja(request):
    """Por cobrar en caja: los pedidos de hoy que enviaron las vendedoras."""
    _exigir_pedido_caja()
    from .models import PedidoCaja
    from .pedidos_caja import buscar, pendientes

    q = request.GET.get("q", "").strip()
    if q:
        p = buscar(q)
        if p:
            return redirect(f"{reverse('ventas:pos')}?pedido={p.pk}")
        messages.error(request, f"No hay un pedido por cobrar hoy con el número «{q}».")
    hoy = timezone.localdate()
    cerrados = (PedidoCaja.objects.filter(fecha=hoy).exclude(estado=PedidoCaja.Estado.PENDIENTE)
                .select_related("vendedor", "venta", "cerrado_por").order_by("-cerrado_en")[:30])
    return render(request, "ventas/pedidos_caja.html", {"pendientes": pendientes(), "cerrados": cerrados, "q": q})


@permiso_requerido("ventas.vender")
@require_POST
def pedido_cancelar(request, pk):
    _exigir_pedido_caja()
    from .models import PedidoCaja
    from .pedidos_caja import cancelar

    p = get_object_or_404(PedidoCaja, pk=pk)
    try:
        cancelar(p, request.user)
        messages.success(request, f"Pedido {p.codigo} cancelado.")
    except VentaInvalida as e:
        messages.error(request, str(e))
    return redirect("ventas:pedidos_caja")


@permiso_requerido("ventas.vender")
def pedido_ticket(request, pk):
    """El papelito para el cliente: número grande, código de barras para el lector de caja y lo que lleva."""
    _exigir_pedido_caja()
    from core.codigos import svg
    from productos.models import Variante

    from .models import PedidoCaja

    p = get_object_or_404(PedidoCaja.objects.select_related("vendedor"), pk=pk)
    nombres = {v.pk: v for v in Variante.objects.filter(pk__in=[it["variante"] for it in p.items]).select_related("producto")}
    lineas = [{"n": nombres[it["variante"]].nombre_completo if it["variante"] in nombres else "?", "cant": it["cantidad"], "txt": it.get("txt", "")}
              for it in p.items]
    return render(request, "ventas/pedido_ticket.html", {"p": p, "lineas": lineas, "barras": svg(p.codigo.replace("-", ""), alto=40)})
