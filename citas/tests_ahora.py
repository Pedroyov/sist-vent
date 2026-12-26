from datetime import time, timedelta
from decimal import Decimal as D
from unittest import mock

from django.contrib.auth.models import Group, User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.models import Ajustes
from personal.models import Persona

from .ahora import anotar, atender_aqui, quitar, tablero
from .models import Cita, Espera, Horario
from .servicios import CitaError, a_hora


class AhoraTests(TestCase):
    """Pantalla «Ahora»: quién está libre, a quién se atiende, la espera y atender en un toque."""

    def setUp(self):
        a = Ajustes.cargar()
        a.modulos_inactivos, a.funciones_inactivas = [], []
        a.save()
        self.hoy = timezone.localdate()
        self.caja = User.objects.create_user("caja", password="x")
        self.caja.groups.add(Group.objects.get(name="Administración"))
        self.diego = Persona.objects.create(nombre="Diego", atiende_citas=True, orden=1)
        self.ana = Persona.objects.create(nombre="Ana", atiende_citas=True, orden=2)
        self.carla = Persona.objects.create(nombre="Carla", atiende_citas=True, orden=3)
        for p, (e, s) in ((self.diego, (0, 23)), (self.ana, (0, 23)), (self.carla, (23, 23))):
            Horario.objects.create(profesional=p, dia=self.hoy.weekday(), entrada=time(e, 0), salida=time(s, 59) if s == 23 and e == 0 else time(23, 30))

    def test_estados_y_espera(self):
        atender_aqui(self.caja, self.ana)
        t = {x["p"].nombre: x for x in tablero()["tarjetas"]}
        self.assertEqual(t["Ana"]["estado"], "atiende")
        self.assertEqual(t["Diego"]["estado"], "libre")
        self.assertIn(t["Carla"]["estado"], ("fuera", "libre"))
        e = anotar(self.caja, "Juan", "", None)
        anotar(self.caja, "Pedro", "", self.ana)  # quiere a Ana, que está ocupada
        d = tablero()
        t = {x["p"].nombre: x for x in d["tarjetas"]}
        self.assertEqual(t["Diego"]["siguiente"], e)
        kevin = anotar(self.caja, "Kevin", "", self.diego)  # pidió a Diego: a Diego le toca él; Juan queda para otro libre
        t = {x["p"].nombre: x for x in tablero()["tarjetas"]}
        self.assertEqual(t["Diego"]["siguiente"], kevin)
        quitar(kevin)
        self.assertEqual([p.nombre for p in d["espera"][1].puede_con], [])  # Pedro espera a Ana
        c = atender_aqui(self.caja, self.diego, e)
        e.refresh_from_db()
        self.assertEqual((c.nombre, c.estado, e.cita, e.atendido is not None), ("Juan", Cita.Estado.EN_ATENCION, c, True))
        with self.assertRaises(CitaError):
            atender_aqui(self.caja, self.diego, e)  # ya no está en la espera
        with self.assertRaises(CitaError):
            anotar(self.caja, "  ")

    def test_cita_que_ya_debio_empezar(self):
        ahora = timezone.localtime()
        ini = max(0, ahora.hour * 60 + ahora.minute - 5)
        Cita.objects.create(fecha=self.hoy, inicio=a_hora(ini), fin=a_hora(min(ini + 30, 1439)), profesional=self.diego, nombre="Sofía",
                            estado=Cita.Estado.CONFIRMADA, creada_por=self.caja)
        t = {x["p"].nombre: x for x in tablero()["tarjetas"]}
        self.assertEqual((t["Diego"]["estado"], t["Diego"]["proxima"].nombre), ("cita", "Sofía"))

    def test_pantallas(self):
        self.client.force_login(self.caja)
        r = self.client.get(reverse("citas:ahora"))
        self.assertContains(r, "Atender aquí")
        self.assertContains(r, "En espera")
        r = self.client.post(reverse("citas:espera_anotar"), {"nombre": "Luis", "profesional": "", "next": "/"})
        self.assertRedirects(r, "/", fetch_redirect_response=False)
        e = Espera.objects.get(nombre="Luis")
        r = self.client.get(reverse("citas:ahora") + "?parcial=1&volver=/")
        self.assertContains(r, "Atender a Luis")
        self.assertContains(r, 'name="next" value="/"')
        self.assertNotContains(self.client.get(reverse("citas:ahora") + "?parcial=1&volver=https://malo.com/"), "malo.com")
        self.client.post(reverse("citas:ahora_atender"), {"profesional": self.diego.pk, "espera": e.pk, "next": "/"})
        self.assertTrue(Cita.objects.filter(nombre="Luis", profesional=self.diego, estado=Cita.Estado.EN_ATENCION).exists())
        e2 = anotar(self.caja, "Mario")
        self.client.post(reverse("citas:espera_quitar", args=[e2.pk]), {"next": "/"})
        e2.refresh_from_db()
        self.assertTrue(e2.se_fue)


class AlTerminarYPropinaTests(TestCase):
    def setUp(self):
        a = Ajustes.cargar()
        a.modulos_inactivos, a.funciones_inactivas = [], []
        a.save()
        self.jefe = User.objects.create_superuser("jefe", password="x")
        self.diego = Persona.objects.create(nombre="Diego", atiende_citas=True)
        Horario.objects.create(profesional=self.diego, dia=timezone.localdate().weekday(), entrada=time(0, 0), salida=time(23, 59))

    def test_nombre_y_celular_al_terminar(self):
        from productos.models import Producto
        from productos.servicios import asegurar_variante_unica

        v = asegurar_variante_unica(Producto.objects.create(nombre="Corte", precio=D("25"), maneja_stock=False, tipo="S", unidad="SRV"))
        c = atender_aqui(self.jefe, self.diego)
        self.client.force_login(self.jefe)
        r = self.client.get(reverse("citas:registrar") + f"?cita={c.pk}")
        self.assertContains(r, 'name="nombre"')
        self.client.post(reverse("citas:registrar") + f"?cita={c.pk}", {"cita": c.pk, f"s{v.pk}": "1", "nombre": "Kevin", "telefono": "987654321"})
        c.refresh_from_db()
        self.assertEqual((c.nombre, c.telefono, c.servicio_id), ("Kevin", "987654321", v.pk))
        self.assertIsNotNone(c.cliente_id)

    def test_doble_toque_y_anular_vuelve_a_por_cobrar(self):
        """Encontrado en la revisión masiva: «Atender aquí» dos veces abría otra atención fantasma, y al anular la venta
        los servicios quedaban como cobrados."""
        import json as _json

        from productos.models import Producto
        from productos.servicios import asegurar_variante_unica
        from ventas.models import Venta
        from ventas.servicios import anular_venta
        from .servicios import CitaError

        c = atender_aqui(self.jefe, self.diego)
        with self.assertRaises(CitaError):
            atender_aqui(self.jefe, self.diego)
        self.assertEqual(Cita.objects.filter(profesional=self.diego, estado=Cita.Estado.EN_ATENCION).count(), 1)
        v = asegurar_variante_unica(Producto.objects.create(nombre="Corte", precio=D("25"), maneja_stock=False, tipo="S", unidad="SRV"))
        self.client.force_login(self.jefe)
        self.client.post(reverse("caja:mi_caja"), {"monto_inicial": "0"})
        self.client.post(reverse("citas:registrar") + f"?cita={c.pk}", {"cita": c.pk, f"s{v.pk}": "1"})
        ids = list(Cita.objects.filter(cobrada=False, estado=Cita.Estado.ATENDIDA).values_list("pk", flat=True))
        r = self.client.post(reverse("ventas:registrar"), _json.dumps({"items": [{"variante": v.pk, "cantidad": 1}], "citas": ids,
                             "pagos": [{"metodo": "EFE", "monto": "25"}], "token": "t-anular"}), content_type="application/json")
        self.assertEqual(r.status_code, 200)
        self.assertFalse(Cita.objects.filter(pk__in=ids, cobrada=False).exists())
        # otra pestaña con los mismos servicios (otro token): no se cobra dos veces; el reintento (mismo token) sí pasa
        r = self.client.post(reverse("ventas:registrar"), _json.dumps({"items": [{"variante": v.pk, "cantidad": 1}], "citas": ids,
                             "pagos": [{"metodo": "EFE", "monto": "25"}], "token": "t-otra"}), content_type="application/json")
        self.assertEqual(r.status_code, 400)
        self.assertIn("ya se cobró", r.json()["error"])
        r = self.client.post(reverse("ventas:registrar"), _json.dumps({"items": [{"variante": v.pk, "cantidad": 1}], "citas": ids,
                             "pagos": [{"metodo": "EFE", "monto": "25"}], "token": "t-anular"}), content_type="application/json")
        self.assertEqual((r.status_code, Venta.objects.count()), (200, 1))
        anular_venta(Venta.objects.get(), self.jefe, "Se cobró mal")
        self.assertEqual(Cita.objects.filter(pk__in=ids, cobrada=False, venta=None).count(), len(ids))
        # con ausencia hoy no se le abre atención; y una fecha imposible en la agenda no rompe
        from .models import Ausencia

        Ausencia.objects.create(profesional=self.diego, desde=timezone.localdate(), hasta=timezone.localdate(), motivo="Médico")
        with self.assertRaises(CitaError):
            atender_aqui(self.jefe, self.diego)
        self.assertEqual(self.client.get(reverse("citas:agenda") + "?fecha=2026-02-31").status_code, 200)

    def test_por_cobrar_arriba_en_ahora(self):
        """Lo que el barbero terminó desde su celular aparece arriba en Ahora con «Cobrar» directo a Vender."""
        from productos.models import Producto
        from productos.servicios import asegurar_variante_unica

        v = asegurar_variante_unica(Producto.objects.create(nombre="Corte", precio=D("25"), maneja_stock=False, tipo="S", unidad="SRV"))
        c = atender_aqui(self.jefe, self.diego)
        self.client.force_login(self.jefe)
        r = self.client.get(reverse("citas:ahora"))
        self.assertNotContains(r, "ahora-por-cobrar")
        self.client.post(reverse("citas:registrar") + f"?cita={c.pk}", {"cita": c.pk, f"s{v.pk}": "1", "nombre": "Kevin"})
        r = self.client.get(reverse("citas:ahora") + "?parcial=1")  # la pantalla se actualiza sola
        self.assertContains(r, "ahora-por-cobrar")
        self.assertContains(r, "Kevin")
        self.assertContains(r, f"{reverse('ventas:pos')}?citas={c.pk}")

    def test_resumen_para_el_dueno_y_tablero_para_caja(self):
        self.client.force_login(self.jefe)  # el dueño ve reportes: una línea
        r = self.client.get(reverse("core:inicio"))
        self.assertEqual(r.context["ahora"], "resumen")
        self.assertNotContains(r, "Atender aquí")
        caja = User.objects.create_user("caja2", password="x")
        caja.groups.add(Group.objects.get(name="Cajero"))
        a = Ajustes.cargar()
        a.rubro = "PEL"
        a.save()
        self.client.force_login(caja)  # el cajero de la peluquería va directo a Ahora, con un solo botón
        self.assertRedirects(self.client.get(reverse("core:inicio")), reverse("citas:ahora"), fetch_redirect_response=False)
        c = atender_aqui(self.jefe, self.diego)
        r = self.client.get(reverse("citas:ahora"))
        self.assertContains(r, "Terminar y cobrar")
        self.assertContains(r, "Terminar sin cobrar")
        self.assertTrue(c.pk)

    def test_columna_propinas_solo_si_se_pide_propina(self):
        from personal.reportes import _con_propina

        self.assertFalse(_con_propina())
        a = Ajustes.cargar()
        a.propina_activa = True
        a.save()
        self.assertTrue(_con_propina())
