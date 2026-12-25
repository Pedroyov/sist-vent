"""Cliente sin cita que empieza sin elegir servicio: se marca lo que se le hizo al terminar (lo hace el cajero o el estilista)."""
from datetime import datetime, time
from unittest import mock

from django.urls import reverse
from django.utils import timezone

from .models import Cita
from .servicios import cerrar_pasadas, completar, por_cobrar, registrar_servicios
from .tests import Base


class SinServicioTests(Base):
    def a_las(self, hora, minuto=0):
        momento = timezone.make_aware(datetime.combine(self.lunes, time(hora, minuto)))
        return mock.patch("django.utils.timezone.now", return_value=momento)

    def test_cajero_empieza_sin_servicios_y_marca_al_terminar(self):
        self.client.force_login(self.cajero)
        with self.a_las(15):
            r = self.client.post(reverse("citas:registrar"), {"profesional": self.carla.pk, "momento": "ahora", "nombre": "Lucía"})
            self.assertEqual(r.status_code, 302)
            c = Cita.objects.get()
            self.assertEqual((c.estado, c.servicio_id, c.nombre, c.inicio, c.fin), (Cita.Estado.EN_ATENCION, None, "Lucía", time(15), time(15, 30)))
            self.assertContains(self.client.get(reverse("citas:agenda") + f"?fecha={self.lunes:%Y-%m-%d}"), "Servicios al terminar")
        with self.a_las(15, 50):
            r = self.client.post(reverse("citas:accion", args=[c.pk, "terminar"]), {"cobrar": "1"})
            self.assertRedirects(r, f"{reverse('citas:registrar')}?cita={c.pk}&cobrar=1", fetch_redirect_response=False)
            self.assertContains(self.client.get(r.url), "Terminar y cobrar")
            r = self.client.post(reverse("citas:registrar") + f"?cita={c.pk}",
                                 {"cita": c.pk, f"s{self.corte.pk}": "1", f"s{self.tinte.pk}": "1", "cobrar": "1"})
        hechas = list(Cita.objects.order_by("inicio", "pk"))
        self.assertEqual([x.servicio for x in hechas], [self.corte, self.tinte])
        self.assertTrue(all(x.estado == Cita.Estado.ATENDIDA and x.cuenta == c.pk and x.tiempo_real for x in hechas))
        self.assertEqual((hechas[0].inicio, hechas[-1].fin), (time(15), time(15, 50)))  # el tiempo real se reparte
        self.assertEqual(r.url, f"{reverse('ventas:pos')}?citas={hechas[0].pk},{hechas[1].pk}")

    def test_estilista_lo_marca_desde_su_celular(self):
        self.client.force_login(self.u_carla)
        with self.a_las(10):
            c = registrar_servicios(self.cajero, self.carla, [], "Pedro", empezar=True)[0]
            r = self.client.post(reverse("citas:registrar") + f"?cita={c.pk}", {"cita": c.pk, f"s{self.corte.pk}": "1"})
        self.assertRedirects(r, reverse("citas:mi_agenda"), fetch_redirect_response=False)
        c.refresh_from_db()
        self.assertEqual((c.servicio, c.estado), (self.corte, Cita.Estado.ATENDIDA))

    def test_sin_servicio_no_se_cobra_hasta_marcarlo(self):
        with self.a_las(10):
            c = registrar_servicios(self.cajero, self.ana, [], empezar=True)[0]
        cerrar_pasadas(self.lunes.replace(day=self.lunes.day) + (timezone.timedelta(days=1)))  # nadie tocó Terminar
        c.refresh_from_db()
        self.assertEqual(c.estado, Cita.Estado.ATENDIDA)
        self.client.force_login(self.cajero)
        with self.a_las(18):
            g = por_cobrar(desde_dias=30)[0]
            self.assertEqual(g["falta"], c)
            r = self.client.get(reverse("citas:por_cobrar"))
            self.assertContains(r, "¿Qué se le hizo?")
            self.assertNotContains(r, f"?citas={c.pk}")
            completar(c, self.cajero, [self.manicure])
        c.refresh_from_db()
        self.assertEqual((c.servicio, c.estado), (self.manicure, Cita.Estado.ATENDIDA))

    def test_ya_termino_pide_servicios(self):
        self.client.force_login(self.cajero)
        r = self.client.post(reverse("citas:registrar"), {"profesional": self.carla.pk, "momento": "termino"})
        self.assertContains(r, "Marca al menos un servicio")
        self.assertFalse(Cita.objects.exists())


class AtajoInicioTests(Base):
    def test_cajero_ve_cliente_sin_cita_solo_con_citas(self):
        from core.models import Ajustes

        self.client.force_login(self.cajero)  # agenda y cobra: hace las dos cosas
        self.assertContains(self.client.get(reverse("core:inicio") + "?inicio=1"), reverse("citas:registrar"))
        Ajustes.objects.filter(pk=1).update(modulos_inactivos=["citas"])  # un negocio sin citas (tienda, restaurante)
        self.assertNotContains(self.client.get(reverse("core:inicio") + "?inicio=1"), reverse("citas:registrar"))

    def test_quien_solo_vende_no_lo_ve(self):
        from django.contrib.auth.models import Group, User

        v = User.objects.create_user("vende", password="x-clave-123")
        v.groups.add(Group.objects.get(name="Vendedor"))
        self.client.force_login(v)
        self.assertNotContains(self.client.get(reverse("core:inicio") + "?inicio=1"), reverse("citas:registrar"))


class CobroDirectoTests(Base):
    def test_desde_por_cobrar_se_abre_la_ventana_de_cobro(self):
        from caja.servicios import abrir
        from decimal import Decimal

        abrir(self.cajero, Decimal("0"))
        c = registrar_servicios(self.cajero, self.carla, [self.corte])[0]
        self.client.force_login(self.cajero)
        r = self.client.get(reverse("ventas:pos") + f"?citas={c.pk}")
        self.assertEqual(r.context["citas"], [c.pk])
        self.assertContains(r, "if ((deCitas.length || pase !== null) && !habia && carrito.length) {")  # sola, si la venta estaba vacía
