from decimal import Decimal

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from core.codigos import digito_ean, leer_balanza
from core.models import Ajustes
from ventas.servicios import registrar_venta

from . import balanza
from .models import MovimientoStock, Producto, Temporada
from .servicios import asegurar_variante_unica, mover_stock

D = Decimal


def etiqueta(doce):
    return doce + digito_ean(doce)


class Base(TestCase):
    def setUp(self):
        Ajustes.objects.update_or_create(pk=1, defaults={"funciones_inactivas": [], "modulos_inactivos": [], "vender_sin_caja": True})
        self.jefe = User.objects.create_user("jefe", password="x-clave-123", is_superuser=True)
        self.client.force_login(self.jefe)


class BalanzaTests(Base):
    def setUp(self):
        super().setUp()
        self.queso = Producto.objects.create(nombre="Queso fresco", precio=D("24.00"), unidad="KG", codigo_balanza="123")
        self.vq = asegurar_variante_unica(self.queso)
        self.pan = Producto.objects.create(nombre="Pan de molde", precio=D("8.00"), unidad="UND", codigo_balanza="7")
        asegurar_variante_unica(self.pan)

    def test_leer_codigo(self):
        self.assertEqual(leer_balanza(etiqueta("210012301250")), ("123", D("1.25"), None))  # 1250 g
        self.assertEqual(leer_balanza(etiqueta("210012300735"), trae="I"), ("123", None, D("7.35")))  # S/ 7.35
        self.assertEqual(leer_balanza(etiqueta("21012301250"[:2] + "0123" + "001250"), digitos=4), ("123", D("1.25"), None))
        self.assertIsNone(leer_balanza("2100123012509"))  # dígito de control mal
        self.assertIsNone(leer_balanza(etiqueta("200012301250"), prefijo="20"))  # el 20 es de los códigos internos
        self.assertIsNone(leer_balanza(etiqueta("775012301250")))  # código de fábrica

    def test_vender_lo_pesado(self):
        v, cant = balanza.leer(etiqueta("210012300750"))
        self.assertEqual((v, cant), (self.vq, D("0.750")))
        a = Ajustes.cargar()
        a.balanza_trae = "I"
        a.save()
        self.assertEqual(balanza.leer(etiqueta("210012300600"))[1], D("0.250"))  # S/ 6.00 ÷ S/ 24 el kilo
        with self.assertRaisesMessage(balanza.BalanzaError, "se vende por unidades"):
            balanza.leer(etiqueta("210000700600"))
        with self.assertRaisesMessage(balanza.BalanzaError, "Ningún producto"):
            balanza.leer(etiqueta("210099900600"))
        r = self.client.get(reverse("ventas:balanza"), {"c": etiqueta("210012300360")})
        self.assertEqual(r.json(), {"vid": self.vq.pk, "cantidad": "0.150"})
        self.assertEqual(self.client.get(reverse("ventas:balanza"), {"c": "7750123012509"}).json(), {})
        venta = registrar_venta(self.jefe, [{"variante": self.vq.pk, "cantidad": "0.150"}], [{"metodo": "EFE", "monto": "3.60"}])
        self.assertEqual(venta.total, D("3.60"))
        a.funciones_inactivas = ["balanza"]
        a.save()
        self.assertIsNone(balanza.leer(etiqueta("210012300750")))

    def test_codigo_en_la_ficha_y_ajustes(self):
        self.assertEqual(balanza.normalizar("00045"), "45")
        datos = {"tipo": "P", "nombre": "Jamón", "precio": "30", "unidad": "KG", "codigo_balanza": "0123", "activo": "on", "maneja_stock": ""}
        r = self.client.post(reverse("productos:nuevo"), datos)
        self.assertContains(r, "Ese código ya lo tiene Queso fresco")
        datos["codigo_balanza"] = "0124"
        self.client.post(reverse("productos:nuevo"), datos)
        self.assertEqual(Producto.objects.get(nombre="Jamón").codigo_balanza, "124")
        r = self.client.get(reverse("productos:lista"), {"tipo": "B"})
        self.assertContains(r, "Jamón")
        self.assertNotContains(r, "Pan francés")


class TemporadasTests(Base):
    def setUp(self):
        super().setUp()
        self.verano = Temporada.objects.create(nombre="Verano 2027")
        self.polo = Producto.objects.create(nombre="Polo playero", precio=D("40"), temporada=self.verano)
        self.vp = asegurar_variante_unica(self.polo)
        mover_stock(self.vp, 10, MovimientoStock.Tipo.INICIAL)
        self.casaca = Producto.objects.create(nombre="Casaca", precio=D("120"))
        asegurar_variante_unica(self.casaca)

    def test_filtrar_liquidar_y_reporte(self):
        r = self.client.get(reverse("productos:lista"), {"tem": self.verano.pk})
        self.assertContains(r, "Polo playero")
        self.assertNotContains(r, "Casaca")
        r = self.client.get(reverse("productos:cambiar_precios"), {"modo": "POR", "valor": "-30", "tem": self.verano.pk})
        self.assertEqual([f["nombre"] for f in r.context["filas"]], ["Polo playero"])
        registrar_venta(self.jefe, [{"variante": self.vp.pk, "cantidad": "4"}], [{"metodo": "EFE", "monto": "160"}])
        r = self.client.get(reverse("reportes:seccion", args=["productos"]), {"p": "hoy"})
        [t] = r.context["temporadas"]
        self.assertEqual((t["etiqueta"], t["cantidad"], t["queda"], t["vendido_pct"]), ("Verano 2027", D("4"), D("6"), D("40")))

    def test_crear_y_terminar(self):
        self.client.post(reverse("productos:temporadas"), {"nombre": "Escolar 2027"})
        self.client.post(reverse("productos:temporadas"), {"nombre": "escolar 2027"})  # repetida: no
        self.assertEqual(Temporada.objects.filter(nombre__iexact="escolar 2027").count(), 1)
        self.client.post(reverse("productos:temporadas"), {"accion": "alternar", "temporada": self.verano.pk})
        self.verano.refresh_from_db()
        self.assertFalse(self.verano.activa)
        self.assertContains(self.client.get(reverse("productos:categorias")), "Terminada")
        a = Ajustes.cargar()
        a.funciones_inactivas = ["temporadas"]
        a.save()
        self.assertNotContains(self.client.get(reverse("productos:categorias")), "id=\"temporadas\"")
