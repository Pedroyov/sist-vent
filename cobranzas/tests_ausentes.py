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
        # encontrado en la revisión masiva: en «Entraron hoy» el nombre llevaba a la cuenta, que el instructor no puede ver
        from .servicios import registrar_ingreso

        insc = inscribir(Cliente.objects.create(nombre="Gabo"), Plan.objects.create(nombre="Libre", precio=D("0")), self.admin)
        registrar_ingreso(insc, self.admin, True)
        r = self.client.get(reverse("cobranzas:ingreso"))
        self.assertContains(r, "Gabo")
        self.assertNotContains(r, reverse("cobranzas:cuenta", args=[insc.cliente_id]))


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


class PromocionTests(TestCase):
    """Promoción para nuevos: primer mes 50% o gratis, con fechas; los que vuelven no la tienen."""

    def setUp(self):
        a = Ajustes.cargar()
        a.modulos_inactivos, a.funciones_inactivas = [], []
        a.save()
        self.hoy = timezone.localdate()
        self.jefe = User.objects.create_superuser("jefe3", password="x")
        self.plan = Plan.objects.create(nombre="Mensual", precio=D("100"), promo_pct=50, promo_meses=2,
                                        promo_desde=self.hoy - timedelta(days=5), promo_hasta=self.hoy + timedelta(days=5))

    def test_primeras_cuotas_con_descuento_y_luego_precio_normal(self):
        from .servicios import adelantar, cambiar_precio

        ana = inscribir(Cliente.objects.create(nombre="Ana"), self.plan, self.jefe, inicio=self.hoy)
        adelantar(ana, 3)
        montos = list(ana.cuotas.order_by("numero").values_list("monto", flat=True))
        self.assertEqual(montos[:4], [D("50.00"), D("50.00"), D("100"), D("100")])
        self.assertEqual(ana.cuotas.get(numero=1).nota, "Promoción 50%")
        cambiar_precio(ana, D("80"))  # con precio especial, la promoción se calcula sobre el nuevo precio
        self.assertEqual(list(ana.cuotas.order_by("numero").values_list("monto", flat=True))[:3], [D("40.00"), D("40.00"), D("80.00")])

    def test_gratis_entra_sin_pagar(self):
        from .servicios import estado_ingreso

        self.plan.promo_pct, self.plan.promo_meses = 100, 1
        self.plan.save()
        beto = inscribir(Cliente.objects.create(nombre="Beto"), self.plan, self.jefe, inicio=self.hoy)
        self.assertEqual(beto.cuotas.get(numero=1).monto, D("0.00"))
        self.assertTrue(estado_ingreso(beto)["puede"])

    def test_fuera_de_fecha_y_los_que_vuelven_no(self):
        cli = Cliente.objects.create(nombre="Caro")
        primera = inscribir(cli, self.plan, self.jefe, inicio=self.hoy)
        dar = __import__("cobranzas.servicios", fromlist=["dar_baja"]).dar_baja
        dar(primera, self.jefe, "x")
        otra = inscribir(cli, self.plan, self.jefe, inicio=self.hoy)  # ya estuvo en este plan: sin promoción
        self.assertEqual((otra.promo_pct, otra.cuotas.get(numero=1).monto), (0, D("100")))
        self.plan.promo_hasta = self.hoy - timedelta(days=1)
        self.plan.save()
        dani = inscribir(Cliente.objects.create(nombre="Dani"), self.plan, self.jefe, inicio=self.hoy)
        self.assertEqual(dani.cuotas.get(numero=1).monto, D("100"))

    def test_quien_fue_socio_de_otro_plan_no_es_nuevo(self):
        """Encontrado en la revisión masiva: cambiar de plan daba la promoción. Nuevo = nunca fue socio; el segundo hijo sí."""
        otro = Plan.objects.create(nombre="Mañanas", precio=D("60"))
        papa = Cliente.objects.create(nombre="Eva")
        inscribir(papa, otro, self.jefe, inicio=self.hoy, alumno="Hijo uno")
        self.assertEqual(inscribir(papa, self.plan, self.jefe, inicio=self.hoy, alumno="Hijo uno").promo_pct, 0)
        self.assertEqual(inscribir(papa, self.plan, self.jefe, inicio=self.hoy, alumno="Hijo dos").promo_pct, 50)
        socia = Cliente.objects.create(nombre="Flor")
        inscribir(socia, otro, self.jefe, inicio=self.hoy)
        self.assertEqual(inscribir(socia, self.plan, self.jefe, inicio=self.hoy).promo_pct, 0)

    def test_pantallas(self):
        self.client.force_login(self.jefe)
        r = self.client.get(reverse("cobranzas:planes"))
        self.assertContains(r, "Primeras 2 cuotas 50%")
        r = self.client.post(reverse("cobranzas:plan_editar", args=[self.plan.pk]), {
            "nombre": "Mensual", "precio": "100", "frecuencia": "MEN", "num_cuotas": "0", "matricula": "0", "descripcion": "",
            "promo_pct": "100", "promo_meses": "1", "promo_desde": "", "promo_hasta": "", "activo": "on", "orden": "0"})
        self.assertEqual(r.status_code, 302)
        self.plan.refresh_from_db()
        self.assertEqual((self.plan.promo_pct, self.plan.promo_texto), (100, "Primera cuota gratis"))
        self.assertContains(self.client.get(reverse("cobranzas:inscribir")), "Primera cuota gratis para socios nuevos")


class ReciboWhatsappTests(TestCase):
    def test_recibo_por_whatsapp(self):
        from caja.servicios import abrir

        from .servicios import cobrar

        a = Ajustes.cargar()
        a.modulos_inactivos = []
        a.save()
        jefe = User.objects.create_superuser("jefe4", password="x")
        plan = Plan.objects.create(nombre="Mensual", precio=D("100"))
        cli = Cliente.objects.create(nombre="Eva Paz", telefono="987111222")
        insc = inscribir(cli, plan, jefe)
        abrir(jefe, D("0"))
        p = cobrar(cli, [insc.cuotas.first().pk], D("100"), "YAP", jefe)
        self.client.force_login(jefe)
        r = self.client.get(reverse("cobranzas:cuenta", args=[cli.pk]) + f"?recibo={p.pk}")
        self.assertContains(r, "https://wa.me/51987111222?text=")
        self.assertContains(r, "Recibo%20" + p.numero)
        self.assertContains(r, "S/%20100.00")
        self.assertContains(r, "Enviar por WhatsApp")


class AntiguosTests(TestCase):
    def test_ordenar_por_antiguedad_cuotas_y_pagado(self):
        from caja.servicios import abrir

        from .servicios import cobrar
        from .views import antiguedad

        a = Ajustes.cargar()
        a.modulos_inactivos = []
        a.save()
        hoy = timezone.localdate()
        jefe = User.objects.create_superuser("jefe5", password="x")
        plan = Plan.objects.create(nombre="Mensual", precio=D("100"))
        vieja = inscribir(Cliente.objects.create(nombre="Zoila Antigua"), plan, jefe, inicio=sumar_meses(hoy, -14, hoy.day))
        nueva = inscribir(Cliente.objects.create(nombre="Ana Nueva"), plan, jefe, inicio=hoy - timedelta(days=3))
        abrir(jefe, D("0"))
        for q in vieja.cuotas.order_by("numero")[:5]:
            cobrar(vieja.cliente, [q.pk], q.total, "EFE", jefe)
        self.assertEqual(antiguedad(sumar_meses(hoy, -14, hoy.day), hoy), "1 año y 2 meses")
        self.assertEqual(antiguedad(hoy - timedelta(days=3), hoy), "3 días")
        self.client.force_login(jefe)
        r = self.client.get(reverse("cobranzas:inscritos") + "?orden=antiguos")
        self.assertEqual([i.pk for i in r.context["pagina"].object_list], [vieja.pk, nueva.pk])
        self.assertContains(r, "1 año y 2 meses")
        r = self.client.get(reverse("cobranzas:inscritos") + "?orden=pagado")
        i = r.context["pagina"].object_list[0]
        self.assertEqual((i.pk, i.meses_pagados, i.total_pagado), (vieja.pk, 5, D("500")))
        self.assertEqual(self.client.get(reverse("cobranzas:inscritos") + "?orden=meses&excel=1").status_code, 200)
        r = self.client.get(reverse("cobranzas:inscritos"))  # por nombre: Ana primero
        self.assertEqual(r.context["pagina"].object_list[0].pk, nueva.pk)


class PaseDiarioTests(TestCase):
    """El pase diario vendido (en Vender o desde Ingreso) entra a «Entraron hoy» como visitante; anulado, sale."""

    def setUp(self):
        from caja.servicios import abrir
        from productos.models import Producto
        from productos.servicios import asegurar_variante_unica

        a = Ajustes.cargar()
        a.modulos_inactivos, a.funciones_inactivas = [], []
        a.save()
        self.jefe = User.objects.create_superuser("jefe6", password="x")
        abrir(self.jefe, D("0"))
        self.v = asegurar_variante_unica(Producto.objects.create(nombre="Pase diario", precio=D("15"), maneja_stock=False, tipo="S",
                                                                 unidad="SRV", da_ingreso=True))

    def test_vender_pase_registra_visitante_y_anular_lo_quita(self):
        from ventas.servicios import anular_venta, registrar_venta

        from .models import Asistencia

        venta = registrar_venta(self.jefe, [{"variante": self.v.pk, "cantidad": "2"}], [{"metodo": "EFE", "monto": "30"}],
                                cliente_nombre="Carlos Vera")
        self.assertEqual(sorted(Asistencia.objects.values_list("nombre", flat=True)), ["Carlos Vera", "Carlos Vera (+1)"])
        self.client.force_login(self.jefe)
        r = self.client.get(reverse("cobranzas:ingreso"))
        self.assertContains(r, "Visitante · pase diario")
        self.assertContains(r, "Cobrar pase")
        self.assertContains(r, '<strong id="n-hoy">2</strong>')
        anular_venta(venta, self.jefe, "error")
        self.assertFalse(Asistencia.objects.exists())

    def test_desde_ingreso_abre_vender_con_el_nombre(self):
        self.client.force_login(self.jefe)
        r = self.client.get(reverse("ventas:pos") + f"?agregar={self.v.pk}&pase=1&nombre=Ana%20Paz")
        self.assertContains(r, 'var pase = "Ana Paz";')
        self.assertContains(self.client.get(reverse("ventas:pos")), "var pase = null;")

    def test_sin_control_de_ingreso_no_cuenta_ni_se_ve_el_campo(self):
        from ventas.servicios import registrar_venta

        from .models import Asistencia

        a = Ajustes.cargar()
        a.funciones_inactivas = ["ingreso"]
        a.save()
        registrar_venta(self.jefe, [{"variante": self.v.pk, "cantidad": "1"}], [{"metodo": "EFE", "monto": "15"}])
        self.assertFalse(Asistencia.objects.exists())


class AlDiaLivianoTests(TestCase):
    """Revisión de memoria y velocidad (26/12): al_dia() corría generar() para cada socio en cada visita aunque no le
    tocara cuota (2 consultas por socio: ~210 en la puerta con 100 socios). Ahora solo a quien le toca."""

    def test_no_consulta_por_socio_si_no_toca_cuota(self):
        from .models import Cuota
        from .servicios import al_dia

        jefe = User.objects.create_user("jefe_ad", password="x-clave-123")
        plan = Plan.objects.create(nombre="Mensual", precio=D("80"))
        hoy = timezone.localdate()
        for k in range(30):
            inscribir(Cliente.objects.create(nombre=f"Socio {k}"), plan, jefe, inicio=hoy - timedelta(days=k))
        al_dia()
        cuotas = Cuota.objects.count()
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        with CaptureQueriesContext(connection) as q:  # config, socios pendientes, pases con vigencia y mora: no depende de cuántos socios
            al_dia()
        self.assertLessEqual(len(q.captured_queries), 4)
        self.assertEqual(Cuota.objects.count(), cuotas)
        # cuando sí toca (pasa un mes), se crea la cuota siguiente como antes
        al_dia(hoy + timedelta(days=31))
        self.assertEqual(Cuota.objects.count(), cuotas + 30)
