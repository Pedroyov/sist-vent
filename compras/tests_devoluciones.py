from decimal import Decimal

from django.urls import reverse

from caja.servicios import abrir, calcular, gastos
from productos.models import MovimientoStock

from . import tests as base
from .devoluciones import anular, devolver, se_puede
from .models import DevolucionCompra
from .servicios import CompraError, anular_compra, con_saldo, deudas_por_proveedor, pagar, por_proveedor, registrar_compra

D = Decimal
C = DevolucionCompra.Como


class DevolucionesTests(base.Base):
    def stock(self):
        self.arroz.refresh_from_db()
        return self.arroz.stock

    def test_descontar_de_la_deuda(self):
        c = registrar_compra(self.jefe, self.prov, self.items(libre="12"), "FAC", "F001", "1", credito=True)
        item = c.items.get(variante=self.arroz)
        antes = self.stock()
        self.assertEqual(len(se_puede(c)), 1)  # el flete no se devuelve
        d = devolver(c, self.jefe, {item.pk: "3"}, DevolucionCompra.Motivo.VENCIDO, C.DESCONTAR, "fecha corta")
        c.refresh_from_db()
        self.assertEqual((d.total, c.saldo, c.descontado, c.devuelto), (D("15"), D("47"), D("15"), D("15")))
        self.assertEqual(self.stock(), antes - 3)
        self.assertEqual(self.arroz.movimientos.first().tipo, MovimientoStock.Tipo.DEVOLUCION_PROVEEDOR)
        self.assertEqual(con_saldo().get().saldo, D("47"))  # la consulta con anotaciones da lo mismo
        self.assertEqual(deudas_por_proveedor()[0]["deuda"], D("47"))
        self.assertEqual(por_proveedor(self.hoy, self.hoy)["total"], D("47"))  # lo devuelto no se compró
        with self.assertRaisesMessage(CompraError, "solo se pueden devolver 7"):
            devolver(c, self.jefe, {item.pk: "8"}, DevolucionCompra.Motivo.VENCIDO, C.FUERA)
        with self.assertRaisesMessage(CompraError, "Solo se debe"):
            pagar(c, D("48"), self.jefe, "fuera")
        pagar(c, D("47"), self.jefe, "fuera")
        c.refresh_from_db()
        self.assertEqual(c.estado, "Pagada")
        with self.assertRaisesMessage(CompraError, "elige que te devolvió el dinero"):  # ya no se debe nada
            devolver(c, self.jefe, {item.pk: "1"}, DevolucionCompra.Motivo.FALLADO, C.DESCONTAR)

    def test_dinero_a_la_caja_y_anular(self):
        s = abrir(self.jefe, D("100"))
        c = registrar_compra(self.jefe, self.prov, self.items(), "FAC", "F001", "2", pago="caja")
        item = c.items.get()
        d = devolver(c, self.jefe, {item.pk: "2"}, DevolucionCompra.Motivo.FALLADO, C.CAJA)
        self.assertEqual(calcular(s)["esperado"], D("60"))  # 100 − 50 + 10
        c.refresh_from_db()
        self.assertEqual((c.pagado, c.saldo), (D("50"), D("0")))  # el reembolso no es un pago
        self.assertEqual(gastos(self.hoy, self.hoy)["proveedores"], D("50"))
        with self.assertRaisesMessage(CompraError, "anúlalas primero"):
            anular_compra(c, self.jefe, "x")
        antes = self.stock()
        anular(d, self.jefe, "se equivocó")
        self.assertEqual(self.stock(), antes + 2)
        self.assertEqual(calcular(s)["esperado"], D("60"))  # lo que entró a la caja queda en su cierre
        self.assertEqual(len(se_puede(c)), 1)
        with self.assertRaises(CompraError):
            anular(d, self.jefe, "otra vez")

    def test_sin_caja_no_queda_a_medias(self):
        c = registrar_compra(self.jefe, self.prov, self.items(), "FAC", "F001", "3", pago="fuera")
        antes = self.stock()
        with self.assertRaisesMessage(CompraError, "caja abierta"):
            devolver(c, self.jefe, {c.items.get().pk: "1"}, DevolucionCompra.Motivo.OTRO, C.CAJA)
        self.assertEqual((self.stock(), DevolucionCompra.objects.count()), (antes, 0))

    def test_pantalla(self):
        c = registrar_compra(self.jefe, self.prov, self.items(), "FAC", "F001", "4", credito=True)
        item = c.items.get()
        self.client.force_login(self.jefe)
        r = self.client.get(reverse("compras:devolver", args=[c.pk]))
        self.assertContains(r, "Que lo descuente de lo que le debo")
        self.assertNotContains(r, "a mi caja")  # sin caja abierta no se ofrece
        r = self.client.post(reverse("compras:devolver", args=[c.pk]), {f"cant_{item.pk}": "1", "motivo": "VEN", "como": "DES"})
        self.assertRedirects(r, reverse("compras:detalle", args=[c.pk]))
        self.assertContains(self.client.get(reverse("compras:detalle", args=[c.pk])), "descontado por devolución")
        self.client.force_login(self.cajero)
        self.assertEqual(self.client.get(reverse("compras:devolver", args=[c.pk])).status_code, 403)
