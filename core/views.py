from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import render
from django.templatetags.static import static
from django.urls import reverse
from django.views.decorators.cache import cache_control


@login_required
def inicio(request):
    from .permisos import puede

    # Quien solo trabaja en cocina va directo a su pantalla
    if puede(request.user, "mesas.cocina") and not puede(request.user, "mesas.atender", "mesas.cobrar", "ventas.vender",
                                                         "ventas.ver", "productos.ver", "config.negocio"):
        from django.shortcuts import redirect

        return redirect("mesas:cocina")
    # El repartidor va directo a sus entregas
    if puede(request.user, "delivery.repartir") and not puede(request.user, "delivery.atender", "delivery.cobrar", "mesas.atender",
                                                                  "ventas.vender", "config.negocio"):
        from django.shortcuts import redirect

        return redirect("mesas:mis_entregas")
    # el cajero o la recepción van a su pantalla de trabajo (Vender, Mesas, Ahora, Ingreso…); el dueño ve el Inicio
    from .pantalla import pantalla_trabajo

    trabajo = pantalla_trabajo(request.user)
    if trabajo and not request.GET.get("inicio"):
        from django.shortcuts import redirect

        return redirect(trabajo[0])
    from .tablero import Tablero

    t = Tablero(request.user).construir()
    ctx = {"t": t}
    # barbería, peluquería, spa: arriba, quién está libre, a quién se atiende y quién espera (citas → Ahora)
    if puede(request.user, "citas.gestionar"):
        from personal.models import Persona

        if Persona.objects.filter(activo=True, atiende_citas=True).exists():
            from citas.ahora import limpiar_viejas, tablero
            from citas.views import _puede_cobrar

            limpiar_viejas()
            # quien atiende la caja ve el tablero completo; el dueño (ve reportes), una línea que lleva a Citas → Ahora
            ctx.update({"ahora": "resumen" if puede(request.user, "reportes.ver") else "completo", **tablero(),
                        "cobrar": _puede_cobrar(request.user)})
    return render(request, "core/inicio.html", ctx)


@cache_control(max_age=300)
def manifest(request):
    from .models import Ajustes

    c = Ajustes.cargar()
    if c.icono_es_logo:
        iconos = [
            {"src": c.icono_url(192), "sizes": "192x192", "type": "image/png"},
            {"src": c.icono_url(512), "sizes": "512x512", "type": "image/png"},
            {"src": c.icono_url(512), "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
        ]
    else:  # el símbolo elegido (o el de su tipo de negocio) sobre el color del negocio
        iconos = [
            {"src": c.icono_url(192), "sizes": "192x192", "type": "image/png"},
            {"src": c.icono_url(512), "sizes": "512x512", "type": "image/png"},
            {"src": c.icono_url(512, completo=True), "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
        ]
    data = {
        "name": c.nombre_mostrar,
        "short_name": c.corto_mostrar,
        "description": "PyrSoft Negocios",
        "lang": "es-PE",
        "start_url": reverse("core:inicio"),
        "scope": "/",
        "display": "standalone",
        "orientation": "portrait",
        "background_color": "#ffffff",
        "theme_color": c.color or "#0d6efd",
        "icons": iconos,
    }
    return JsonResponse(data, content_type="application/manifest+json")


@cache_control(max_age=31536000, immutable=True)
def icono(request, clave, tam, completo=False):
    """PNG del ícono del sistema (sin logo). La `clave` = símbolo + color («pesa0d6efd»): la imagen depende solo de la
    URL, así que el navegador la guarda para siempre y, si cambia el símbolo o el color, la URL es otra."""
    import re

    from django.http import Http404, HttpResponse

    from .iconos import CODIGOS, png

    m = re.fullmatch(r"([a-z]+)([0-9a-f]{6})", clave)
    if not m or m.group(1) not in CODIGOS or tam not in (32, 180, 192, 512):
        raise Http404
    return HttpResponse(png(m.group(1), "#" + m.group(2), tam, completo=completo or tam == 180), content_type="image/png")


@cache_control(no_cache=True)
def service_worker(request):
    response = render(
        request,
        "core/sw.js",
        {
            "static_prefix": "/" + settings.STATIC_URL.lstrip("/"),
            "precache": [
                reverse("core:offline"),
                static("vendor/adminlte/adminlte.min.css"),
                static("vendor/adminlte/adminlte.min.js"),
                static("vendor/bootstrap/bootstrap.bundle.min.js"),
                static("vendor/bootstrap-icons/bootstrap-icons.min.css"),
                static("vendor/htmx/htmx.min.js"),
                static("css/app.css"),
                static("js/app.js"),
                static("img/icons/icon-192.png"),
            ],
        },
        content_type="application/javascript",
    )
    response["Service-Worker-Allowed"] = "/"
    return response


def offline(request):
    return render(request, "core/offline.html")


def archivo(request, ruta):
    """Imágenes subidas: solo para usuarios con permiso (no se publican en /media).
    El logo y los íconos del negocio (negocio/) son públicos: se ven en el ingreso y en el celular.
    Cada app que guarde imágenes agrega su carpeta en `reglas`, por ejemplo
    "productos/": ("productos.ver",)."""
    import mimetypes

    from django.core.exceptions import PermissionDenied
    from django.http import FileResponse, Http404

    from .permisos import puede

    reglas = {"productos/": ("productos.ver", "ventas.vender", "mesas.atender", "mesas.cocina")}
    publico = ruta.startswith("negocio/") and ruta.count("/") == 1
    permisos = next((p for prefijo, p in reglas.items() if ruta.startswith(prefijo)), None)
    if not publico:
        if permisos is None:
            raise Http404
        if not request.user.is_authenticated:
            from django.contrib.auth.views import redirect_to_login

            return redirect_to_login(request.get_full_path())
        if not puede(request.user, *permisos):
            raise PermissionDenied
    from django.core.files.storage import default_storage

    partes = ruta.split("/")
    if any(p in ("", ".", "..") for p in partes) or "\\" in ruta:  # nada de salir de la carpeta
        raise Http404
    tipo = mimetypes.guess_type(ruta)[0] or "application/octet-stream"
    if not tipo.startswith("image/"):
        raise Http404
    try:  # en disco o en Spaces (privado): siempre pasa por aquí, con su permiso
        if not default_storage.exists(ruta):
            raise Http404
        archivo = default_storage.open(ruta, "rb")
    except (FileNotFoundError, OSError):
        raise Http404
    resp = FileResponse(archivo, content_type=tipo)
    resp["Cache-Control"] = "public, max-age=86400" if publico else "private, max-age=3600"
    resp["X-Content-Type-Options"] = "nosniff"
    return resp


@login_required
def manual(request):
    """El Manual de usuario dentro del sistema: índice, buscador y PDF. Lo genera `manage.py generar_manual`
    (del mismo .md que el Word); el «?» de cada pantalla enlaza aquí con #s-6-3 para abrir su sección."""
    import json
    import re
    from pathlib import Path

    from django.utils.safestring import mark_safe

    carpeta = Path(settings.BASE_DIR) / "core" / "manual"
    try:
        contenido = (carpeta / "manual.html").read_text(encoding="utf-8")
        datos = json.loads((carpeta / "indice.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        contenido, datos = "", {"fecha": "", "indice": []}
    from .manual_filtro import capturas_del_rubro, filtrar, ocultas
    from .models import Ajustes

    # solo lo que el negocio usa: los capítulos de módulos y funciones apagados no salen
    ajustes = Ajustes.cargar()
    contenido, indice = filtrar(contenido, datos.get("indice", []), ocultas(ajustes, request.user))
    contenido = capturas_del_rubro(contenido, ajustes.rubro, datos.get("por_rubro", {}))  # las capturas de su rubro, si las hay
    return render(request, "core/manual.html", {"contenido": mark_safe(contenido), "indice": indice,  # noqa: S308 (lo genera el sistema)
                                                "fecha": re.sub(r"\s*\(.*\)\s*$", "", datos.get("fecha", ""))})
