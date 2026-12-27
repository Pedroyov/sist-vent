from django.conf import settings
from django.contrib import messages
from django.shortcuts import redirect

# En la demo pública cualquiera entra con las claves de prueba: no se permite
# cambiar contraseñas, usuarios, módulos ni entrar al admin de Django.
BLOQUEADAS = ("/cuenta/contrasena/", "/cuenta/seguridad/", "/configuracion/usuarios/", "/configuracion/modulos/", "/admin/")


class ModoDemoMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if settings.DEMO and request.method == "POST" and request.path.startswith(BLOQUEADAS):
            messages.warning(request, "Esto está desactivado en la demostración (para que todos puedan seguir entrando).")
            return redirect(request.META.get("HTTP_REFERER") or "/")
        if settings.DEMO and request.path.startswith("/admin/"):
            messages.warning(request, "El admin de Django está desactivado en la demostración.")
            return redirect("/")
        return self.get_response(request)


class AjustesPorPedido:
    """Los Ajustes se leen una vez por página y no 15 (Ajustes.cargar). Fuera de una página (comandos, pruebas) no se guardan."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        from .models import _AJUSTES

        token = _AJUSTES.set({})
        try:
            return self.get_response(request)
        finally:
            _AJUSTES.reset(token)


class PaginasFrescas:
    """Las pantallas con usuario no se guardan en el navegador: al volver «atrás» (deslizar en el celular) se vuelven a pedir
    y muestran lo actual, no la copia de antes de conciliar o cobrar. Lo que ya fija su caché (íconos, manifest) no se toca."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        from django.utils.cache import add_never_cache_headers

        response = self.get_response(request)
        user = getattr(request, "user", None)
        if (user is not None and user.is_authenticated and "Cache-Control" not in response
                and response.get("Content-Type", "").startswith("text/html")):
            add_never_cache_headers(response)
        return response
