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
