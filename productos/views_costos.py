"""Costo por receta (insumos y recetas) y producción del día."""
from datetime import timedelta

from django.contrib import messages
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone

from core.permisos import permiso_requerido, puede
from core.utils import entero

from . import produccion as prod
from . import recetas as rec
from .models import Categoria, Produccion, Producto, RecetaItem, Variante


def _exigir(funcion):
    from core.models import Ajustes

    if not Ajustes.cargar().usa(funcion):
        raise Http404


@permiso_requerido("productos.costos")
def recetas(request):
    _exigir("recetas")
    insumos = (Producto.objects.filter(es_insumo=True, activo=True).prefetch_related("variantes").order_by("nombre"))
    filas_insumos = []
    for i in insumos:
        v = i.variantes.all()[0] if i.variantes.all() else None
        filas_insumos.append({"p": i, "costo": rec.costo_insumo(i), "stock": v.stock if v and i.maneja_stock else None,
                              "usos": i.usado_en.count()})
    sin_receta = (Producto.objects.filter(activo=True, es_insumo=False, receta__isnull=True).exclude(tipo=Producto.Tipo.SERVICIO)
                  .order_by("nombre").only("pk", "nombre"))
    return render(request, "productos/recetas.html", {"filas": rec.con_receta(), "insumos": filas_insumos, "sin_receta": sin_receta,
                                                      "limite": rec.MARGEN_BAJO})


@permiso_requerido("productos.costos")
def receta(request, pk):
    """La receta de todos los tamaños (sin ?v=) o la receta propia de un tamaño (?v=<variante>)."""
    _exigir("recetas")
    p = get_object_or_404(Producto, pk=pk, es_insumo=False)
    variantes = list(p.variantes.filter(activa=True).order_by("orden", "id"))
    v = None
    if len(variantes) > 1 and entero(request.GET.get("v") or request.POST.get("v")):
        v = get_object_or_404(Variante, pk=entero(request.GET.get("v") or request.POST.get("v")), producto=p)
    volver = reverse("productos:receta", args=[p.pk]) + (f"?v={v.pk}" if v else "")
    if request.method == "POST":
        if not puede(request.user, "productos.editar"):
            messages.error(request, "No tienes permiso para cambiar recetas.")
            return redirect(volver)
        accion = request.POST.get("accion")
        try:
            if accion == "agregar":
                insumo = get_object_or_404(Producto, pk=entero(request.POST.get("insumo")), activo=True)
                rec.agregar(p, insumo, request.POST.get("cantidad"), v)
            elif accion == "quitar":
                rec.quitar(get_object_or_404(RecetaItem, pk=entero(request.POST.get("item")), producto=p, variante=v))
            elif accion == "rinde":
                rec.cambiar_rinde(p, request.POST.get("rinde"), v)
            elif accion == "copiar" and v:
                origen = request.POST.get("origen")
                rec.copiar(p, None if origen == "general" else get_object_or_404(Variante, pk=entero(origen), producto=p), v)
                messages.success(request, "Receta copiada: cambia las cantidades que sean distintas.")
            elif accion == "general" and v:
                rec.volver_a_general(v)
                messages.success(request, f"{v.nombre} vuelve a usar la receta de todos los tamaños.")
        except rec.RecetaInvalida as e:
            messages.error(request, str(e))
        return redirect(volver)
    c = rec.calcular(p, v)
    usados = {i.insumo_id for i in rec.items(p, v)}
    opciones = (Producto.objects.filter(activo=True).exclude(pk=p.pk).exclude(pk__in=usados)
                .filter(es_insumo=True) | Producto.objects.filter(activo=True, receta__isnull=False).exclude(pk=p.pk).exclude(pk__in=usados))
    propias = {x for x in RecetaItem.objects.filter(producto=p, variante__isnull=False).values_list("variante_id", flat=True)}
    origenes = []  # de dónde se puede copiar
    if v:
        if rec.items(p).exists():
            origenes.append(("general", "Todos los tamaños"))
        origenes += [(x.pk, x.nombre) for x in variantes if x.pk in propias and x != v]
    precio = v.precio_venta if v else p.precio
    return render(request, "productos/receta.html", {
        "p": p, "v": v, "c": c, "margen": None if c["faltan"] else rec.margen(precio, c["por_unidad"]), "limite": rec.MARGEN_BAJO,
        "opciones": opciones.distinct().order_by("-es_insumo", "nombre"), "variantes": variantes if len(variantes) > 1 else [],
        "propias": propias, "origenes": origenes, "precio": precio, "rinde": (v.rinde if v else p.rinde) or 1})


@permiso_requerido("productos.stock")
def produccion(request):
    _exigir("produccion")
    from core.models import Ajustes

    con_receta = Ajustes.cargar().usa_recetas
    cat = entero(request.GET.get("cat"))
    variantes = prod.producibles()
    if cat:
        variantes = variantes.filter(producto__categoria_id=cat)
    vista, lineas, valores = None, [], {}
    if request.method == "POST":
        accion = request.POST.get("accion")
        try:
            if accion == "anular":
                p = get_object_or_404(Produccion, pk=entero(request.POST.get("produccion")))
                prod.anular(p, request.user, request.POST.get("motivo"))
                messages.success(request, f"Producción {p.pk} anulada: el stock volvió como estaba.")
                return redirect(request.get_full_path())
            lineas = prod.leer(request.POST)
            valores = {k: v for k, v in request.POST.items() if k[:1] == "c" and k[1:].isdigit()}
            if accion == "registrar":
                p = prod.registrar(lineas, request.user, request.POST.get("nota"))
                messages.success(request, f"Producción {p.pk} registrada" + (f": costó {p.costo}." if p.costo is not None else "."))
                return redirect(request.get_full_path())
            if not lineas:
                raise prod.ProduccionInvalida("Escribe cuánto se va a producir.")
            vista = prod.insumos_para(lineas) if con_receta else ([], None, False)
        except prod.ProduccionInvalida as e:
            messages.error(request, str(e))
    for v in variantes:
        v.valor = valores.get(f"c{v.pk}", "")
    hoy = timezone.localdate()
    from core.utils import dias

    recientes = (Produccion.objects.filter(**dias("fecha", hoy - timedelta(days=6), hoy))
                 .select_related("usuario").prefetch_related("items__variante__producto"))
    return render(request, "productos/produccion.html", {
        "variantes": variantes, "vista": vista, "recientes": recientes, "con_receta": con_receta,
        "categorias": Categoria.objects.filter(activa=True).order_by("orden", "nombre"), "cat": cat,
        "ver_costos": puede(request.user, "productos.costos")})
