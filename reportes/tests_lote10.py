"""Correcciones de la auditoría de reportes (lote 10): cuotas como ingreso, descuento general repartido, deudores completos,
cuotas vencidas en Clientes y deudas, y el capital que llega aparte."""
from datetime import timedelta
from decimal import Decimal
from io import BytesIO

from django.test import TestCase
from django.urls import reverse
from openpyxl import load_workbook

from caja.servicios import gastos
from clientes.models import Cliente
from cobranzas.models import Cuota, Plan
from cobranzas.servicios import cobrar, inscribir
from ventas.servicios import registrar_venta

from . import servicios as s
from . import tests as base

D = Decimal


class IngresosConCuotasTests(TestCase):
    def setUp(self):
        base.ReportesTests.setUp(self)

    vender = base.ReportesTests.vender

    def test_cuotas_suman_como_ingreso(self):
        self.vender([(self.gas, 2)], [{"metodo": "EFE", "monto": "6"}])
        ana = Cliente.objects.create(nombre="Ana", telefono="987654321")
        insc = inscribir(ana, Plan.objects.create(nombre="Mensual", precio=D("90")), self.jefe, inicio=self.hoy)
        cobrar(ana, [insc.cuotas.first().pk], D("90"), "YAP", self.jefe, referencia="123456")
        r = s.resumen(self.hoy, self.hoy)
        self.assertEqual((r["total"], r["ventas"], r["cuotas"], r["n"]), (D("96"), D("6"), D("90"), 2))
        self.assertEqual(r["ganancia"], D("6") - D("4") + D("90"))  # la cuota no tiene costo
        self.assertEqual({m["codigo"]: m["total"] for m in r["metodos"]}, {"EFE": D("6"), "YAP": D("90")})
        self.assertEqual(s._cifras(self.hoy, self.hoy)["total"], D("96"))
        self.assertEqual(s.por_fecha(self.hoy, self.hoy)[0][0]["total"], D("96"))
        from .finanzas import resultado_mensual

        self.assertEqual(resultado_mensual(self.hoy, 1)["filas"][0]["vendido"], D("96"))
        self.client.force_login(self.jefe)
        r = self.client.get(reverse("reportes:seccion", args=["ganancia"]))
        self.assertContains(r, "+ Cuotas cobradas")
        self.assertContains(self.client.get(reverse("reportes:inicio")), "Ingresos")

    def test_descuento_general_repartido(self):
        registrar_venta(self.jefe, [{"variante": self.gas.pk, "cantidad": "2"}, {"variante": self.lomo.pk, "cantidad": "1"}],
                        [{"metodo": "EFE", "monto": "23.4"}], descuento=D("2.6"), descuento_motivo="cliente frecuente", puede_descontar=True)
        p = {x["nombre"]: x for x in s.productos(self.hoy, self.hoy)}
        self.assertEqual((p["Lomo"]["total"], p["Gaseosa"]["total"]), (D("18.00"), D("5.40")))  # 10 % menos a cada uno
        self.assertEqual(sum(x["total"] for x in p.values()), s.resumen(self.hoy, self.hoy)["total"])
        self.assertEqual(sum(x["ganancia"] for x in p.values()), s.resumen(self.hoy, self.hoy)["ganancia"])

    def test_deudores_todos_en_el_excel(self):
        for i in range(22):
            c = Cliente.objects.create(nombre=f"Cliente {i:02d}", limite_credito=D("100"))
            registrar_venta(self.jefe, [{"variante": self.gas.pk, "cantidad": "1"}], [{"metodo": "CRE", "monto": "3"}], cliente_id=c.pk, puede_fiar=True)
        d = s.deudores()
        self.assertEqual((d["n"], len(d["filas"]), len(d["top"])), (22, 22, 20))
        self.assertIsNotNone(d["filas"][0]["dias"])
        self.client.force_login(self.jefe)
        r = self.client.get(reverse("reportes:seccion", args=["clientes"]))
        self.assertContains(r, "Y 2 más")
        x = self.client.get(reverse("reportes:seccion", args=["clientes"]), {"excel": 1})
        self.assertEqual(load_workbook(BytesIO(x.content))["Deudores"].max_row, 23)

    def test_cuotas_vencidas_en_clientes_y_deudas(self):
        ana = Cliente.objects.create(nombre="Ana", telefono="987654321")
        inscribir(ana, Plan.objects.create(nombre="Mensual", precio=D("90")), self.jefe, inicio=self.hoy - timedelta(days=40))
        q = s.cuotas_vencidas()
        self.assertEqual((q["n"], q["total"]), (1, Cuota.objects.filter(vence__lt=self.hoy).count() * D("90")))
        self.client.force_login(self.jefe)
        r = self.client.get(reverse("reportes:seccion", args=["clientes"]))
        self.assertContains(r, "Cuotas vencidas")
        x = self.client.get(reverse("reportes:seccion", args=["clientes"]), {"excel": 1})
        self.assertIn("Cuotas vencidas", load_workbook(BytesIO(x.content)).sheetnames)

    def test_capital_aparte(self):
        self.client.force_login(self.jefe)
        self.assertContains(self.client.get(reverse("reportes:inicio")), 'hx-get="/reportes/capital/"')
        self.assertContains(self.client.get(reverse("reportes:capital")), "Capital del negocio hoy")
