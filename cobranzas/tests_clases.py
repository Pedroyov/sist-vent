from datetime import time, timedelta

from django.contrib.auth.models import Group, User
from django.urls import reverse

from clientes.models import Cliente
from core.models import Ajustes

from .clases import ClaseError, del_dia, marcar, quitar, separar
from .models import Asistencia, Clase, LugarClase, Plan
from .servicios import inscribir
from .tests import Base, D


class ClasesTests(Base):
    def setUp(self):
        super().setUp()
        a = Ajustes.cargar()
        a.funciones_inactivas = []  # clases y control de ingreso encendidos
        a.save()
        self.spinning = Clase.objects.create(nombre="Spinning", dias=[self.hoy.weekday()], hora=time(7), cupo=2)
        self.luis = Cliente.objects.create(nombre="Luis Paz", telefono="987000111")
        self.eva = Cliente.objects.create(nombre="Eva Ríos", telefono="987000222")
        self.i_ana, self.i_luis, self.i_eva = (inscribir(c, self.gym, self.cajero) for c in (self.ana, self.luis, self.eva))

    def test_cupo_y_un_lugar_por_socio(self):
        separar(self.spinning, self.hoy, self.i_ana, self.cajero)
        with self.assertRaisesMessage(ClaseError, "ya tiene su lugar"):
            separar(self.spinning, self.hoy, self.i_ana, self.cajero)
        separar(self.spinning, self.hoy, self.i_luis, self.cajero)
        with self.assertRaisesMessage(ClaseError, "llena (2 de 2)"):
            separar(self.spinning, self.hoy, self.i_eva, self.cajero)
        with self.assertRaisesMessage(ClaseError, "no tiene clase ese día"):
            separar(self.spinning, self.hoy + timedelta(days=1), self.i_eva, self.cajero)
        with self.assertRaisesMessage(ClaseError, "ya pasó"):
            separar(self.spinning, self.hoy - timedelta(days=7), self.i_eva, self.cajero)
        [c] = del_dia(self.hoy)
        self.assertEqual((c.ocupados, c.cupo), (2, 2))
        self.assertEqual(del_dia(self.hoy + timedelta(days=1)), [])

    def test_asistio_anota_el_ingreso_una_vez(self):
        lugar = separar(self.spinning, self.hoy, self.i_ana, self.cajero)
        marcar(lugar, self.cajero)
        self.assertEqual(Asistencia.objects.filter(inscripcion=self.i_ana).count(), 1)
        a = Asistencia.objects.get(inscripcion=self.i_ana)
        self.assertTrue(a.con_permiso)  # no había pagado: entra igual (ya está en clase) y queda anotado
        yoga = Clase.objects.create(nombre="Yoga", dias=[self.hoy.weekday()], hora=time(19), cupo=10)
        marcar(separar(yoga, self.hoy, self.i_ana, self.cajero), self.cajero)
        self.assertEqual(Asistencia.objects.filter(inscripcion=self.i_ana).count(), 1)  # ya entró hoy
        lugar.refresh_from_db()
        with self.assertRaisesMessage(ClaseError, "Ya asistió"):
            quitar(lugar)
        marcar(lugar, self.cajero, asistio=False)
        quitar(LugarClase.objects.get(pk=lugar.pk))
        self.assertFalse(LugarClase.objects.filter(pk=lugar.pk).exists())

    def test_pantallas_y_funcion_apagada(self):
        self.client.force_login(self.cajero)
        r = self.client.get(reverse("cobranzas:clases"))
        self.assertContains(r, "Spinning")
        url = reverse("cobranzas:clase", args=[self.spinning.pk])
        r = self.client.get(url, {"q": "luis"})
        self.assertContains(r, "Separar lugar")
        self.client.post(url, {"accion": "separar", "inscripcion": self.i_luis.pk, "fecha": self.hoy.isoformat()})
        lugar = LugarClase.objects.get(inscripcion=self.i_luis)
        self.client.post(url, {"accion": "asistio", "lugar": lugar.pk, "fecha": self.hoy.isoformat()})
        lugar.refresh_from_db()
        self.assertTrue(lugar.asistio)
        self.assertEqual(self.client.get(reverse("cobranzas:clase_nueva")).status_code, 403)  # el cajero no arma el horario
        self.client.force_login(self.jefe)
        r = self.client.post(reverse("cobranzas:clase_nueva"), {"nombre": "Yoga", "dias": ["0", "2"], "hora": "19:00", "duracion": "60",
                                                               "cupo": "12", "activa": "on"})
        self.assertEqual(Clase.objects.get(nombre="Yoga").dias, [0, 2])
        a = Ajustes.cargar()
        a.funciones_inactivas = ["clases"]
        a.save()
        self.assertEqual(self.client.get(reverse("cobranzas:clases")).status_code, 404)
        self.assertNotContains(self.client.get(reverse("cobranzas:inicio")), "Clases</a>")
