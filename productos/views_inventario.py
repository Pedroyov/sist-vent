"""Toma de inventario (contar en bloque), productos sin movimiento y kardex de un producto en hoja A4."""
from datetime import timedelta

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db.models import Count, OuterRef, Q, Subquery
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone

from core.permisos import permiso_requerido, puede
from core.utils import entero

from . import inventario as inv
from .models import Almacen, Categoria, ConteoInventario, MovimientoStock, Seccion, TomaInventario


def _ajusta(user):
    return puede(user, "productos.stock")


@permiso_requerido("productos.contar", "productos.stock")
def tomas(request):
    ajusta = _ajusta(request.user)
    if request.method == "POST":
        if not ajusta:
            raise PermissionDenied
        from core.models import Ajustes

        cat = Categoria.objects.filter(pk=entero(request.POST.get("categoria"))).first()
        lugar = request.POST.get("lugar", "") if Ajustes.cargar().usa_ubicaciones else ""
        almacen = Almacen.objects.filter(pk=entero(lugar[1:])).first() if lugar.startswith("a") else None
        seccion = Seccion.objects.filter(pk=entero(lugar)).select_related("almacen").first() if lugar and not almacen else None
        try:
            t = inv.crear(request.POST.get("nombre"), request.user, categoria=cat, almacen=almacen, seccion=seccion)
        except inv.TomaInvalida as e:
            messages.error(request, str(e))
            return redirect("productos:tomas")
        messages.success(request, f"Toma {t.pk} abierta. Ya pueden contar desde sus celulares.")
        return redirect("productos:toma", pk=t.pk)
    abiertas = list(TomaInventario.objects.filter(estado=TomaInventario.Estado.CONTANDO)
                    .select_related("categoria", "almacen", "seccion__almacen", "creada_por")
                    .annotate(n_conteos=Count("conteos"), n_productos=Count("conteos__variante", distinct=True)))
    cerradas = (TomaInventario.objects.exclude(estado=TomaInventario.Estado.CONTANDO)
                .select_related("categoria", "almacen", "seccion__almacen", "cerrada_por")[:30] if ajusta else [])
    almacenes = []
    from core.models import Ajustes

    if ajusta and Ajustes.cargar().usa_ubicaciones:
        for a in Almacen.objects.filter(activo=True).prefetch_related("secciones"):
            a.clave = f"a{a.pk}"
            almacenes.append(a)
    return render(request, "productos/tomas.html", {
        "abiertas": abiertas, "cerradas": cerradas, "ajusta": ajusta, "almacenes": almacenes,
        "categorias": Categoria.objects.order_by("orden", "nombre") if ajusta else [],
        "sugerido": f"Inventario {timezone.localdate():%d/%m/%Y}"})


@permiso_requerido("productos.contar", "productos.stock")
def toma(request, pk):
    t = get_object_or_404(TomaInventario.objects.select_related("categoria", "almacen", "seccion__almacen"), pk=pk)
    ajusta = _ajusta(request.user)
    if request.method == "POST":
        accion = request.POST.get("accion")
        try:
            if accion == "contar":
                v = get_object_or_404(inv.contables().select_related("producto"), pk=entero(request.POST.get("variante")))
                c = inv.contar(t, v, request.POST.get("cantidad"), request.user, request.POST.get("lugar", ""))
                messages.success(request, f"{v.nombre_completo}: {c.cantidad.normalize():f} anotado.")
            elif accion in ("corregir", "quitar"):
                c = get_object_or_404(ConteoInventario.objects.select_related("toma"), pk=entero(request.POST.get("conteo")), toma=t)
                if accion == "corregir":
                    inv.corregir(c, request.POST.get("cantidad"), request.user, ajusta)
                    messages.success(request, f"Conteo corregido: {c.variante.nombre_completo} = {c.cantidad.normalize():f}.")
                else:
                    inv.quitar(c, request.user, ajusta)
                    messages.success(request, "Conteo quitado.")
        except inv.TomaInvalida as e:
            messages.error(request, str(e))
            if accion == "contar" and t.abierta:
                return redirect(reverse("productos:toma", args=[t.pk]) + f"?v={entero(request.POST.get('variante')) or ''}")
        return redirect("productos:toma", pk=t.pk)
    q = request.GET.get("q", "").strip()
    elegida, resultados = None, []
    if entero(request.GET.get("v")):
        elegida = inv.contables().select_related("producto").filter(pk=entero(request.GET.get("v"))).first()
    elif q:
        resultados, por_codigo = inv.buscar(q)
        if len(resultados) == 1:
            elegida, resultados = resultados[0], []
    ya = []
    if elegida:
        ya = list(t.conteos.filter(variante=elegida).select_related("usuario").order_by("fecha"))
        elegida.en_toma = not (t.categoria_id or t.almacen_id) or inv.del_alcance(t).filter(pk=elegida.pk).exists()
    mios = t.conteos.select_related("variante__producto", "usuario")
    if not ajusta:
        mios = mios.filter(usuario=request.user)
    total_alcance = inv.del_alcance(t).count()
    contados = t.conteos.values("variante").distinct().count()
    return render(request, "productos/toma.html", {
        "t": t, "q": q, "elegida": elegida, "resultados": resultados, "ya": ya, "mios": mios[:40], "ajusta": ajusta,
        "total": total_alcance, "contados": contados, "n_conteos": t.conteos.count(),
        "pct": min(100, round(contados * 100 / total_alcance)) if total_alcance else 0})


@permiso_requerido("productos.stock")
def toma_revisar(request, pk):
    t = get_object_or_404(TomaInventario.objects.select_related("categoria", "almacen", "seccion__almacen", "creada_por", "cerrada_por"), pk=pk)
    if request.method == "POST":
        try:
            if request.POST.get("accion") == "aplicar":
                inv.aplicar(t, request.user, bool(request.POST.get("a_cero")))
                messages.success(request, f"Toma {t.pk} aplicada: el stock quedó con lo contado.")
            elif request.POST.get("accion") == "cancelar":
                inv.cancelar(t, request.user, request.POST.get("motivo"))
                messages.success(request, f"Toma {t.pk} cancelada. El stock no cambió.")
        except inv.TomaInvalida as e:
            messages.error(request, str(e))
        return redirect("productos:toma_revisar", pk=t.pk)
    a_cero = t.no_contados_a_cero if not t.abierta else request.GET.get("a_cero") == "1"
    r = inv.resumen(t, a_cero)
    ver = request.GET.get("ver", "dif" if r["con_diferencia"] else "todos")
    filas = r["filas"]
    if ver == "dif":
        filas = [f for f in filas if f["diferencia"]]
    elif ver == "no":
        filas = [f for f in filas if f["contado"] is None]
    costos = puede(request.user, "productos.costos")
    if request.GET.get("excel"):
        from core.excel import descargar

        enc = ["Categoría", "Producto", "Código", "Sistema", "Contado", "Diferencia"] + (["Costo", "Valor"] if costos else [])
        return descargar(f"toma_{t.pk}", [(f"Toma {t.pk}", enc, [
            [f["categoria"], f["nombre"], f["codigo"], f["sistema"], f["contado"], f["diferencia"]]
            + ([f["costo"], f["valor"]] if costos else []) for f in r["filas"]])])
    ctx = {"t": t, "r": r, "filas": filas, "ver": ver, "costos": costos, "a_cero": a_cero, "a4": True}
    if request.GET.get("formato") == "a4":
        from core.documentos import documento

        grupos = {}
        for f in filas:
            grupos.setdefault(f["categoria"], []).append(f)
        return documento(request, "productos/toma_a4.html", {**ctx, "grupos": grupos.items()}, f"Toma de inventario {t.pk}")
    return render(request, "productos/toma_revisar.html", ctx)


# --- Productos sin movimiento ----------------------------------------------------

DIAS_PARADO = [30, 60, 90, 180]


def parados(dias, hoy=None):
    """Lo que tiene stock y no se vende hace `dias`: última venta antes de esa fecha o, si nunca se vendió, que está desde
    antes (su primer movimiento). Lo que llegó hace poco no cuenta como parado."""
    hoy = hoy or timezone.localdate()
    from core.utils import inicio_dia

    limite = inicio_dia(hoy - timedelta(days=dias))
    movs = MovimientoStock.objects.filter(variante=OuterRef("pk"))
    qs = (inv.contables().filter(stock__gt=0)
          .annotate(ultima_venta=Subquery(movs.filter(tipo=MovimientoStock.Tipo.VENTA).order_by("-fecha").values("fecha")[:1]),
                    desde=Subquery(movs.order_by("fecha").values("fecha")[:1]))
          .filter(Q(ultima_venta__lt=limite) | Q(ultima_venta__isnull=True, desde__lt=limite))
          .select_related("producto__categoria").order_by("ultima_venta", "producto__nombre"))
    filas, valor, sin_costo = [], 0, 0
    for v in qs:
        costo = v.costo_efectivo
        v.valor = (v.stock * costo).quantize(inv.DOS) if costo is not None else None
        ref = v.ultima_venta or v.desde
        v.dias = (hoy - timezone.localtime(ref).date()).days if ref else None
        if v.valor is None:
            sin_costo += 1
        else:
            valor += v.valor
        filas.append(v)
    return filas, valor, sin_costo


@permiso_requerido("productos.stock")
def sin_movimiento(request):
    dias = entero(request.GET.get("dias")) or 60
    if dias not in DIAS_PARADO:
        dias = 60
    filas, valor, sin_costo = parados(dias)
    costos = puede(request.user, "productos.costos")
    if request.GET.get("excel"):
        from core.excel import descargar

        enc = ["Producto", "Categoría", "Código", "Stock", "Última venta", "Días"] + (["Costo", "Valor parado"] if costos else [])
        return descargar(f"sin_movimiento_{dias}d", [(f"Sin venta {dias} días", enc, [
            [v.nombre_completo, v.producto.categoria.nombre if v.producto.categoria else "", v.codigo, v.stock,
             timezone.localtime(v.ultima_venta).strftime("%d/%m/%Y") if v.ultima_venta else "Nunca", v.dias]
            + ([v.costo_efectivo, v.valor] if costos else []) for v in filas])])
    return render(request, "productos/sin_movimiento.html", {
        "filas": filas, "valor": valor, "sin_costo": sin_costo, "dias": dias, "opciones_dias": DIAS_PARADO, "costos": costos})


# --- Kardex de un producto en hoja A4 -------------------------------------------

@permiso_requerido("productos.stock")
def kardex_a4(request, pk):
    from datetime import date

    from core.documentos import documento
    from core.utils import dias as rango

    from .models import Producto

    p = get_object_or_404(Producto, pk=pk)
    hoy = timezone.localdate()
    try:
        desde = date.fromisoformat(request.GET.get("desde", ""))
    except ValueError:
        desde = hoy.replace(day=1)
    try:
        hasta = date.fromisoformat(request.GET.get("hasta", ""))
    except ValueError:
        hasta = hoy
    if hasta < desde:
        desde, hasta = hasta, desde
    variantes = []
    for v in p.variantes.order_by("orden", "id"):
        movs = list(v.movimientos.filter(**rango("fecha", desde, hasta)).select_related("usuario").order_by("fecha", "id"))
        previo = v.movimientos.filter(fecha__lt=rango("fecha", desde)["fecha__gte"]).order_by("-fecha", "-id").values_list("saldo", flat=True).first()
        if not movs and not previo and not v.activa:
            continue
        entra = sum((m.cantidad for m in movs if m.cantidad > 0), 0)
        sale = sum((-m.cantidad for m in movs if m.cantidad < 0), 0)
        variantes.append({"v": v, "movs": movs, "inicial": previo or 0, "entra": entra, "sale": sale,
                          "final": movs[-1].saldo if movs else (previo or 0)})
    return documento(request, "productos/kardex_a4.html", {"p": p, "variantes": variantes, "desde": desde, "hasta": hasta},
                     f"Kardex {p.nombre}")
