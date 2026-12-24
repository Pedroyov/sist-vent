from datetime import timedelta
from decimal import Decimal as D

from django.contrib.auth.models import Group, User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from clientes.models import Cliente
from core.models import Ajustes

from .models import Asistencia, Config, Inscripcion, Plan
from .servicios import baja_por_ausencia, inscribir, reactivar, sumar_meses, ya_no_vienen


class YaNoVienenTests(TestCase):
    def setUp(self):
        a = Ajustes.cargar()
        a.modulos_inactivos, a.funciones_inactivas = [], []
        a.save()
        self.hoy = timezone.localdate()
        self.admin = User.objects.create_superuser("jefe", password="x")
        self.plan = Plan.objects.create(nombre="Mensual", precio=D("100"))
        hace2 = sumar_meses(self.hoy, -2, self.hoy.day)
        self.ana = inscribir(Cliente.objects.create(nombre="Ana Ruiz"), self.plan, self.admin, inicio=hace2)
        self.beto = inscribir(Cliente.objects.create(nombre="Beto Paz"), self.plan, self.admin, inicio=self.hoy - timedelta(days=10))

    def test_lista_solo_los_de_mas_de_30_dias(self):
        lista = ya_no_vienen(self.hoy)
        self.assertEqual([a["insc"] for a in lista], [self.ana])  # Beto debe hace 10 días: todavía no
        self.assertEqual(lista[0]["deuda"], D("300"))  # 3 meses generados
        cfg = Config.cargar()
        cfg.dias_baja = 0
        cfg.save()
        self.assertEqual(ya_no_vienen(self.hoy), [])

    def test_con_control_de_ingreso_el_que_sigue_viniendo_no_sale(self):
        Asistencia.objects.create(inscripcion=self.ana, usuario=self.admin, con_permiso=True)
        self.assertEqual(ya_no_vienen(self.hoy), [])  # entró hoy aunque debe: no es que no venga
        a = Ajustes.cargar()
        a.funciones_inactivas = ["ingreso"]
        a.save()
        self.assertEqual([x["insc"] for x in ya_no_vienen(self.hoy)], [self.ana])  # sin control de ingreso solo cuenta la deuda

    def test_solo_se_exoneran_los_meses_despues_de_su_ultima_visita(self):
        primera = self.ana.cuotas.order_by("vence").first()
        Asistencia.objects.create(inscripcion=self.ana, usuario=self.admin,
                                  fecha=timezone.make_aware(timezone.datetime.combine(primera.vence + timedelta(days=3), timezone.datetime.min.time().replace(hour=8))))
        n = baja_por_ausencia(self.ana, self.admin)
        self.assertEqual(n, 2)  # el primer mes sí vino: lo sigue debiendo
        self.assertEqual(sum(c.pendiente for c in self.ana.cuotas.filter(anulada=False)), D("100"))

    def test_baja_exonera_los_meses_que_no_vino_y_al_volver_empieza_de_cero(self):
        n = baja_por_ausencia(self.ana, self.admin)
        self.ana.refresh_from_db()
        self.assertEqual(self.ana.estado, Inscripcion.Estado.BAJA)
        self.assertEqual(n, 3)
        self.assertEqual(sum(c.pendiente for c in self.ana.cuotas.filter(anulada=False)), D("0"))
        self.plan.precio = D("120")
        self.plan.save()
        reactivar(self.ana, self.admin)
        vivas = list(self.ana.cuotas.filter(anulada=False))
        self.assertEqual([(c.vence, c.monto) for c in vivas], [(self.hoy, D("120"))])

    def test_pantalla_y_permiso(self):
        self.client.force_login(self.admin)
        r = self.client.get(reverse("cobranzas:inicio"))
        self.assertContains(r, "ya no viene")
        r = self.client.get(reverse("cobranzas:ausentes"))
        self.assertContains(r, "Ana Ruiz")
        self.assertNotContains(r, "Beto Paz")
        r = self.client.post(reverse("cobranzas:ausentes"), {"insc": [self.ana.pk, self.beto.pk]}, follow=True)
        self.assertContains(r, "1 dado de baja")
        self.beto.refresh_from_db()
        self.assertEqual(self.beto.estado, Inscripcion.Estado.ACTIVA)  # no estaba en la lista: no se toca
        cajero = User.objects.create_user("caja", password="x")
        cajero.groups.add(Group.objects.get_or_create(name="Cajero")[0])
        self.client.force_login(cajero)
        r = self.client.post(reverse("cobranzas:ausentes"), {"insc": [self.beto.pk]})
        self.beto.refresh_from_db()
        self.assertEqual(self.beto.estado, Inscripcion.Estado.ACTIVA)


class RolesGimnasioTests(TestCase):
    """Los roles de módulos que el negocio no usa no se muestran; el instructor solo ve clases e ingreso."""

    def setUp(self):
        a = Ajustes.cargar()
        a.modulos_inactivos = ["mesas", "cocina", "delivery", "citas"]
        a.funciones_inactivas = ["menu"]
        a.save()
        self.admin = User.objects.create_superuser("jefe", password="x")

    def test_roles_ocultos_y_permisos_conservados(self):
        from core.models import PermisosRol
        from core.roles import roles_disponibles

        self.assertNotIn("Mozo", roles_disponibles())
        self.assertNotIn("Repartidor", roles_disponibles())
        self.client.force_login(self.admin)
        r = self.client.get(reverse("core:roles"))
        self.assertNotContains(r, ">Mozo<")
        self.assertNotContains(r, "Armar el menú del día")
        cajero = PermisosRol.objects.get(grupo__name="Cajero")
        self.assertIn("productos.menu", cajero.permisos)
        self.client.post(reverse("core:roles"), {"accion": "permisos", f"p_{cajero.grupo_id}": ["ventas.vender"]})
        cajero.refresh_from_db()
        self.assertIn("productos.menu", cajero.permisos)  # no se veía: se conserva
        self.assertNotIn("caja.usar", cajero.permisos)    # se veía y se desmarcó
        # si alguien activo ya tiene el rol, sigue apareciendo
        u = User.objects.create_user("mozo1", password="x")
        u.groups.add(Group.objects.get(name="Mozo"))
        self.assertIn("Mozo", roles_disponibles())

    def test_instructor(self):
        from core.models import PermisosRol

        g = Group.objects.create(name="Instructor")
        PermisosRol.objects.create(grupo=g, permisos=["cobranzas.ingreso"])
        a = Ajustes.cargar()
        a.funciones_inactivas = []
        a.modulos_inactivos = []
        a.save()
        u = User.objects.create_user("profe", password="x")
        u.groups.add(g)
        self.client.force_login(u)
        r = self.client.get(reverse("cobranzas:clases"))
        self.assertEqual(r.status_code, 200)
        self.assertNotContains(r, reverse("cobranzas:morosos"))
        self.assertContains(self.client.get("/"), reverse("cobranzas:clases"))


class CarneTests(TestCase):
    """El carné a la vista, «Mi carné» por enlace y la puerta que deja entrar sola al que está al día."""

    def setUp(self):
        a = Ajustes.cargar()
        a.modulos_inactivos, a.funciones_inactivas = [], []
        a.save()
        self.hoy = timezone.localdate()
        self.jefe = User.objects.create_user("jefe2", password="x")
        self.jefe.groups.add(Group.objects.get(name="Administración"))
        self.plan = Plan.objects.create(nombre="Mensual", precio=D("100"))
        self.cli = Cliente.objects.create(nombre="Ana Ruiz", telefono="987654321")
        self.ana = inscribir(self.cli, self.plan, self.jefe, inicio=self.hoy)
        self.client.force_login(self.jefe)

    def _pagar(self, insc):
        from caja.servicios import abrir

        from .servicios import cobrar

        abrir(self.jefe, D("0"))
        c = insc.cuotas.first()
        cobrar(insc.cliente, [c.pk], c.total, "EFE", self.jefe)

    def test_carne_visible_y_mi_carne(self):
        from .servicios import token_mi_carne

        r = self.client.get(reverse("cobranzas:cuenta", args=[self.cli.pk]))
        self.assertContains(r, "Enviar por WhatsApp")
        self.assertContains(r, "https://wa.me/51987654321")
        self.assertContains(r, reverse("mi_carne", args=[token_mi_carne(self.ana)]))
        self.assertContains(self.client.get(reverse("clientes:detalle", args=[self.cli.pk])), reverse("cobranzas:carne", args=[self.ana.pk]))
        self.assertContains(self.client.get(reverse("cobranzas:carne", args=[self.ana.pk])), "<svg")
        self.client.logout()
        url = reverse("mi_carne", args=[token_mi_carne(self.ana)])
        r = self.client.get(url)
        self.assertContains(r, "Ana Ruiz")
        self.assertContains(r, "<svg")
        self.assertNotContains(r, "987654321")
        self.assertEqual(self.client.get(url[:-3] + "xx/").status_code, 404)  # firma mal: no existe
        otro = f"{self.ana.pk + 1}-{token_mi_carne(self.ana).split('-', 1)[1]}"
        self.assertEqual(self.client.get(reverse("mi_carne", args=[otro])).status_code, 404)

    def test_escanear_al_dia_entra_solo(self):
        from .servicios import codigo_carne

        url = reverse("cobranzas:ingreso") + "?q=" + codigo_carne(self.ana)
        r = self.client.get(url)  # aún no paga: no entra solo, sale para decidir
        self.assertEqual(r.status_code, 200)
        self.assertFalse(self.ana.asistencias.exists())
        self._pagar(self.ana)
        r = self.client.get(url, follow=True)
        self.assertContains(r, "Bienvenido, Ana Ruiz")
        self.assertEqual(self.ana.asistencias.count(), 1)
        self.client.get(url)  # escanear de nuevo el mismo día no cuenta otra vez
        self.assertEqual(self.ana.asistencias.count(), 1)
        self.client.get(reverse("cobranzas:ingreso") + "?q=Ana")  # buscando por nombre no entra solo
        self.assertEqual(self.ana.asistencias.count(), 1)
