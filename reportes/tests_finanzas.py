from datetime import timedelta
from decimal import Decimal

from django.contrib.auth.models import Group, User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from caja.models import MovimientoCaja, TipoGasto
from caja.servicios import movimiento
from compras.models import Compra, Proveedor

from . import finanzas
from .graficas import barras
from . import tests as base

D = Decimal
C = MovimientoCaja.Categoria


class FinanzasTests(TestCase):
    vender = base.ReportesTests.vender

    def setUp(self):
        base.ReportesTests.setUp(self)
        self.alquiler, _ = TipoGasto.objects.get_or_create(nombre="Alquiler", defaults={"clase": TipoGasto.Clase.FIJO})

    def test_mes_a_mes_retiros_y_avisos(self):
        self.vender([(self.lomo, 5)], [{"metodo": "EFE", "monto": "100"}])  # ganancia bruta 55
        movimiento(self.caja, MovimientoCaja.Tipo.EGRESO, D("30"), "Alquiler", self.jefe, categoria=C.GASTO, tipo_gasto=self.alquiler)
        movimiento(self.caja, MovimientoCaja.Tipo.EGRESO, D("60"), "Para la casa", self.jefe, categoria=C.RETIRO)
        res = finanzas.resultado_mensual()
        m = res["filas"][-1]
        self.assertEqual(len(res["filas"]), 12)
        self.assertTrue(m["en_curso"])
        self.assertEqual((m["vendido"], m["costo"], m["fijos"], m["ganancia"], m["retiros"]), (D("100"), D("45"), D("30"), D("25"), D("60")))
        self.assertEqual((m["entro"], m["salio"]), (D("100"), D("30")))  # el retiro va aparte
        # un mes cerrado con pérdida y retiros mayores a la ganancia: puntos críticos
        res["filas"][-2].update({"vendido": D("500"), "ganancia": D("-40"), "retiros": D("200"), "en_curso": False})
        avisos = [t for _, t in finanzas.puntos_criticos(res, finanzas.proximos(), finanzas.valor_hoy())]
        self.assertTrue(any("pérdida de S/ 40.00" in t for t in avisos))
        self.assertTrue(any("Retiraste más de lo que ganó" in t for t in avisos))

    def test_proximos_30_dias_y_valor(self):
        prov = Proveedor.objects.create(nombre="Distribuidora")
        Compra.objects.create(proveedor=prov, total=D("500"), fecha=self.hoy, vence=self.hoy + timedelta(days=8), usuario=self.jefe)
        Compra.objects.create(proveedor=prov, total=D("80"), fecha=self.hoy - timedelta(days=20), vence=self.hoy - timedelta(days=2),
                              usuario=self.jefe)
        p = finanzas.proximos()
        sem = p["semanas"]
        self.assertEqual(len(sem), 4)
        self.assertEqual((sem[0]["proveedores"], sem[1]["proveedores"]), (D("80"), D("500")))  # lo vencido va a la primera semana
        self.assertEqual(p["detalle"]["vencido_pagar"], D("80"))
        self.assertEqual(sem[-1]["acumulado"], sum((s["neto"] for s in sem), D("0")))
        v = finanzas.valor_hoy()
        self.assertEqual(v["efectivo"], D("100"))  # la caja abierta con su inicial
        self.assertEqual(v["mercaderia"], D("100"))  # 50 gaseosas a S/ 2
        self.assertEqual((v["por_pagar"], v["valor"]), (D("580"), D("100") + D("100") - D("580")))
        avisos = [t for _, t in finanzas.puntos_criticos(finanzas.resultado_mensual(), p, v)]
        self.assertTrue(any("por pagar vencido a proveedores" in t for t in avisos))
        self.assertTrue(any("quedarte corto" in t for t in avisos))

    def test_pantalla_excel_y_permiso(self):
        self.vender([(self.gas, 2)], [{"metodo": "EFE", "monto": "6"}])
        self.client.force_login(self.jefe)
        r = self.client.get(reverse("reportes:seccion", args=["finanzas"]))
        self.assertContains(r, "Lo que tienes y lo que debes")
        self.assertContains(r, "<svg", count=3)
        self.assertContains(self.client.get(reverse("reportes:inicio")), reverse("reportes:capital"))  # llega aparte (HTMX)
        self.assertContains(self.client.get(reverse("reportes:capital")), "Capital del negocio hoy")
        x = self.client.get(reverse("reportes:seccion", args=["finanzas"]), {"excel": 1})
        self.assertEqual(x.status_code, 200)
        cajero = User.objects.create_user("caj", password="x-clave-123")
        cajero.groups.add(Group.objects.get(name="Cajero"))
        from core.models import PermisosRol

        pr = PermisosRol.objects.get(grupo__name="Cajero")
        pr.permisos = sorted(set(pr.permisos) | {"reportes.ver"} - {"productos.costos"})
        pr.save()
        self.client.force_login(cajero)
        self.assertEqual(self.client.get(reverse("reportes:seccion", args=["finanzas"])).status_code, 404)  # sin ver costos
        self.assertNotContains(self.client.get(reverse("reportes:inicio")), reverse("reportes:capital"))
        self.assertEqual(self.client.get(reverse("reportes:capital")).status_code, 403)

    def test_grafica(self):
        svg = barras(["Ene", "Feb"], [("Vendido", [D("100"), D("50")], "azul")], ("Ganancia", [D("20"), D("-10")], "verde"))
        self.assertIn("<rect", svg)
        self.assertIn("<polyline", svg)
        self.assertIn("Ganancia", svg)
        self.assertEqual(barras([], []), "")
