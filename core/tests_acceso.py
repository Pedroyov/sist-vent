import os
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse


class AccesoTests(TestCase):
    def test_ojo_para_ver_la_clave(self):
        r = self.client.get(reverse("login"))
        self.assertContains(r, 'id="ver-clave"')

    def test_clave_del_admin_de_las_demos(self):
        with mock.patch.dict(os.environ, {"DEMO_CLAVE_ADMIN": "mi-clave-secreta-9"}):
            call_command("datos_demo", "--rubro", "TIE", verbosity=0)
        U = get_user_model()
        self.assertTrue(U.objects.get(username="admin").check_password("mi-clave-secreta-9"))
        self.assertFalse(U.objects.get(username="admin").check_password("demo1234"))
        self.assertTrue(U.objects.get(username="gerente").check_password("demo1234"))
        # la demo trae el plan Total de su negocio, con datos de sus funciones
        from core.models import Ajustes
        from core.planes import incluye
        from productos.models import Producto

        a = Ajustes.cargar()
        modulos, funciones = incluye(a.rubro, "TOT")
        self.assertEqual(a.plan, "TOT")
        self.assertFalse([m for m in modulos if m in a.modulos_inactivos])
        self.assertFalse([f for f in funciones if f in a.funciones_inactivas])
        self.assertEqual(Producto.objects.get(nombre="Queso fresco").codigo_balanza, "123")


class SoporteTests(TestCase):
    def setUp(self):
        from django.contrib.auth.models import Group

        U = get_user_model()
        self.soporte = U.objects.create_superuser("pedro", "", "x-clave-123")
        self.gerente = U.objects.create_user("gerente", password="x-clave-123", first_name="Gerente")
        self.gerente.groups.add(Group.objects.get(name="Administración"))

    def test_el_negocio_no_ve_la_cuenta_del_soporte(self):
        self.client.force_login(self.gerente)
        r = self.client.get(reverse("core:usuario_lista"))
        self.assertNotContains(r, "pedro")
        self.assertContains(r, "Gerente")
        self.assertEqual(self.client.get(reverse("core:usuario_editar", args=[self.soporte.pk])).status_code, 404)
        self.assertEqual(self.client.post(reverse("core:usuario_desbloquear", args=[self.soporte.pk])).status_code, 404)
        self.client.force_login(self.soporte)
        r = self.client.get(reverse("core:usuario_lista"))
        self.assertContains(r, "Soporte del sistema")
        self.assertContains(r, "Gerente")
