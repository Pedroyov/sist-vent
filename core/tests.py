"""Recorrido de humo: todas las pantallas, con cada rol, sobre la demo de restaurante. Ninguna debe dar error 500."""
import re

from django.contrib.auth.models import User
from django.core.management import call_command
from django.urls import reverse
from django.test import TestCase
from django.urls import URLPattern, URLResolver, get_resolver


def _rutas(resolver=None, prefijo=""):
    resolver = resolver or get_resolver()
    for p in resolver.url_patterns:
        if isinstance(p, URLResolver):
            if str(p.pattern).startswith("admin/"):
                continue
            yield from _rutas(p, prefijo + str(p.pattern))
        elif isinstance(p, URLPattern):
            yield prefijo + str(p.pattern)


class RecorridoTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        from io import StringIO

        call_command("datos_demo", rubro="RES", stdout=StringIO())

    def test_ninguna_pantalla_falla(self):
        rutas = sorted(set(_rutas()))
        fallas = []
        for usuario in ("admin", "gerente", "cajero", "vendedor", "cocina", None):
            self.client.logout()
            if usuario:
                self.client.force_login(User.objects.get(username=usuario))
            for r in rutas:
                if r.startswith(("salir/", "archivos/")):
                    continue
                url = "/" + re.sub(r"<(?:int:)?\w+>", "1", r.replace("^", "").replace("$", ""))
                url = re.sub(r"<str:\w+>", "x", url).replace("<path:ruta>", "x")
                for extra in ("", "?q=a&desde=2026-01-01&hasta=x&estado=todos&page=999&excel=1"):
                    try:
                        resp = self.client.get(url + extra)
                        if resp.status_code >= 500:
                            fallas.append(f"{usuario} {url}{extra} -> {resp.status_code}")
                    except Exception as e:  # noqa: BLE001
                        fallas.append(f"{usuario} {url}{extra} -> {type(e).__name__}: {e}")
        self.assertEqual(fallas, [], "\n".join(fallas))

    def test_anonimo_no_ve_nada(self):
        for url in ("/", "/productos/", "/ventas/", "/ventas/lista/", "/caja/", "/mesas/", "/mesas/cocina/", "/ventas/1/imprimir/",
                    "/configuracion/usuarios/"):
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 302, url)
            self.assertIn("/ingresar/", resp["Location"])


class RespaldoTests(TestCase):
    def test_respaldo(self):
        import tempfile
        import zipfile
        from io import StringIO
        from pathlib import Path

        from django.db import connection

        if "sqlite" not in connection.settings_dict["ENGINE"] or connection.settings_dict["NAME"].startswith(("file:", ":memory:")):
            self.skipTest("la base de pruebas está en memoria")
        with tempfile.TemporaryDirectory() as tmp:
            call_command("respaldo", carpeta=tmp, guardar=2, stdout=StringIO())
            zips = list(Path(tmp).glob("respaldo_*.zip"))
            self.assertEqual(len(zips), 1)
            self.assertIn("db.sqlite3", zipfile.ZipFile(zips[0]).namelist())


class SeguridadTests(TestCase):
    def test_impresion_en_marco_del_mismo_sitio(self):
        """Las impresiones se hacen en un marco oculto: deben poder mostrarse dentro del propio sistema (y no de otros)."""
        from io import StringIO

        call_command("datos_demo", stdout=StringIO())
        self.client.force_login(User.objects.get(username="gerente"))
        r = self.client.get("/ventas/1/imprimir/")
        self.assertEqual(r.headers.get("X-Frame-Options"), "SAMEORIGIN")


class ModulosTests(TestCase):
    """Lo contratado se enciende en Módulos; la cocina necesita Mesas (el delivery no); productos y ventas son la base."""

    def test_dependencias_y_base(self):
        from .models import Ajustes
        from .permisos import modulos_activos

        a = Ajustes.cargar()
        a.modulos_inactivos = ["mesas"]
        a.save()
        activos = modulos_activos()
        self.assertNotIn("cocina", activos)  # sin mesas no hay cocina, aunque esté "encendida"
        self.assertIn("delivery", activos)  # el delivery sirve también a una tienda
        self.assertFalse(a.cocina_pantalla)
        self.assertTrue(a.delivery_activo)
        self.assertTrue({"productos", "ventas", "config"} <= activos)
        a.modulos_inactivos = ["productos", "ventas"]  # no se pueden apagar
        a.save()
        self.assertTrue({"productos", "ventas"} <= modulos_activos())
        a.modulos_inactivos = []
        a.save()
        self.assertTrue(a.cocina_pantalla and a.delivery_activo)

    def test_sin_mostrador_el_cajero_cobra_mesas_y_ve_sus_ventas(self):
        from django.contrib.auth.models import Group, User
        from django.urls import reverse

        from .models import Ajustes

        Ajustes.objects.update_or_create(pk=1, defaults={"modulos_inactivos": ["mostrador"]})
        u = User.objects.create_user("caja", password="x-clave-123")
        u.groups.add(Group.objects.get(name="Cajero"))
        self.client.force_login(u)
        self.assertEqual(self.client.get(reverse("ventas:pos")).status_code, 403)
        r = self.client.get(reverse("ventas:lista"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "GESTIÓN")
        self.assertNotContains(r, reverse("ventas:pos") + '"')


class RubrosTests(TestCase):
    """El tipo de negocio decide cómo empieza el sistema, sin apagar lo que ya se usa."""

    def setUp(self):
        from django.contrib.auth.models import Group, User

        self.jefe = User.objects.create_user("jefe", password="x-clave-123")
        self.jefe.groups.add(Group.objects.get(name="Administración"))
        self.admin = User.objects.create_superuser("root", password="x-clave-123")

    def test_instalacion_nueva_empieza_simple(self):
        from .models import Ajustes

        a = Ajustes.cargar()
        self.assertTrue(a.usa_variantes)
        self.assertFalse(a.usa_combos or a.usa_servicios or a.usa_agotados)
        self.assertEqual(a.nivel_pedido, 1)
        self.client.force_login(self.jefe)
        r = self.client.get(reverse("productos:nuevo"))
        self.assertNotContains(r, 'value="C"')
        self.assertNotContains(r, 'value="S"')
        self.assertNotContains(self.client.get(reverse("core:inicio")), reverse("productos:agotados"))

    def test_cambiar_de_rubro_no_apaga_lo_que_se_usa(self):
        from productos.models import Producto

        from .models import Ajustes, Rubro
        from .rubros import aplicar

        a = Ajustes.cargar()
        aplicar(a, Rubro.RESTAURANTE)
        self.assertTrue(a.usa_combos and a.usa_agotados and a.usa_variantes)
        self.assertEqual(a.nivel_pedido, 2)
        Producto.objects.create(nombre="Menú + bebida", precio=15, tipo=Producto.Tipo.COMBO, maneja_stock=False)
        a.rubro = Rubro.TIENDA
        encendidas, apagadas = aplicar(a)
        self.assertTrue(a.usa_combos)  # hay un combo: no se oculta
        self.assertFalse(a.usa_agotados)
        self.assertIn("Agotados del día", apagadas)
        self.assertEqual(a.nivel_pedido, 1)

    def test_pantallas(self):
        from .models import Ajustes, Rubro

        self.client.force_login(self.jefe)
        a = Ajustes.cargar()
        datos = {"rubro": Rubro.PELUQUERIA, "nombre": "Estilo", "nombre_corto": "Estilo", "color": "#0d6efd", "ticket_ancho": 80,
                 "metodos": ["YAP"], "funciones": ["variantes"], "descuentos_activos": "on", "delivery_costo": "0"}
        r = self.client.post(reverse("core:datos_negocio"), datos)
        self.assertRedirects(r, reverse("core:datos_negocio"))
        a.refresh_from_db()
        self.assertTrue(a.usa_servicios)  # al cambiar a peluquería se activan los servicios
        datos["funciones"] = ["servicios"]
        self.client.post(reverse("core:datos_negocio"), datos)
        a.refresh_from_db()
        self.assertTrue(a.usa_variantes)  # el dueño no cambia las funciones: lo que mande se ignora
        self.client.force_login(self.admin)
        self.client.post(reverse("core:datos_negocio"), datos)
        a.refresh_from_db()
        self.assertFalse(a.usa_variantes)  # el administrador principal sí
        # el administrador principal aplica los módulos recomendados
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(reverse("core:modulos")), "Recomendado para")
        a.rubro = Rubro.ACADEMIA
        a.save()
        self.client.post(reverse("core:modulos"), {"accion": "recomendado"})
        a.refresh_from_db()
        self.assertTrue(a.tiene_modulo("cobranzas"))
        self.assertFalse(a.tiene_modulo("mesas"))

    def test_palabras_segun_el_negocio(self):
        from .models import Ajustes, Rubro

        a = Ajustes.cargar()
        a.modulos_inactivos = []
        a.rubro = Rubro.RESTAURANTE
        a.save()
        self.client.force_login(self.jefe)
        r = self.client.get(reverse("core:inicio"))
        self.assertContains(r, "<p>Carta <i")
        self.assertContains(r, "Venta rápida")
        a.rubro = Rubro.GIMNASIO
        a.save()
        r = self.client.get(reverse("cobranzas:planes"))
        self.assertContains(r, "Mensualidades")
        self.assertContains(r, "Socios")
        a.rubro = Rubro.ACADEMIA  # la academia: alumnos, matricular y la asistencia (el mismo control de ingreso)
        a.funciones_inactivas = []
        a.save()
        r = self.client.get(reverse("cobranzas:planes"))
        self.assertContains(r, "Alumnos")
        self.assertContains(r, "<p>Asistencia</p>")
        self.assertNotContains(r, "Ingreso de socios")

    def test_las_palabras_por_tipo_de_negocio_van_en_el_glosario(self):
        """Nada de {% if NEGOCIO.rubro == … %} en las plantillas: las palabras de cada tipo van en core/glosario.py (T)."""
        from pathlib import Path

        from django.conf import settings

        from core.glosario import GENERAL, POR_RUBRO

        sueltos = [str(f.relative_to(settings.BASE_DIR)) for f in Path(settings.BASE_DIR, "templates").rglob("*.html")
                   if "NEGOCIO.rubro ==" in f.read_text(encoding="utf-8") or "NEGOCIO.rubro !=" in f.read_text(encoding="utf-8")]
        self.assertEqual(sueltos, [])
        for rubro, propias in POR_RUBRO.items():  # cada tipo solo cambia palabras que existen
            self.assertLessEqual(set(propias), set(GENERAL), rubro)


class TurnosTests(TestCase):
    """Base común de reservas y citas (core/turnos.py)."""

    def test_textos_y_cierre_de_pasadas_para_los_dos(self):
        from datetime import date, time, timedelta

        from django.contrib.auth.models import User
        from django.utils import timezone

        from citas.models import Cita
        from personal.models import Persona
        from reservas.models import Reserva

        from . import turnos

        hoy = date(2026, 11, 17)  # martes
        self.assertEqual(turnos.hora_texto(time(20, 30)), "8:30 pm")
        self.assertEqual(turnos.hora_texto(9 * 60), "9:00 am")
        self.assertEqual(turnos.dia_texto(hoy + timedelta(days=1), hoy), "mañana")
        self.assertEqual(turnos.dia_texto(hoy + timedelta(days=2), hoy), "el jueves 19/11")
        self.assertEqual(turnos.dia_corto(hoy + timedelta(days=2), hoy), "Jueves 19/11")
        u = User.objects.create_user("x", password="x-clave-123")
        ayer = timezone.localdate() - timedelta(days=1)
        r = Reserva.objects.create(fecha=ayer, hora=time(20), nombre="A", creada_por=u)
        c = Cita.objects.create(fecha=ayer, inicio=time(10), fin=time(10, 30), profesional=Persona.objects.create(nombre="P"), nombre="B",
                                creada_por=u)
        self.assertEqual((turnos.cerrar_pasadas(Reserva), turnos.cerrar_pasadas(Cita)), (1, 1))
        r.refresh_from_db()
        c.refresh_from_db()
        self.assertEqual((r.estado, c.estado), ("NOV", "NOV"))
        self.assertEqual((r.momento.hour, c.momento.hour), (20, 10))
        with self.assertRaisesMessage(ValueError, "La reserva ya está como «No vino»"):
            turnos.cambiar_estado(r, u, "CON", turnos.TurnoBase.ACTIVAS)


class WhatsappTests(TestCase):
    def test_enlace_unico(self):
        from core.utils import enlace_whatsapp

        self.assertEqual(enlace_whatsapp("986 111 222"), "https://wa.me/51986111222")
        self.assertEqual(enlace_whatsapp("986111222", "Hola ñ"), "https://wa.me/51986111222?text=Hola%20%C3%B1")
        self.assertEqual(enlace_whatsapp("", "Hola"), "")  # sin número no hay botón
        self.assertEqual(enlace_whatsapp(None, "a\nb"), "https://wa.me/?text=a%0Ab")  # compartir


class FechasYAdminTests(TestCase):
    def test_filtro_por_dias_locales(self):
        """`dias()` cuenta por día de Lima aunque la base guarde en UTC (una venta a las 23:30 es de ese día)."""
        from datetime import date, datetime
        from decimal import Decimal

        from django.utils import timezone

        from core.utils import dias
        from ventas.models import Venta

        u = User.objects.create_user("x", password="x-clave-123")
        tarde = timezone.make_aware(datetime(2026, 11, 19, 23, 30))
        temprano = timezone.make_aware(datetime(2026, 11, 20, 0, 10))
        for n, f in ((1, tarde), (2, temprano)):
            Venta.objects.create(numero=n, fecha=f, usuario=u, subtotal=Decimal("1"), total=Decimal("1"))
        self.assertEqual(list(Venta.objects.filter(**dias("fecha", date(2026, 11, 19))).values_list("numero", flat=True)), [1])
        self.assertEqual(Venta.objects.filter(**dias("fecha", date(2026, 11, 19), date(2026, 11, 20))).count(), 2)
        self.assertEqual(Venta.objects.filter(**dias("fecha", date(2026, 11, 19), antes_de=date(2026, 11, 20))).count(), 1)

    def test_admin_solo_si_se_enciende(self):
        """Sin ADMIN_ACTIVO (por defecto en producción) no existe /admin/ ni su enlace en el menú."""
        import importlib

        from django.test import override_settings
        from django.urls import clear_url_caches

        import config.urls

        jefe = User.objects.create_user("jefe", password="x-clave-123")
        jefe.groups.add(__import__("django.contrib.auth.models", fromlist=["Group"]).Group.objects.get(name="Administración"))
        self.client.force_login(jefe)
        try:
            for activo, codigo in ((False, 404), (True, 302)):
                with override_settings(ADMIN_ACTIVO=activo):
                    importlib.reload(config.urls)
                    clear_url_caches()
                    self.assertEqual(self.client.get("/admin/").status_code, codigo)
                    if not activo:
                        self.assertNotContains(self.client.get(reverse("core:inicio")), "Admin de Django")
        finally:
            importlib.reload(config.urls)
            clear_url_caches()


class PlanesTests(TestCase):
    def setUp(self):
        from django.contrib.auth.models import Group, User

        self.su = User.objects.create_user("su", password="x-clave-123", is_superuser=True)
        self.jefe = User.objects.create_user("jefe", password="x-clave-123")
        self.jefe.groups.add(Group.objects.get(name="Administración"))

    def test_cada_plan_suma_al_anterior(self):
        from core.models import Rubro
        from core.planes import ORDEN, incluye

        for rubro in Rubro.values:
            previo = (set(), set())
            for plan in ORDEN:
                m, f = incluye(rubro, plan)
                self.assertTrue(previo[0] <= m and previo[1] <= f, (rubro, plan))
                previo = (m, f)
        # gimnasio: la puerta (control de ingreso) viene desde el Básico, la tienda desde el Medio
        m, f = incluye(Rubro.GIMNASIO, ORDEN[0])
        self.assertIn("ingreso", f)
        self.assertNotIn("mostrador", m)
        # academia: en el Básico solo se cobran matrícula y mensualidades; la asistencia y los horarios, desde el Medio
        self.assertNotIn("ingreso", incluye(Rubro.ACADEMIA, ORDEN[0])[1])
        self.assertTrue({"ingreso", "clases"} <= incluye(Rubro.ACADEMIA, ORDEN[1])[1])

    def test_cambios_a_mano_se_respetan(self):
        """Elegir el plan y luego apagar o encender a mano: guardar el plan (p. ej., otros usuarios) o subir de plan lo respeta."""
        from core.models import Ajustes, Rubro
        from core.planes import aplicar_plan, texto_cambios

        a = Ajustes.cargar()
        a.rubro = Rubro.ACADEMIA
        a.save()
        aplicar_plan(a, "MED")
        a.modulos_inactivos = a.modulos_inactivos + ["facturacion"]  # no quiere boletas: solo recibos
        a.funciones_inactivas = a.funciones_inactivas + ["clases"]
        a.modulos_inactivos.remove("compras")  # y le regalo Compras
        a.save()
        self.assertEqual(texto_cambios(a), "sin Clases con cupo, sin Facturación electrónica, con Compras y proveedores")
        self.client.force_login(self.su)
        self.client.post(reverse("core:modulos"), {"accion": "plan", "plan": "MED", "usuarios_max": "4"})  # solo cambian los usuarios
        a.refresh_from_db()
        self.assertEqual((a.usuarios_max, a.tiene_modulo("facturacion"), a.usa("clases"), a.tiene_modulo("compras")), (4, False, False, True))
        aplicar_plan(a, "TOT")  # sube de plan: lo nuevo se enciende, lo quitado sigue quitado
        a.refresh_from_db()
        self.assertTrue(a.usa("comisiones") and a.tiene_modulo("citas"))
        self.assertFalse(a.tiene_modulo("facturacion") or a.usa("clases"))
        self.assertContains(self.client.get(reverse("core:modulos")), "Cambios a mano: sin Clases con cupo, sin Facturación electrónica.")
        self.client.post(reverse("core:modulos"), {"accion": "plan", "plan": "TOT", "restablecer": "1"})  # Volver a lo del plan
        a.refresh_from_db()
        self.assertTrue(a.tiene_modulo("facturacion") and a.usa("clases"))
        self.assertEqual(texto_cambios(a), "")

    def test_aplicar_plan_apaga_sin_borrar_y_bloquea_funciones(self):
        from core.models import Ajustes, Rubro
        from core.planes import aplicar_plan, bloqueadas

        a = Ajustes.cargar()
        a.rubro = Rubro.RESTAURANTE
        a.save()
        aplicar_plan(a, "BAS")
        a.refresh_from_db()
        self.assertIn("cocina", a.modulos_inactivos)
        self.assertNotIn("mesas", a.modulos_inactivos)
        self.assertFalse(a.usa("combos"))
        self.assertEqual(bloqueadas(a)["combos"], "Medio")
        # Administración del negocio no ve las funciones: las maneja solo el administrador principal
        self.client.force_login(self.jefe)
        r = self.client.get(reverse("core:datos_negocio"))
        self.assertNotContains(r, "Funciones que usa el negocio")
        self.assertNotIn("funciones", r.context["form"].fields)
        aplicar_plan(a, "TOT")
        a.refresh_from_db()
        self.assertTrue(a.usa("combos") and a.tiene_modulo("cocina"))
        self.assertEqual(bloqueadas(a), {})
        aplicar_plan(a, "")
        self.assertEqual(bloqueadas(Ajustes.cargar()), {})

    def test_solo_el_superusuario_elige_el_plan(self):
        from core.models import Ajustes

        self.client.force_login(self.jefe)
        self.assertEqual(self.client.post(reverse("core:modulos"), {"accion": "plan", "plan": "TOT"}).status_code, 403)
        self.client.force_login(self.su)
        self.client.post(reverse("core:modulos"), {"accion": "plan", "plan": "MED", "usuarios_max": "3"})
        a = Ajustes.cargar()
        self.assertEqual((a.plan, a.usuarios_max), ("MED", 3))
        self.assertContains(self.client.get(reverse("core:modulos")), "Plan contratado")

    def test_limite_de_usuarios(self):
        from core.models import Ajustes

        Ajustes.objects.filter(pk=Ajustes.cargar().pk).update(usuarios_max=1)
        self.client.force_login(self.jefe)  # jefe ya es 1 usuario activo (el superusuario no cuenta)
        r = self.client.post(reverse("core:usuario_nuevo"), {"username": "nuevo", "first_name": "N", "last_name": "U", "is_active": "on",
                                                            "rol": ["Cajero"], "password1": "Clave-segura-123", "password2": "Clave-segura-123"})
        self.assertContains(r, "Tu plan incluye 1 usuarios")
