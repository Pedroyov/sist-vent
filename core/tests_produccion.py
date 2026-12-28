"""Antes del primer cliente: el rubro no enciende módulos, secretos cifrados, crear_empresa, fotos en cualquier almacén
(disco o Spaces), /salud/ y respaldo."""
import io
import tempfile
from io import StringIO

from django.contrib.auth.models import Group, User
from django.core.files.storage import storages
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import CommandError, call_command
from django.db import connection
from django.test import TestCase, override_settings
from django.urls import reverse

from .cifrado import PREFIJO, cifrar, descifrar
from .models import Ajustes, Rubro, SegundoFactor

MEMORIA = {"default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
           "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}}


def png(tam=(1200, 900), color=(200, 30, 30)):
    from PIL import Image

    salida = io.BytesIO()
    Image.new("RGB", tam, color).save(salida, "PNG")
    return salida.getvalue()


class ProduccionTests(TestCase):
    def test_cambiar_rubro_no_enciende_modulos(self):
        jefe = User.objects.create_user("jefe", password="x-clave-123")
        jefe.groups.add(Group.objects.get(name="Administración"))
        a = Ajustes.cargar()
        a.modulos_inactivos = ["mesas", "cocina", "reservas"]
        a.save()
        self.client.force_login(jefe)
        r = self.client.post(reverse("core:datos_negocio"), {
            "rubro": Rubro.RESTAURANTE, "nombre": "Sabor", "nombre_corto": "Sabor", "color": "#0d6efd", "ticket_ancho": 80,
            "metodos": ["YAP"], "funciones": ["variantes"], "descuentos_activos": "on", "delivery_costo": "0", "nivel_pedido": 2}, follow=True)
        a.refresh_from_db()
        self.assertEqual(a.rubro, Rubro.RESTAURANTE)
        self.assertFalse(a.tiene_modulo("mesas"))  # los módulos los decide el administrador principal
        self.assertContains(r, "Pídele al administrador principal")

    def test_secretos_cifrados(self):
        from facturacion.models import Config

        c = Config.cargar() if hasattr(Config, "cargar") else Config.objects.create()
        c.token = "mi-token-secreto"
        c.save()
        with connection.cursor() as cur:
            cur.execute("SELECT token FROM facturacion_config WHERE id = %s", [c.pk])
            crudo = cur.fetchone()[0]
        self.assertTrue(crudo.startswith(PREFIJO))
        self.assertNotIn("mi-token", crudo)
        c.refresh_from_db()
        self.assertEqual(c.token, "mi-token-secreto")
        u = User.objects.create_user("ana", password="x-clave-123")
        f = SegundoFactor.objects.create(usuario=u, secreto="JBSWY3DPEHPK3PXP")
        with connection.cursor() as cur:
            cur.execute("SELECT secreto FROM core_segundofactor WHERE id = %s", [f.pk])
            self.assertTrue(cur.fetchone()[0].startswith(PREFIJO))
        f.refresh_from_db()
        self.assertEqual(f.secreto, "JBSWY3DPEHPK3PXP")
        self.assertEqual(descifrar("texto-de-antes"), "texto-de-antes")  # lo guardado antes de cifrar se lee igual
        cifrado = cifrar("hola")
        with self.settings(CLAVE_CIFRADO="otra-clave-distinta"), self.assertLogs("core.cifrado", "ERROR"):
            self.assertEqual(descifrar(cifrado), "")  # con otra clave no se puede leer

    def test_crear_empresa(self):
        salida = StringIO()
        with self.assertRaisesMessage(CommandError, "--correo"):  # código por correo sin correo del administrador
            call_command("crear_empresa", nombre="Pollería El Buen Sabor", rubro="RES", usuario="carlos", segundo_paso="correo", stdout=StringIO())
        call_command("crear_empresa", nombre="Pollería El Buen Sabor", rubro="RES", usuario="carlos", nombre_admin="Carlos Ruiz",
                     ruc="20123456789", segundo_paso="correo", correo="carlos@ejemplo.com", stdout=salida)
        a = Ajustes.cargar()
        self.assertEqual((a.nombre, a.rubro, a.ruc, a.codigo_ingreso), ("Pollería El Buen Sabor", "RES", "20123456789", "COR"))
        self.assertIn("Segundo paso: Código por correo", salida.getvalue())
        self.assertTrue(a.tiene_modulo("mesas"))
        u = User.objects.get(username="carlos")
        self.assertTrue(u.is_superuser)
        clave = salida.getvalue().split("clave temporal: ")[1].split()[0]
        self.assertTrue(u.check_password(clave))
        self.assertIn("CRE", a.metodos_aceptados)  # un restaurante viene con Fiado
        with self.assertRaisesMessage(CommandError, "ya tiene usuarios"):
            call_command("crear_empresa", nombre="Otra", rubro="TIE", usuario="otro", segundo_paso="no", stdout=StringIO())

    def test_gimnasio_nuevo_viene_sin_fiado(self):
        """Cobra cuotas, no fía: «Fiado» viene desmarcado (solo cómo viene; se marca en Datos del negocio)."""
        call_command("crear_empresa", nombre="Vida Activa", rubro="ACA", usuario="ana", segundo_paso="no", stdout=StringIO())
        a = Ajustes.cargar()
        self.assertNotIn("CRE", a.metodos_aceptados)
        self.assertIn("EFE", a.metodos_aceptados)

    @override_settings(STORAGES=MEMORIA)
    def test_fotos_en_cualquier_almacen(self):
        from productos.models import Producto

        p = Producto.objects.create(nombre="Torta", precio=10, imagen=SimpleUploadedFile("torta.png", png(), "image/png"))
        p.procesar_imagen()  # sin rutas de disco: sirve igual con Spaces
        from PIL import Image

        with storages["default"].open(p.imagen.name) as f, Image.open(f) as im:
            self.assertEqual(max(im.size), 800)
        jefe = User.objects.create_user("jefe", password="x-clave-123")
        jefe.groups.add(Group.objects.get(name="Administración"))
        self.client.force_login(jefe)
        r = self.client.get(f"/archivos/{p.imagen.name}")
        self.assertEqual((r.status_code, r["Content-Type"]), (200, "image/png"))
        self.assertEqual(self.client.get("/archivos/productos/../../config/settings.py").status_code, 404)
        self.assertEqual(self.client.get("/archivos/productos/no-existe.png").status_code, 404)
        a = Ajustes.cargar()
        a.logo = SimpleUploadedFile("logo.png", png((300, 120)), "image/png")
        a.save()
        a.generar_iconos()
        self.assertTrue(storages["default"].exists("negocio/icono-192.png"))
        self.client.logout()
        self.assertEqual(self.client.get("/archivos/negocio/logo.png").status_code, 200)  # el logo es público

    def test_salud_y_respaldo(self):
        r = self.client.get("/salud/", HTTP_HOST="10.0.0.7")  # el chequeo del hosting llega con su IP interna
        self.assertEqual((r.status_code, r.content), (200, b"ok"))
        with self.assertRaisesMessage(CommandError, "SPACES_BUCKET"):
            call_command("respaldo", carpeta=tempfile.gettempdir(), nube=True, stdout=StringIO())


class FotoReducidaTests(TestCase):
    """Lote 26/12: una foto JPG de celular se abre ya reducida (menos memoria en la app de 512 MB) sin quedar chica."""

    def test_abre_reducida_sin_bajar_del_lado_pedido(self):
        import io

        from PIL import Image

        from core.utils import abrir_reducida

        b = io.BytesIO()
        Image.new("RGB", (4000, 3000), (200, 120, 40)).save(b, "JPEG")
        for lado, esperado in ((800, (1000, 750)), (1200, (2000, 1500)), (5000, (4000, 3000))):
            b.seek(0)
            with Image.open(b) as im:
                abrir_reducida(im, lado)
                im.load()
                self.assertEqual(im.size, esperado, lado)
        b2 = io.BytesIO()
        Image.new("RGB", (900, 600)).save(b2, "PNG")  # otros formatos: igual que siempre
        with Image.open(b2) as im:
            self.assertEqual(abrir_reducida(im, 800).size, (900, 600))


class RespaldosMensualesTests(TestCase):
    """Lote 26/12: además de los últimos 30 diarios, se conserva el primero de cada mes de los últimos 12 meses."""

    def test_que_se_borra(self):
        from datetime import date, timedelta

        from core.management.commands.respaldo import a_borrar

        dias = [date(2025, 1, 1) + timedelta(days=k) for k in range(730)]  # dos años, uno por día
        nombres = [f"respaldo_{d:%Y%m%d}_030000.zip" for d in dias] + ["otro.zip"]
        borrar = set(a_borrar(nombres, 30, 12))
        quedan = sorted(set(nombres) - borrar - {"otro.zip"})
        self.assertNotIn("otro.zip", borrar)  # solo toca los respaldos
        self.assertEqual(len(quedan), 30 + 12)  # 2–31 dic + el 1.º de cada mes de 2026 (el 1 de dic no está entre los 30)
        self.assertIn("respaldo_20260101_030000.zip", quedan)
        self.assertNotIn("respaldo_20251201_030000.zip", quedan)  # 13 meses atrás: se borra
        self.assertEqual(quedan[-30:], sorted(nombres[:-1])[-30:])
        self.assertEqual(a_borrar(nombres, 0, 12), [])  # guardar 0 = no borra nada
        self.assertEqual(len(a_borrar(nombres, 30, 0)), 730 - 30)  # sin mensuales: como antes


class IconoDelSistemaTests(TestCase):
    """Lote 26/12: sin logo, el ícono es un símbolo sobre el color del negocio. Lo elige solo el superusuario; vacío =
    el de su tipo de negocio; si sube logo, manda el logo."""

    def test_icono_por_rubro_elegido_y_logo(self):
        import io

        from django.contrib.auth.models import User
        from django.urls import reverse
        from PIL import Image

        from core.models import Ajustes

        a = Ajustes.cargar()
        a.rubro, a.color, a.icono, a.nombre = "GIM", "#198754", "", "Vida Activa"
        a.save()
        self.assertEqual(a.icono_url(192), "/icono/pesa198754/192.png")  # el de su tipo de negocio, con su color
        r = self.client.get(a.icono_url(512))  # público (pestaña, pantalla de ingreso, app instalada)
        self.assertEqual((r.status_code, r["Content-Type"]), (200, "image/png"))
        self.assertIn("immutable", r["Cache-Control"])
        with Image.open(io.BytesIO(r.content)) as im:
            self.assertEqual(im.size, (512, 512))
            self.assertEqual(im.getpixel((256, 40))[:3], (25, 135, 84))  # fondo con el color del negocio
            self.assertEqual(im.getpixel((2, 2))[3], 0)  # esquinas redondeadas (transparentes)
        with Image.open(io.BytesIO(self.client.get(a.icono_url(512, completo=True)).content)) as im:
            self.assertEqual(im.getpixel((2, 2))[3], 255)  # «maskable»: cuadrado entero
        for malo in ("/icono/pesa19875/192.png", "/icono/nada198754/192.png", "/icono/pesa198754/999.png"):
            self.assertEqual(self.client.get(malo).status_code, 404, malo)
        iconos = self.client.get(reverse("core:manifest")).json()["icons"]
        self.assertEqual(iconos[0]["src"], "/icono/pesa198754/192.png")
        self.assertEqual(iconos[2]["purpose"], "maskable")
        # solo el superusuario lo elige
        su = User.objects.create_superuser("prov", password="x-clave-123")
        self.client.force_login(su)
        self.assertContains(self.client.get(reverse("core:datos_negocio")), 'name="icono"')
        from core.forms import DatosNegocioForm

        self.assertNotIn("icono", DatosNegocioForm(instance=a, es_superusuario=False).fields)
        a.icono = "cubiertos"
        a.save()
        self.assertEqual(a.icono_url(180), "/icono/cubiertos198754/180.png")
        a.version_logo, a.logo = 1, "negocio/logo.png"  # con logo, manda el logo
        self.assertIn("negocio/icono-192.png", a.icono_url(192))


class IpDelClienteTests(TestCase):
    """Lote 26/12: en DigitalOcean App Platform la IP real viene en do-connecting-ip (X-Forwarded-For trae la de su
    servidor de entrada). Solo se lee si CABECERA_IP está configurada."""

    def test_cabecera_del_hosting(self):
        from django.test import RequestFactory

        from core.utils import ip_cliente

        r = RequestFactory().get("/", REMOTE_ADDR="10.0.0.5", HTTP_X_FORWARDED_FOR="203.0.113.9, 10.244.1.1",
                                 HTTP_DO_CONNECTING_IP="190.234.10.20")
        with self.settings(CABECERA_IP="", PROXIES_CONFIABLES=0):
            self.assertEqual(ip_cliente(r), "10.0.0.5")  # sin configurar: la de la conexión (no se cree a la cabecera)
        with self.settings(CABECERA_IP="", PROXIES_CONFIABLES=1):
            self.assertEqual(ip_cliente(r), "10.244.1.1")  # lo de antes: en App Platform daba la IP de DigitalOcean
        with self.settings(CABECERA_IP="do-connecting-ip", PROXIES_CONFIABLES=1):
            self.assertEqual(ip_cliente(r), "190.234.10.20")
            sin = RequestFactory().get("/", REMOTE_ADDR="10.0.0.5")
            self.assertEqual(ip_cliente(sin), "10.0.0.5")  # sin la cabecera: lo de siempre


class MarcaPyrSoftTests(TestCase):
    """Marca PyrSoft Negocios (26/12): la P al final del orden del ícono, siempre en su azul; las demos con la P; firma
    en la pantalla de ingreso; soporte por WhatsApp para quien administra; «Sistema PyrSoft» opcional en el ticket."""

    def setUp(self):
        from core.models import Ajustes

        self.a = Ajustes.cargar()
        self.a.nombre, self.a.rubro, self.a.color, self.a.icono = "", "TIE", "#198754", ""
        self.a.save()

    def test_icono_pyrsoft(self):
        import io

        from PIL import Image

        a = self.a
        self.assertEqual(a.icono_url(192), "/icono/pyrsoft2438c9/192.png")  # sin nombre: la P, en su azul (no el verde)
        a.nombre = "Bodega Rosa"
        self.assertEqual(a.icono_url(192), "/icono/bolsa198754/192.png")  # con nombre: el de su tipo
        a.rubro = "OTR"
        self.assertEqual(a.icono_url(192), "/icono/pyrsoft2438c9/192.png")  # «Otro»: la P
        a.rubro, a.icono = "TIE", "pyrsoft"
        self.assertEqual(a.icono_url(512, completo=True), "/icono/pyrsoft2438c9/512-completo.png")  # se puede elegir
        for url, esquina in (("/icono/pyrsoft2438c9/512.png", 0), ("/icono/pyrsoft2438c9/512-completo.png", 255),
                             ("/icono/pyrsoft198754/180.png", 255)):  # el color de la URL no la cambia; iPhone cuadrado
            with Image.open(io.BytesIO(self.client.get(url).content)) as im:
                self.assertEqual(im.getpixel((2, 2))[3], esquina, url)
                self.assertEqual(im.getpixel((im.width // 2, 30 * im.width // 512))[:3], (36, 56, 201), url)  # azul PyrSoft
        with self.settings(DEMO=True):  # demos: siempre la P, aunque tengan logo
            a.icono, a.version_logo, a.logo = "pesa", 1, "negocio/logo.png"
            self.assertEqual(a.icono_url(192), "/icono/pyrsoft2438c9/192.png")
        self.assertIn("negocio/icono-192.png", a.icono_url(192))  # fuera de la demo, el logo manda

    def test_ingreso_soporte_y_ticket(self):
        from django.contrib.auth.models import Group, User
        from django.urls import reverse

        r = self.client.get(reverse("login"))
        self.assertContains(r, "img/pyrsoft/negocios-color.svg")
        self.assertContains(r, "img/pyrsoft/negocios-blanco.svg")  # modo oscuro
        self.assertNotContains(r, "Sistema de ventas")  # sin lema no se repite
        cajero = User.objects.create_user("caj", password="x-clave-123")
        cajero.groups.add(Group.objects.get(name="Cajero"))
        jefe = User.objects.create_user("jefe", password="x-clave-123")
        jefe.groups.add(Group.objects.get(name="Administración"))
        manual = reverse("core:manual")
        with self.settings(SOPORTE_WHATSAPP="987654321"):
            self.client.force_login(jefe)
            r = self.client.get(manual)
            self.assertContains(r, "PyrSoft · Soporte por WhatsApp")
            self.assertContains(r, "https://wa.me/51987654321?text=")
            self.client.force_login(cajero)  # el texto del manual nombra el soporte: se busca el enlace, no la frase
            self.assertNotContains(self.client.get(manual), 'id="soporte-pyrsoft"')
        with self.settings(SOPORTE_WHATSAPP=""):
            self.client.force_login(jefe)
            self.assertNotContains(self.client.get(manual), 'id="soporte-pyrsoft"')
        # ticket: apagado por defecto y solo el superusuario lo cambia
        from core.forms import DatosNegocioForm

        self.assertFalse(self.a.ticket_pyrsoft)
        self.assertNotIn("ticket_pyrsoft", DatosNegocioForm(instance=self.a, es_superusuario=False).fields)
        self.assertIn("ticket_pyrsoft", DatosNegocioForm(instance=self.a, es_superusuario=True).fields)
