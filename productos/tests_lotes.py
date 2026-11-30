"""Lotes y vencimiento, y etiquetas con código de barras."""
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth.models import Group, User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core import codigos
from core.models import Ajustes

from .models import Lote, MovimientoStock, Producto, Variante
from .servicios import ajustar_a, asegurar_variante_unica, mover_stock, por_vencer

D = Decimal
T = MovimientoStock.Tipo


class LotesTests(TestCase):
    def setUp(self):
        Ajustes.objects.update_or_create(pk=1, defaults={"funciones_inactivas": [], "modulos_inactivos": [], "vender_sin_caja": True})
        self.jefe = User.objects.create_user("jefe", password="x-clave-123")
        self.jefe.groups.add(Group.objects.get(name="Administración"))
        self.hoy = timezone.localdate()
        self.leche = Producto.objects.create(nombre="Leche fresca 1 L", precio=D("6"), vence=True)
        self.v = asegurar_variante_unica(self.leche)

    def test_sale_primero_lo_que_vence_antes(self):
        mover_stock(self.v, 10, T.INGRESO, lote={"codigo": "B2", "vence": self.hoy + timedelta(days=20)})
        mover_stock(self.v, 5, T.INGRESO, lote={"codigo": "A1", "vence": self.hoy + timedelta(days=5)})
        mover_stock(self.v, -7, T.VENTA)
        a1, b2 = Lote.objects.get(codigo="A1"), Lote.objects.get(codigo="B2")
        self.assertEqual((a1.cantidad, b2.cantidad), (D("0"), D("8")))
        mover_stock(self.v, 2, T.DEVOLUCION)  # lo que vuelve regresa al lote de donde salió
        self.assertEqual(Lote.objects.get(codigo="A1").cantidad, D("2"))
        ajustar_a(Variante.objects.get(pk=self.v.pk), D("4"), self.jefe, "Conteo")  # 10 → 4: salen 6, primero A1
        self.assertEqual((Lote.objects.get(codigo="A1").cantidad, Lote.objects.get(codigo="B2").cantidad), (D("0"), D("4")))

    def test_por_vencer_y_dar_de_baja(self):
        mover_stock(self.v, 3, T.INGRESO, lote={"codigo": "V", "vence": self.hoy - timedelta(days=1)})
        mover_stock(self.v, 6, T.INGRESO, lote={"codigo": "N", "vence": self.hoy + timedelta(days=60)})
        self.assertEqual([l.codigo for l in por_vencer(30, self.hoy)], ["V"])
        self.client.force_login(self.jefe)
        r = self.client.get(reverse("productos:vencimientos"))
        self.assertContains(r, "venció hace 1 día")
        self.assertContains(self.client.get(reverse("core:inicio")), "lote vencido")
        lote = Lote.objects.get(codigo="V")
        self.client.post(reverse("productos:vencimientos"), {"lote": lote.pk})
        self.assertEqual((Lote.objects.get(codigo="V").cantidad, Lote.objects.get(codigo="N").cantidad), (D("0"), D("6")))
        self.assertEqual(Variante.objects.get(pk=self.v.pk).stock, D("6"))

    def test_compra_con_lote(self):
        from compras.models import Proveedor
        from compras.servicios import registrar_compra

        prov = Proveedor.objects.create(nombre="Gloria SA", ruc="20100190797")
        registrar_compra(self.jefe, prov, [{"variante": self.v.pk, "cantidad": "12", "costo": "4", "lote": "L-77",
                                             "vence": (self.hoy + timedelta(days=10)).isoformat()}], pago="fuera")
        l = Lote.objects.get()
        self.assertEqual((l.codigo, l.cantidad), ("L-77", D("12")))

    def test_sin_la_funcion_no_se_pide_lote(self):
        Ajustes.objects.filter(pk=1).update(funciones_inactivas=["lotes"])
        self.client.force_login(self.jefe)
        self.assertNotContains(self.client.get(reverse("productos:movimiento", args=[self.leche.pk])), 'name="vence"')
        Ajustes.objects.filter(pk=1).update(funciones_inactivas=[])
        self.assertContains(self.client.get(reverse("productos:movimiento", args=[self.leche.pk])), 'name="vence"')


class EtiquetasTests(TestCase):
    def setUp(self):
        Ajustes.objects.update_or_create(pk=1, defaults={"modulos_inactivos": []})
        self.jefe = User.objects.create_user("jefe", password="x-clave-123")
        self.jefe.groups.add(Group.objects.get(name="Administración"))
        self.a = asegurar_variante_unica(Producto.objects.create(nombre="Cuaderno A4", precio=D("8.50")))
        self.b = asegurar_variante_unica(Producto.objects.create(nombre="Lapicero azul", precio=D("1.50")))
        self.b.codigo = "7750182001236"
        self.b.save()

    def test_codigos(self):
        self.assertTrue(codigos.es_ean13(codigos.ean_interno(42)))
        self.assertTrue(codigos.ean_interno(42).startswith("20"))
        self.assertEqual(codigos.modulos("4006381333931")[:3], "101")  # EAN-13 de fábrica
        self.assertIn("<svg", codigos.svg("ABC-123"))
        with self.assertRaises(ValueError):
            codigos.svg("ñandú")

    def test_dar_codigo_e_imprimir(self):
        self.client.force_login(self.jefe)
        self.assertContains(self.client.get(reverse("productos:etiquetas")), "no tiene código")
        self.client.post(reverse("productos:etiquetas"), {"accion": "generar"})
        self.a.refresh_from_db()
        self.assertTrue(codigos.es_ean13(self.a.codigo))
        r = self.client.post(reverse("productos:etiquetas"), {"formato": "50x25", "precio": "1", f"c_{self.a.pk}": "3", f"c_{self.b.pk}": "1"})
        self.assertEqual(r.content.decode().count('class="et"'), 4)
        self.assertContains(r, "S/ 8.50")
        self.assertContains(r, "<svg")
