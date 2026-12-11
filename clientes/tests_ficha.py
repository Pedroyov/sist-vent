from django.contrib.auth.models import Group, User
from django.test import TestCase
from django.urls import reverse

from core.models import Ajustes, Bitacora

from .fichas import FichaError, anotar_atencion, guardar_datos
from .models import Cliente, NotaClinica


class FichaClinicaTests(TestCase):
    def setUp(self):
        a = Ajustes.cargar()
        a.modulos_inactivos = []
        a.funciones_inactivas = []
        a.save()
        self.cajero = User.objects.create_user("cajero", password="x-clave-123")
        self.cajero.groups.add(Group.objects.get(name="Cajero"))
        self.carla = User.objects.create_user("carla", password="x-clave-123")
        self.carla.groups.add(Group.objects.get(name="Profesional"))
        self.c = Cliente.objects.create(nombre="Rosa Díaz", telefono="987111222")

    def test_datos_y_notas(self):
        guardar_datos(self.c, self.carla, " Penicilina ", "Piel sensible")
        guardar_datos(self.c, self.carla, "Penicilina", "Piel sensible")  # sin cambios: no se anota de nuevo
        self.assertEqual(self.c.ficha_clinica.alergias, "Penicilina")
        self.assertEqual(Bitacora.objects.filter(accion="cliente.ficha").count(), 1)
        with self.assertRaisesMessage(FichaError, "Escribe la nota"):
            anotar_atencion(self.c, self.carla, "   ")
        anotar_atencion(self.c, self.carla, "Limpieza facial profunda")
        self.assertEqual(NotaClinica.objects.get().usuario, self.carla)

    def test_permiso_y_funcion(self):
        url = reverse("clientes:ficha", args=[self.c.pk])
        self.client.force_login(self.cajero)
        self.assertEqual(self.client.get(url).status_code, 403)  # el cajero no ve la ficha clínica
        self.assertNotContains(self.client.get(reverse("clientes:detalle", args=[self.c.pk])), "Ficha clínica")
        self.client.force_login(self.carla)
        self.client.post(url, {"accion": "datos", "alergias": "Látex", "antecedentes": ""})
        self.client.post(url, {"texto": "Masaje descontracturante"})
        r = self.client.get(url)
        self.assertContains(r, "Látex")
        self.assertContains(r, "Masaje descontracturante")
        self.assertContains(self.client.get(url + "?formato=a4"), "Masaje descontracturante")
        a = Ajustes.cargar()
        a.funciones_inactivas = ["ficha"]
        a.save()
        self.assertEqual(self.client.get(url).status_code, 404)
