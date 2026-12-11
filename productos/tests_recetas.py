from decimal import Decimal

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from core.models import Ajustes

from . import produccion as prod
from . import recetas as rec
from .models import MovimientoStock, Producto, RecetaItem
from .servicios import asegurar_variante_unica, mover_stock

D = Decimal
T = MovimientoStock.Tipo


class Base(TestCase):
    def setUp(self):
        Ajustes.objects.update_or_create(pk=1, defaults={"funciones_inactivas": [], "modulos_inactivos": [], "vender_sin_caja": True})
        self.jefe = User.objects.create_user("jefe", password="x-clave-123", is_superuser=True)
        self.client.force_login(self.jefe)
        self.harina = self._insumo("Harina", "KG", "3.00", stock=50)
        self.gas = self._insumo("Gas", "UND", "48.00")
        self.pan = Producto.objects.create(nombre="Pan francés", precio=D("0.50"), unidad="UND")
        self.vpan = asegurar_variante_unica(self.pan)

    def _insumo(self, nombre, unidad, costo, stock=None):
        p = Producto.objects.create(nombre=nombre, precio=D("0"), costo=D(costo), unidad=unidad, es_insumo=True, maneja_stock=stock is not None)
        v = asegurar_variante_unica(p)
        if stock:
            mover_stock(v, stock, T.INICIAL)
        return p

    def armar(self):
        rec.agregar(self.pan, self.harina, "10")
        rec.agregar(self.pan, self.gas, "1/4")
        rec.cambiar_rinde(self.pan, "200")
        self.pan.refresh_from_db()


class RecetaTests(Base):
    def test_cantidades(self):
        self.assertEqual(rec.leer_cantidad("1/250"), D("0.004"))
        self.assertEqual(rec.leer_cantidad("0,25"), D("0.25"))
        for malo in ("", "0", "-1", "1/0", "abc"):
            with self.assertRaises(rec.RecetaInvalida):
                rec.leer_cantidad(malo)

    def test_costo_sale_de_la_receta_y_sube_con_el_insumo(self):
        self.armar()
        # (10 kg × 3 + 1/4 × 48) ÷ 200 = 42 ÷ 200 = 0.21
        self.assertEqual(self.pan.costo, D("0.21"))
        self.assertEqual(rec.margen(self.pan.precio, self.pan.costo), D("58.0"))
        # llega harina más cara: el costo promedio sube y el pan se recalcula solo
        mover_stock(self.harina.variantes.first(), 50, T.INGRESO, costo_unitario=D("5.00"))  # promedio 4.00
        self.pan.refresh_from_db()
        self.assertEqual(self.pan.costo, D("0.26"))  # (40 + 12) ÷ 200
        self.assertEqual([f["p"] for f in rec.bajos()], [])
        # se cambia a mano el costo del gas en su ficha
        Producto.objects.filter(pk=self.gas.pk).update(costo=D("200"))
        rec.recalcular_usando([self.gas.pk])
        self.pan.refresh_from_db()
        self.assertEqual(self.pan.costo, D("0.45"))  # (40 + 50) ÷ 200
        self.assertEqual([f["p"] for f in rec.bajos()], [self.pan])
        r = self.client.get(reverse("core:inicio"))
        self.assertContains(r, "con margen bajo")

    def test_no_en_circulo_y_sin_costo(self):
        masa = Producto.objects.create(nombre="Masa", precio=D("0"), es_insumo=False)
        rec.agregar(masa, self.harina, "1")
        rec.agregar(self.pan, masa, "0.1")  # sub-receta
        with self.assertRaises(rec.RecetaInvalida):
            rec.agregar(masa, self.pan, "1")
        with self.assertRaises(rec.RecetaInvalida):
            rec.agregar(self.pan, self.pan, "1")
        sal = self._insumo("Sal", "KG", "1")
        Producto.objects.filter(pk=sal.pk).update(costo=None)
        rec.agregar(self.pan, sal, "0.01")
        self.assertEqual(rec.calcular(self.pan)["faltan"], ["Sal"])

    def test_pantallas_y_funcion_apagada(self):
        r = self.client.post(reverse("productos:receta", args=[self.pan.pk]), {"accion": "agregar", "insumo": self.harina.pk, "cantidad": "0.05"})
        self.assertEqual(RecetaItem.objects.get().cantidad, D("0.05"))
        self.client.post(reverse("productos:receta", args=[self.pan.pk]), {"accion": "rinde", "rinde": "1"})
        r = self.client.get(reverse("productos:recetas"))
        self.assertContains(r, "Pan francés")
        self.assertContains(r, "Harina")
        r = self.client.get(reverse("productos:detalle", args=[self.pan.pk]))
        self.assertContains(r, "Receta")
        self.client.post(reverse("productos:receta", args=[self.pan.pk]), {"accion": "quitar", "item": RecetaItem.objects.get().pk})
        self.assertFalse(RecetaItem.objects.exists())
        Ajustes.objects.filter(pk=1).update(funciones_inactivas=["recetas", "produccion"])
        self.assertEqual(self.client.get(reverse("productos:recetas")).status_code, 404)
        self.assertEqual(self.client.get(reverse("productos:produccion")).status_code, 404)

    def test_el_insumo_no_se_vende(self):
        import json

        from ventas.views import _catalogo

        self.assertNotIn("Harina", [p["n"] for p in _catalogo()])
        cuerpo = {"token": "i1", "items": [{"variante": self.harina.variantes.first().pk, "cantidad": "1"}], "pagos": [{"metodo": "EFE", "monto": "0"}]}
        r = self.client.post(reverse("ventas:registrar"), json.dumps(cuerpo), content_type="application/json")
        self.assertContains(r, "es un insumo", status_code=400)
        r = self.client.get(reverse("productos:lista"), {"tipo": "I"})
        self.assertContains(r, "Harina")
        self.assertNotContains(r, "Pan francés")


class ProduccionTests(Base):
    def test_producir_y_anular(self):
        self.armar()
        Producto.objects.filter(pk=self.pan.pk).update(maneja_stock=True)
        self.vpan.refresh_from_db()
        r = self.client.post(reverse("productos:produccion"), {"accion": "ver", f"c{self.vpan.pk}": "100"})
        filas = r.context["vista"][0]
        self.assertEqual({f["insumo"].nombre: f["cantidad"] for f in filas}, {"Harina": D("5.000"), "Gas": D("0.125")})
        self.client.post(reverse("productos:produccion"), {"accion": "registrar", f"c{self.vpan.pk}": "100", "nota": "Mañana"})
        p = self.vpan.producto.__class__.objects.get(pk=self.pan.pk)
        from .models import Produccion

        pr = Produccion.objects.get()
        self.assertEqual(pr.costo, D("21.00"))
        self.vpan.refresh_from_db()
        self.assertEqual(self.vpan.stock, D("100"))
        h = self.harina.variantes.first()
        self.assertEqual(h.stock, D("45"))  # el gas no controla stock: no se mueve
        self.assertEqual(pr.insumos, [{"vid": h.pk, "nombre": "Harina", "cantidad": "5.000"}])
        with self.assertRaises(prod.ProduccionInvalida):
            prod.anular(pr, self.jefe, " ")
        self.client.post(reverse("productos:produccion"), {"accion": "anular", "produccion": pr.pk, "motivo": "Se anotó dos veces"})
        pr.refresh_from_db(); self.vpan.refresh_from_db(); h.refresh_from_db()
        self.assertTrue(pr.anulada)
        self.assertEqual((self.vpan.stock, h.stock), (D("0"), D("50")))
        with self.assertRaises(prod.ProduccionInvalida):
            prod.anular(pr, self.jefe, "otra vez")
        self.assertTrue(p.receta.exists())

    def test_sin_receta_solo_suma_stock(self):
        Ajustes.objects.filter(pk=1).update(funciones_inactivas=["recetas"])
        tortas = Producto.objects.create(nombre="Torta", precio=D("50"), maneja_stock=True)
        v = asegurar_variante_unica(tortas)
        p = prod.registrar(prod.leer({f"c{v.pk}": "3"}), self.jefe)
        v.refresh_from_db()
        self.assertEqual((v.stock, p.insumos), (D("3"), []))
        with self.assertRaises(prod.ProduccionInvalida):
            prod.registrar([], self.jefe)
        with self.assertRaises(prod.ProduccionInvalida):
            prod.leer({f"c{self.harina.variantes.first().pk}": "2"})  # un insumo no se produce


class EquilibrioTests(TestCase):
    def test_punto_de_equilibrio(self):
        from datetime import date

        from reportes.servicios import punto_equilibrio

        # vendió 10 000; costo 4 000; variables 1 000 → quedan 0.50 de cada sol; fijos 6 000 → hay que vender 12 000
        pe = punto_equilibrio(D("10000"), D("4000"), D("1000"), D("6000"), date(2026, 11, 1), date(2026, 11, 30))
        self.assertEqual((pe["pe"], pe["por_dia"], pe["falta"], pe["por_sol"]), (D("12000.00"), D("400.00"), D("2000.00"), D("0.50")))
        self.assertFalse(punto_equilibrio(D("100"), D("90"), D("20"), D("50"), date(2026, 11, 1), date(2026, 11, 1))["alcanza"])
        self.assertIsNone(punto_equilibrio(D("100"), D("10"), D("0"), D("0"), date(2026, 11, 1), date(2026, 11, 1)))
