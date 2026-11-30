from datetime import time, timedelta
from decimal import Decimal

from django.contrib.auth.models import Group, User
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from citas.models import Cita, Config as CitasConfig, Horario
from core.models import Ajustes
from personal.models import Persona
from productos.models import Producto
from productos.servicios import asegurar_variante_unica
from reservas.models import Reserva


class ReservarPorInternetTests(TestCase):
    def setUp(self):
        cache.clear()
        self.a = Ajustes.cargar()
        self.a.modulos_inactivos = []
        self.a.funciones_inactivas = []
        self.a.save()
        CitasConfig.objects.update_or_create(pk=1, defaults={"intervalo": 30, "duracion": 30})
        corte = Producto.objects.create(nombre="Corte", tipo=Producto.Tipo.SERVICIO, precio=Decimal("25"), maneja_stock=False, duracion_min=30)
        self.corte = asegurar_variante_unica(corte)
        self.carla = Persona.objects.create(nombre="Carla")
        for d in range(7):
            Horario.objects.create(profesional=self.carla, dia=d, entrada=time(9), salida=time(18))
        self.manana = timezone.localdate() + timedelta(days=1)

    def test_apagada_no_existe(self):
        self.a.funciones_inactivas = ["en_linea"]
        self.a.save()
        self.assertEqual(self.client.get(reverse("reservar")).status_code, 404)
        self.assertEqual(self.client.get(reverse("pedir_cita")).status_code, 404)
        self.assertEqual(self.client.get(reverse("pedir_mesa")).status_code, 404)

    def test_sin_un_modulo_sigue_la_otra(self):
        self.a.modulos_inactivos = ["reservas"]
        self.a.save()
        self.assertRedirects(self.client.get(reverse("reservar")), reverse("pedir_cita"))
        self.assertEqual(self.client.get(reverse("pedir_mesa")).status_code, 404)

    def test_pedir_cita_sin_usuario(self):
        self.assertContains(self.client.get(reverse("reservar")), "Pedir una cita")
        url = reverse("pedir_cita")
        r = self.client.get(url, {"s": self.corte.pk, "f": self.manana.isoformat()})
        self.assertContains(r, "9:00 am")
        r = self.client.post(url, {"s": self.corte.pk, "f": self.manana.isoformat(), "t": 540, "nombre": "Lucía", "telefono": "987111222"})
        self.assertContains(r, "Te escribiremos")
        c = Cita.objects.get()
        self.assertEqual((c.estado, c.profesional, c.inicio, c.creada_por), (Cita.Estado.PENDIENTE, self.carla, time(9), None))
        self.assertTrue(c.cliente_id)
        # la hora ya no se ofrece
        r = self.client.get(url, {"s": self.corte.pk, "f": self.manana.isoformat()})
        self.assertNotContains(r, ">9:00 am<")
        # y en la agenda se ve que vino por internet
        jefe = User.objects.create_user("jefe", password="x-clave-123")
        jefe.groups.add(Group.objects.get(name="Administración"))
        self.client.force_login(jefe)
        self.assertContains(self.client.get(reverse("citas:detalle", args=[c.pk])), "por internet")

    def test_robot_y_freno(self):
        url = reverse("pedir_mesa")
        datos = {"fecha": self.manana.isoformat(), "hora": "20:00", "personas": "4", "nombre": "Raúl", "telefono": "987111222"}
        self.client.post(url, dict(datos, web="spam"))
        self.assertFalse(Reserva.objects.exists())
        for _ in range(6):
            self.client.post(url, datos)
        self.assertEqual(Reserva.objects.count(), 5)
        r = Reserva.objects.first()
        self.assertEqual((r.estado, r.mesa, r.creada_por, r.personas), (Reserva.Estado.PENDIENTE, None, None, 4))

    def test_mesa_exige_celular_y_anticipacion(self):
        url = reverse("pedir_mesa")
        r = self.client.post(url, {"fecha": self.manana.isoformat(), "hora": "20:00", "personas": "2", "nombre": "Raúl", "telefono": ""})
        self.assertContains(r, "celular")
        hoy = timezone.localtime()
        r = self.client.post(url, {"fecha": hoy.date().isoformat(), "hora": hoy.strftime("%H:%M"), "personas": "2", "nombre": "Raúl",
                                   "telefono": "987111222"})
        self.assertFalse(Reserva.objects.exists())

    def test_qr_para_el_negocio(self):
        jefe = User.objects.create_user("jefe", password="x-clave-123")
        jefe.groups.add(Group.objects.get(name="Administración"))
        self.client.force_login(jefe)
        self.assertContains(self.client.get(reverse("core:datos_negocio")), "página para reservar")
        self.assertContains(self.client.get(reverse("reservar_qr")), "Escanea para reservar")
