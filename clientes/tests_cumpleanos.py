from datetime import date, timedelta

from django.contrib.auth.models import Group, User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from .models import Cliente
from .servicios import cumpleanos, leer_cumpleanos


class CumpleanosTests(TestCase):
    def setUp(self):
        self.jefe = User.objects.create_user("jefe", password="x-clave-123")
        self.jefe.groups.add(Group.objects.get(name="Administración"))
        self.hoy = timezone.localdate()

    def cliente(self, nombre, d, telefono="987654321"):
        return Cliente.objects.create(nombre=nombre, telefono=telefono, cumple_dia=d.day, cumple_mes=d.month)

    def test_leer(self):
        self.assertEqual(leer_cumpleanos("5/3"), (5, 3))
        self.assertEqual(leer_cumpleanos("29-02"), (29, 2))
        self.assertIsNone(leer_cumpleanos(""))
        for malo in ("31/02", "15", "a/b"):
            with self.assertRaises(ValueError):
                leer_cumpleanos(malo)

    def test_quienes_y_saludar(self):
        ana = self.cliente("Ana Ríos", self.hoy)
        self.cliente("Luis", self.hoy + timedelta(days=3))
        self.cliente("Lejos", self.hoy + timedelta(days=60))
        self.assertEqual([f["cliente"].nombre for f in cumpleanos(self.hoy)], ["Ana Ríos"])
        self.assertEqual(len(cumpleanos(self.hoy, 6)), 2)
        self.client.force_login(self.jefe)
        self.assertContains(self.client.get("/?inicio=1"), "Hoy cumple Ana Ríos")
        r = self.client.get(reverse("clientes:saludar", args=[ana.pk]))
        self.assertTrue(r["Location"].startswith("https://wa.me/"))
        ana.refresh_from_db()
        self.assertEqual(ana.saludado_anio, self.hoy.year)
        self.assertNotContains(self.client.get("/?inicio=1"), "Hoy cumple Ana")
        self.assertContains(self.client.get(reverse("clientes:cumpleanos") + "?ver=semana"), "Saludado")

    def test_fin_de_anio_y_29_de_febrero(self):
        c = Cliente.objects.create(nombre="Año nuevo", cumple_dia=2, cumple_mes=1)
        self.assertEqual([f["fecha"] for f in cumpleanos(date(2026, 12, 30), 6)], [date(2027, 1, 2)])
        c.cumple_dia, c.cumple_mes = 29, 2
        c.save()
        self.assertEqual([f["fecha"] for f in cumpleanos(date(2027, 2, 28))], [date(2027, 2, 28)])

    def test_ficha(self):
        self.client.force_login(self.jefe)
        r = self.client.post(reverse("clientes:nuevo"), {"tipo_documento": "DNI", "numero_documento": "45123679", "nombre": "Rosa", "telefono": "987111222",
                                                       "cumpleanos": "07/08", "limite_credito": "0", "activo": "on"})
        self.assertEqual(r.status_code, 302, r.context and r.context["form"].errors)
        c = Cliente.objects.get(nombre="Rosa")
        self.assertEqual(c.cumpleanos, "07/08")
        self.assertContains(self.client.get(reverse("clientes:detalle", args=[c.pk])), "07/08")
        r = self.client.post(reverse("clientes:nuevo"), {"tipo_documento": "DNI", "numero_documento": "45123670", "nombre": "Mal", "cumpleanos": "40/40",
                                                       "limite_credito": "0", "activo": "on"})
        self.assertContains(r, "día/mes")


class CumpleanosPersonalTests(TestCase):
    def setUp(self):
        self.jefe = User.objects.create_user("jefe", password="x-clave-123")
        self.jefe.groups.add(Group.objects.get(name="Administración"))
        self.cajero = User.objects.create_user("cajero", password="x-clave-123")
        self.cajero.groups.add(Group.objects.get(name="Cajero"))
        self.hoy = timezone.localdate()

    def test_personal(self):
        from personal.models import Persona

        self.client.force_login(self.jefe)
        r = self.client.post(reverse("personal:nuevo"), {"nombre": "Luis", "telefono": "987000111", "cumpleanos": self.hoy.strftime("%d/%m"),
                                                       "color": Persona._meta.get_field("color").default, "orden": "0", "activo": "on"})
        p = Persona.objects.get(nombre="Luis")
        self.assertEqual((p.cumple_dia, p.cumple_mes), (self.hoy.day, self.hoy.month))
        self.assertEqual([f["persona"] for f in cumpleanos(self.hoy, personal=True)], [p])
        self.assertEqual(cumpleanos(self.hoy), [])  # no se mezcla con los clientes
        self.assertContains(self.client.get("/?inicio=1"), "Hoy cumple Luis (personal)")
        r = self.client.get(reverse("clientes:cumpleanos") + "?ver=hoy&de=personal")
        self.assertContains(r, "Luis")
        self.assertContains(r, "wa.me")
        self.client.force_login(self.cajero)  # quien no administra al personal no lo ve
        self.assertNotContains(self.client.get("/?inicio=1"), "Luis (personal)")
