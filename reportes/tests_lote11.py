"""Lote 11 de reportes: metas de venta, mejores clientes (nuevos y los que volvieron), antigüedad de deudas y el paso de un
número del reporte a las ventas que lo forman."""
from datetime import timedelta
from decimal import Decimal
from io import BytesIO

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook

from clientes.models import Cliente
from core.models import Bitacora
from ventas.models import Venta
from ventas.servicios import registrar_venta

from . import metas
from . import servicios as s
from . import tests as base
from .models import MetaVenta

D = Decimal


class MetasTests(TestCase):
    def setUp(self):
        base.ReportesTests.setUp(self)

    vender = base.ReportesTests.vender

    def test_meta_se_arrastra_y_avance(self):
        h = self.hoy
        self.assertIsNone(metas.avance(h))
        anterior = (h.replace(day=1) - timedelta(days=1))
        metas.poner(anterior.year, anterior.month, D("1000"), self.jefe)
        self.assertEqual(metas.meta_de(h.year, h.month), D("1000"))  # se arrastra la del mes pasado
        self.assertTrue(Bitacora.objects.filter(accion="meta.cambio").exists())
        self.vender([(self.lomo, 5)], [{"metodo": "EFE", "monto": "100"}])
        a = metas.avance(h)
        self.assertEqual((a["meta"], a["vendido"], a["pct"], a["falta"]), (D("1000"), D("100"), 10, D("900")))
        self.assertEqual(a["por_dia"], (D("900") / a["dias_quedan"]).quantize(D("0.01")))
        from .finanzas import resultado_mensual

        f = resultado_mensual(h, 2)
        self.assertTrue(f["con_metas"])
        self.assertEqual((f["filas"][-1]["meta"], f["filas"][-1]["cumplimiento"]), (D("1000"), 10))

    def test_pantalla_meta(self):
        self.client.force_login(self.jefe)
        self.assertContains(self.client.get(reverse("reportes:inicio")), "Ponte una meta de ventas")
        r = self.client.post(reverse("reportes:meta"), {"monto": "5000"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(MetaVenta.objects.get().monto, D("5000"))
        self.assertContains(self.client.get(reverse("reportes:inicio")), "Meta de ")
        self.client.force_login(self.mozo)
        self.assertEqual(self.client.get(reverse("reportes:meta")).status_code, 403)


class ClientesYAntiguedadTests(TestCase):
    def setUp(self):
        base.ReportesTests.setUp(self)
        self.ana = Cliente.objects.create(nombre="Ana Vieja", limite_credito=D("500"))
        self.beto = Cliente.objects.create(nombre="Beto Nuevo", limite_credito=D("500"))

    def vender(self, cliente, monto, metodo="EFE", dias_atras=0):
        v = registrar_venta(self.jefe, [{"variante": self.lomo.pk, "cantidad": str(monto // 20)}], [{"metodo": metodo, "monto": str(monto)}],
                            cliente_id=cliente.pk if cliente else None, puede_fiar=True)
        if dias_atras:
            Venta.objects.filter(pk=v.pk).update(fecha=timezone.now() - timedelta(days=dias_atras))
        return v

    def test_mejores_clientes_nuevos_y_recurrentes(self):
        self.vender(self.ana, 20, dias_atras=40)  # ya compraba antes
        self.vender(self.ana, 40)
        self.vender(self.beto, 60)
        self.vender(None, 20)
        c = s.clientes_periodo(self.hoy, self.hoy)
        self.assertEqual([(f["cliente"].nombre, f["total"], f["nuevo"]) for f in c["filas"]],
                         [("Beto Nuevo", D("60"), True), ("Ana Vieja", D("40"), False)])
        self.assertEqual((c["nuevos"]["n"], c["recurrentes"]["n"], c["sin_cliente"]["n"]), (1, 1, 1))
        self.client.force_login(self.jefe)
        r = self.client.get(reverse("reportes:seccion", args=["clientes"]), {"p": "hoy"})
        self.assertContains(r, "Mejores clientes")
        from core.models import Ajustes

        a = Ajustes.cargar()
        a.modulos_inactivos = [m for m in a.modulos_inactivos if m != "cobranzas"]
        a.save()
        r = self.client.get(reverse("reportes:seccion", args=["clientes"]), {"p": "hoy"})
        self.assertContains(r, reverse("clientes:detalle", args=[self.beto.pk]))  # con mensualidades: su ficha (ventas y cuotas)
        a.modulos_inactivos = [*a.modulos_inactivos, "cobranzas"]
        a.save()
        r = self.client.get(reverse("reportes:seccion", args=["clientes"]), {"p": "hoy"})
        self.assertContains(r, f"?cliente={self.beto.pk}&desde=")  # una tienda: sus ventas del periodo, como siempre
        r = self.client.get(reverse("ventas:lista"), {"cliente": self.beto.pk})
        self.assertContains(r, "Solo las ventas de Beto Nuevo")

    def test_antiguedad_fiado_y_proveedores(self):
        ventas = [(self.vender(self.ana, 100, "CRE"), 10), (self.vender(self.beto, 40, "CRE"), 75), (self.vender(self.beto, 80, "CRE"), 120)]
        for v, n in ventas:  # se fía hoy y luego se mueve la fecha (con deuda vencida ya no se le fiaría)
            Venta.objects.filter(pk=v.pk).update(fecha=timezone.now() - timedelta(days=n))
        a = s.antiguedad_cobrar(self.hoy)
        self.assertEqual([t["total"] for t in a["tramos"]], [D("100"), D("0"), D("40"), D("80")])
        self.assertEqual(a["filas"][0]["nombre"], "Beto Nuevo")
        from compras.models import Proveedor
        from compras.servicios import registrar_compra

        prov = Proveedor.objects.create(nombre="Distribuidora", ruc="20100070970")
        registrar_compra(self.jefe, prov, [{"variante": self.gas.pk, "cantidad": "10", "costo": "5"}], "FAC", "F001", "1",
                         fecha=self.hoy - timedelta(days=45), credito=True)
        p = s.antiguedad_pagar(self.hoy)
        self.assertEqual([t["total"] for t in p["tramos"]], [D("0"), D("50"), D("0"), D("0")])
        self.client.force_login(self.jefe)
        self.assertContains(self.client.get(reverse("reportes:seccion", args=["clientes"])), "Antigüedad de lo que te deben")
        self.assertContains(self.client.get(reverse("reportes:seccion", args=["compras"])), "Antigüedad de lo que debes")
        wb = load_workbook(BytesIO(self.client.get(reverse("reportes:inicio"), {"excel": "1"}).content))
        self.assertIn("Antigüedad por cobrar", wb.sheetnames)
        self.assertIn("Antigüedad por pagar", wb.sheetnames)
        self.assertIn("Clientes del periodo", wb.sheetnames)


class DetalleTests(TestCase):
    """Del número del reporte a las ventas que lo forman."""

    def setUp(self):
        base.ReportesTests.setUp(self)

    vender = base.ReportesTests.vender

    def test_enlaces_a_ventas(self):
        self.vender([(self.gas, 2)], [{"metodo": "EFE", "monto": "6"}])
        self.vender([(self.lomo, 1)], [{"metodo": "EFE", "monto": "20"}])
        self.client.force_login(self.jefe)
        hoy = self.hoy.isoformat()
        r = self.client.get(reverse("reportes:inicio"), {"p": "hoy"})
        self.assertContains(r, f"?desde={hoy}&hasta={hoy}&estado=pagada")
        bebidas = self.gas.producto.categoria
        r = self.client.get(reverse("reportes:seccion", args=["productos"]), {"p": "hoy"})
        self.assertContains(r, f"?categoria={bebidas.pk}&desde=")
        r = self.client.get(reverse("ventas:lista"), {"categoria": bebidas.pk, "desde": hoy, "hasta": hoy})
        self.assertEqual(r.context["pagina"].paginator.count, 1)
        self.assertContains(r, "con productos de Bebidas")
        r = self.client.get(reverse("reportes:seccion", args=["tiempo"]), {"p": "hoy"})
        self.assertContains(r, f"?desde={hoy}&hasta={hoy}\"")
