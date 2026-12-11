"""Costo por receta (insumos y recetas) y producción del día."""
from datetime import timedelta

from django.contrib import messages
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from core.permisos import permiso_requerido, puede
from core.utils import entero

from . import produccion as prod
from . import recetas as rec
from .models import Categoria, Produccion, Producto, RecetaItem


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
    _exigir("recetas")
    p = get_object_or_404(Producto, pk=pk, es_insumo=False)
    if request.method == "POST":
        if not puede(request.user, "productos.editar"):
            messages.error(request, "No tienes permiso para cambiar recetas.")
            return redirect("productos:receta", pk=p.pk)
        accion = request.POST.get("accion")
        try:
            if accion == "agregar":
                insumo = get_object_or_404(Producto, pk=entero(request.POST.get("insumo")), activo=True)
                rec.agregar(p, insumo, request.POST.get("cantidad"))
            elif accion == "quitar":
                rec.quitar(get_object_or_404(RecetaItem, pk=entero(request.POST.get("item")), producto=p))
            elif accion == "rinde":
                rec.cambiar_rinde(p, request.POST.get("rinde"))
        except rec.RecetaInvalida as e:
            messages.error(request, str(e))
        return redirect("productos:receta", pk=p.pk)
    c = rec.calcular(p)
    usados = {i.insumo_id for i in p.receta.all()}
    opciones = (Producto.objects.filter(activo=True).exclude(pk=p.pk).exclude(pk__in=usados)
                .filter(es_insumo=True) | Producto.objects.filter(activo=True, receta__isnull=False).exclude(pk=p.pk).exclude(pk__in=usados))
    return render(request, "productos/receta.html", {
        "p": p, "c": c, "margen": None if c["faltan"] else rec.margen(p.precio, c["por_unidad"]), "limite": rec.MARGEN_BAJO,
        "opciones": opciones.distinct().order_by("-es_insumo", "nombre")})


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
