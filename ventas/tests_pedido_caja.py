import json
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth.models import Group, User
from django.test import TestCase
from django.urls import reverse

from core.models import Ajustes
from personal.models import Persona
from productos.models import MovimientoStock, Producto
from productos.servicios import asegurar_variante_unica, mover_stock

from .models import Correlativo, PedidoCaja, Venta
from .pedidos_caja import buscar, enviar
from .servicios import VentaInvalida

D = Decimal


class PedidoCajaTests(TestCase):
    def setUp(self):
        Ajustes.objects.update_or_create(pk=1, defaults={"funciones_inactivas": [], "modulos_inactivos": [], "vender_sin_caja": True})
        self.cajero = User.objects.create_user("cajero", password="x-clave-123")
        self.cajero.groups.add(Group.objects.get(name="Cajero"))
        self.vendedora = User.objects.create_user("rosa", password="x-clave-123")
        self.vendedora.groups.add(Group.objects.get(name="Vendedor"))
        self.rosa = Persona.objects.create(nombre="Rosa", usuario=self.vendedora)
        self.cuaderno = Producto.objects.create(nombre="Cuaderno", precio=D("5.50"))
        self.vc = asegurar_variante_unica(self.cuaderno)
        mover_stock(self.vc, 20, MovimientoStock.Tipo.INGRESO)

    def _enviar(self, cant="2"):
        self.client.force_login(self.vendedora)
        return self.client.post(reverse("ventas:enviar_caja"), json.dumps({"items": [{"variante": self.vc.pk, "cantidad": cant}]}),
                                content_type="application/json")

    def test_enviar_numera_por_dia_y_no_mueve_stock(self):
        r = self._enviar()
        self.assertEqual(r.status_code, 200)
        self.assertEqual((r.json()["codigo"], r.json()["total"]), ("P-001", "11.00"))
        self.assertEqual(self._enviar("1").json()["codigo"], "P-002")
        self.vc.refresh_from_db()
        self.assertEqual(self.vc.stock, D("20"))
        self.assertFalse(Venta.objects.exists())
        # cada día empieza en P-001
        hoy = PedidoCaja.objects.get(numero=1).fecha
        PedidoCaja.objects.update(fecha=hoy - timedelta(days=1))
        Correlativo.objects.filter(nombre=f"pedido_caja:{hoy:%Y%m%d}").delete()  # como si el contador fuera de ayer
        self.assertEqual(self._enviar().json()["codigo"], "P-001")
        self.assertEqual(self.client.post(reverse("ventas:enviar_caja"), json.dumps({"items": []}),
                                          content_type="application/json").status_code, 400)

    def test_precio_a_mano_sin_permiso_se_ignora(self):
        p = enviar(self.vendedora, [{"variante": self.vc.pk, "cantidad": "1", "precio": "0.10"}])
        self.assertEqual((p.total, p.items[0]["precio"]), (D("5.50"), None))

    def test_buscar_por_numero(self):
        p = enviar(self.vendedora, [{"variante": self.vc.pk, "cantidad": "1"}])
        for t in ("P-001", "p1", " P 01 ", "1"):
            self.assertEqual(buscar(t), p, t)
        self.assertIsNone(buscar("P-9"))
        self.assertIsNone(buscar("hola"))
        self.assertIsNone(buscar("7750001234567"))
        self.client.force_login(self.cajero)
        r = self.client.get(reverse("ventas:pedidos_caja"), {"q": "P12"})
        self.assertContains(r, "No hay un pedido")
        r = self.client.get(reverse("ventas:pedidos_caja"), {"q": "p1"})
        self.assertRedirects(r, f"{reverse('ventas:pos')}?pedido={p.pk}", fetch_redirect_response=False)

    def test_cajera_cobra_y_queda_la_vendedora(self):
        p = enviar(self.vendedora, [{"variante": self.vc.pk, "cantidad": "2"}], "lleva forro")
        self.client.force_login(self.cajero)
        r = self.client.get(reverse("ventas:pedidos_caja"))
        self.assertContains(r, "P-001")
        self.assertContains(self.client.get(reverse("ventas:pos")), "Por cobrar en caja (1)")
        r = self.client.get(reverse("ventas:pos"), {"pedido": p.pk})
        self.assertContains(r, "Cobrando el pedido")
        cuerpo = {"token": "pc1", "pedido": p.pk, "items": [{"variante": self.vc.pk, "cantidad": "2"}],
                  "pagos": [{"metodo": "EFE", "monto": "11"}]}
        r = self.client.post(reverse("ventas:registrar"), json.dumps(cuerpo), content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)
        v = Venta.objects.get()
        p.refresh_from_db()
        self.assertEqual((p.estado, p.venta, p.cerrado_por), (PedidoCaja.Estado.COBRADO, v, self.cajero))
        self.assertEqual((v.atendio, v.atendio_persona, v.usuario), (self.vendedora, self.rosa, self.cajero))
        # ya cobrado: no se vuelve a cobrar ni a cargar
        cuerpo["token"] = "pc2"
        r = self.client.post(reverse("ventas:registrar"), json.dumps(cuerpo), content_type="application/json")
        self.assertEqual(r.status_code, 400)
        self.assertEqual(Venta.objects.count(), 1)
        r = self.client.get(reverse("ventas:pos"), {"pedido": p.pk})
        self.assertContains(r, "ya no está por cobrar")

    def test_vencido_y_cancelado(self):
        p = enviar(self.vendedora, [{"variante": self.vc.pk, "cantidad": "1"}])
        PedidoCaja.objects.filter(pk=p.pk).update(fecha=p.fecha - timedelta(days=1))
        p.refresh_from_db()
        self.assertTrue(p.vencido)
        self.assertIsNone(buscar("P-1"))
        self.client.force_login(self.cajero)
        cuerpo = {"token": "pv", "pedido": p.pk, "items": [{"variante": self.vc.pk, "cantidad": "1"}], "pagos": [{"metodo": "EFE", "monto": "5.50"}]}
        r = self.client.post(reverse("ventas:registrar"), json.dumps(cuerpo), content_type="application/json")
        self.assertEqual(r.status_code, 400)
        self.assertFalse(Venta.objects.exists())
        q = enviar(self.vendedora, [{"variante": self.vc.pk, "cantidad": "1"}])
        self.client.post(reverse("ventas:pedido_cancelar", args=[q.pk]))
        q.refresh_from_db()
        self.assertEqual(q.estado, PedidoCaja.Estado.CANCELADO)
        r = self.client.post(reverse("ventas:pedido_cancelar", args=[q.pk]), follow=True)
        self.assertContains(r, "ya está")

    def test_ticket_y_funcion_apagada(self):
        p = enviar(self.vendedora, [{"variante": self.vc.pk, "cantidad": "3"}])
        self.client.force_login(self.vendedora)
        r = self.client.get(reverse("ventas:pedido_ticket", args=[p.pk]))
        self.assertContains(r, "P-001")
        self.assertContains(r, "Cuaderno")
        self.assertContains(r, "<svg")
        self.assertContains(self.client.get(reverse("ventas:pos")), 'id="btn-enviar"')
        Ajustes.objects.filter(pk=1).update(funciones_inactivas=["pedido_caja"])
        self.assertEqual(self._enviar().status_code, 404)
        self.assertEqual(self.client.get(reverse("ventas:pedidos_caja")).status_code, 404)
        self.assertEqual(self.client.get(reverse("ventas:pedido_ticket", args=[p.pk])).status_code, 404)
        self.assertNotContains(self.client.get(reverse("ventas:pos")), 'id="btn-enviar"')

    def test_validacion_igual_que_al_cobrar(self):
        with self.assertRaises(VentaInvalida):
            enviar(self.vendedora, [{"variante": 9999, "cantidad": "1"}])
        self.assertFalse(PedidoCaja.objects.exists())
