from datetime import timedelta
from decimal import Decimal

from django.urls import reverse
from django.utils import timezone

from core.models import Ajustes
from ventas.models import MetodoPago

from .models import Encargo
from .servicios import EncargoError, entregar, guardar, reclamo_garantia
from .tests import Base

D = Decimal


class GarantiaTests(Base):
    def setUp(self):
        super().setUp()
        a = Ajustes.cargar()
        a.funciones_inactivas = [f for f in a.funciones_inactivas if f != "garantias"]
        a.save()

    def orden(self, dias=30):
        return guardar({"nombre": "Luis", "telefono": "987654321", "fecha_entrega": self.hoy, "equipo": "Licuadora Oster", "garantia_dias": dias},
                       [{"variante": self.va.pk, "cantidad": "1", "precio": "40"}], self.cajero, tipo=Encargo.Tipo.SERVICIO)

    def test_garantia_desde_la_entrega_y_reclamo_sin_cobro(self):
        o = self.orden()
        self.assertIsNone(o.garantia_hasta)  # aún no se entrega
        entregar(o, self.cajero, [{"metodo": MetodoPago.EFECTIVO, "monto": "40"}])
        o.refresh_from_db()
        self.assertEqual(o.garantia_hasta, self.hoy + timedelta(days=30))
        self.assertTrue(o.en_garantia())
        self.assertFalse(o.en_garantia(self.hoy + timedelta(days=31)))
        r = reclamo_garantia(o, self.cajero)
        self.assertEqual((r.garantia_de, r.equipo, r.total, r.items.count()), (o, "Licuadora Oster", D("0"), 0))
        with self.assertRaisesMessage(EncargoError, "Ya hay una orden de garantía abierta"):
            reclamo_garantia(o, self.cajero)
        guardar({"nombre": r.nombre, "fecha_entrega": self.hoy, "equipo": r.equipo, "detalle": "No enciende"}, [], self.cajero, encargo=r)
        self.assertIsNone(entregar(r, self.cajero, []))  # sin nada que cobrar: se entrega sin venta
        r.refresh_from_db()
        self.assertEqual((r.estado, r.venta), (Encargo.Estado.ENTREGADO, None))

    def test_sin_garantia_o_vencida_no_hay_reclamo(self):
        o = self.orden(dias=0)
        entregar(o, self.cajero, [{"metodo": MetodoPago.EFECTIVO, "monto": "40"}])
        with self.assertRaisesMessage(EncargoError, "no está en garantía"):
            reclamo_garantia(o, self.cajero)
        o2 = self.orden(dias=7)
        entregar(o2, self.cajero, [{"metodo": MetodoPago.EFECTIVO, "monto": "40"}])
        Encargo.objects.filter(pk=o2.pk).update(entregado_en=timezone.now() - timedelta(days=10))
        o2.refresh_from_db()
        with self.assertRaisesMessage(EncargoError, "no está en garantía"):
            reclamo_garantia(o2, self.cajero)
        # una orden normal sigue pidiendo productos
        with self.assertRaisesMessage(EncargoError, "al menos un producto"):
            guardar({"nombre": "X", "fecha_entrega": self.hoy}, [], self.cajero, tipo=Encargo.Tipo.SERVICIO)

    def test_pantallas(self):
        self.client.force_login(self.cajero)
        r = self.client.get(reverse("encargos:nuevo", args=["ordenes"]))
        self.assertContains(r, "Garantía (días)")
        o = self.orden(dias=15)
        r = self.client.get(reverse("encargos:nuevo", args=["ordenes"]))
        self.assertEqual(r.context["form"].initial.get("garantia_dias"), 15)  # la de la última orden
        entregar(o, self.cajero, [{"metodo": MetodoPago.EFECTIVO, "monto": "40"}])
        r = self.client.get(reverse("encargos:detalle", args=[o.pk]))
        self.assertContains(r, "Reclamo de garantía")
        self.assertContains(self.client.get(reverse("encargos:recepcion", args=[o.pk]) + "?formato=ticket"), "Garantía: 15 días")
        r = self.client.post(reverse("encargos:garantia", args=[o.pk]))
        n = Encargo.objects.get(garantia_de=o)
        self.assertRedirects(r, reverse("encargos:editar", args=[n.pk]))
        # apagada la función: no se ve ni se puede
        a = Ajustes.cargar()
        a.funciones_inactivas = a.funciones_inactivas + ["garantias"]
        a.save()
        self.assertNotContains(self.client.get(reverse("encargos:nuevo", args=["ordenes"])), "Garantía (días)")
        self.assertEqual(self.client.post(reverse("encargos:garantia", args=[o.pk])).status_code, 404)
