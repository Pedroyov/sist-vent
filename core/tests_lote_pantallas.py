"""Menú (Productos / Inventario / Precios), adicionales en bloque, promo en la mesa, «¿Quién lo atendió?» en servicios
directos, pago por entrega al repartidor e ingresos de socios por hora."""
import json
from decimal import Decimal

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.models import Ajustes
from productos.models import GrupoOpciones, Opcion, Producto, Promocion
from productos.servicios import asegurar_variante_unica

D = Decimal


class Base(TestCase):
    def setUp(self):
        Ajustes.objects.update_or_create(pk=1, defaults={"funciones_inactivas": [], "modulos_inactivos": [], "vender_sin_caja": True})
        self.jefe = User.objects.create_user("jefe", password="x-clave-123", is_superuser=True, first_name="Jefa")
        self.client.force_login(self.jefe)


class MenuYPreciosTests(Base):
    def test_menu_inventario_y_precios(self):
        r = self.client.get(reverse("productos:lista"))
        html = r.content.decode()
        self.assertIn(">Inventario <", html)
        self.assertIn(reverse("productos:cambiar_precios"), html)
        r = self.client.get(reverse("productos:promociones"))
        self.assertContains(r, "nav-tabs")  # pestañas de Precios
        Ajustes.objects.filter(pk=1).update(funciones_inactivas=["promociones", "precios"])
        self.assertNotContains(self.client.get(reverse("productos:cambiar_precios")), "nav-tabs")

    def test_adicionales_en_bloque_y_deshacer(self):
        g = GrupoOpciones.objects.create(nombre="Adicionales")
        queso = Opcion.objects.create(grupo=g, nombre="Extra queso", precio=D("2.00"))
        tocino = Opcion.objects.create(grupo=g, nombre="Tocino", precio=D("3.00"))
        gratis = Opcion.objects.create(grupo=g, nombre="Sin cebolla", precio=D("0"))
        url = reverse("productos:cambiar_precios")
        r = self.client.get(url, {"de": "ad", "modo": "MON", "valor": "0.50"})
        self.assertEqual({f["nombre"] for f in r.context["filas"]}, {"Extra queso", "Tocino"})
        self.assertNotIn("MAR", [m[0] for m in r.context["modos"]])  # sin costo: no hay margen
        r = self.client.post(url, {"de": "ad", "modo": "MON", "valor": "0.50", "sel": [f"o{queso.pk}"]})
        self.assertRedirects(r, url + "?de=ad", fetch_redirect_response=False)
        queso.refresh_from_db(); tocino.refresh_from_db(); gratis.refresh_from_db()
        self.assertEqual((queso.precio, tocino.precio, gratis.precio), (D("2.50"), D("3.00"), D("0")))
        from productos.models import CambioPrecios

        c = CambioPrecios.objects.get()
        self.assertIn("adicionales", c.descripcion)
        self.client.post(reverse("productos:deshacer_precios", args=[c.pk]))
        queso.refresh_from_db()
        self.assertEqual(queso.precio, D("2.00"))


class PantallasTests(Base):
    def test_promo_visible_en_la_mesa(self):
        from mesas.models import Mesa, Zona
        from mesas.servicios import abrir_cuenta, agregar

        chicha = asegurar_variante_unica(Producto.objects.create(nombre="Chicha", precio=D("6"), maneja_stock=False))
        p = Promocion.objects.create(nombre="2×1 chicha", tipo="NXM", lleva=2, paga=1)
        p.productos.add(chicha.producto)
        c = abrir_cuenta(self.jefe, Mesa.objects.create(zona=Zona.objects.create(nombre="Salón"), nombre="1"), 2)
        agregar(c, [{"variante": chicha.pk, "cantidad": 2}], self.jefe)
        r = self.client.get(reverse("mesas:cuenta", args=[c.pk]))
        self.assertEqual((r.context["promo"]["rebaja"], r.context["promo"]["total"]), (D("6.00"), D("6.00")))
        self.assertContains(r, "2×1 chicha")
        Ajustes.objects.filter(pk=1).update(funciones_inactivas=["promociones"])
        self.assertIsNone(self.client.get(reverse("mesas:cuenta", args=[c.pk])).context["promo"])

    def test_quien_atendio_en_servicio_directo(self):
        from personal.models import Persona
        from ventas.models import Venta

        Ajustes.objects.filter(pk=1).update(funciones_inactivas=["atendio"])
        carla = Persona.objects.create(nombre="Carla", atiende_citas=True)
        Persona.objects.create(nombre="Cajero sin citas", atiende_citas=False)
        corte = asegurar_variante_unica(Producto.objects.create(nombre="Corte", precio=D("20"), tipo="S", maneja_stock=False))
        champu = asegurar_variante_unica(Producto.objects.create(nombre="Champú", precio=D("15"), maneja_stock=False))
        r = self.client.get(reverse("ventas:pos"))
        self.assertTrue(r.context["atendio_servicio"])
        self.assertEqual([p.nombre for p in r.context["personas_atienden"]], ["Carla"])
        self.assertContains(r, 'id="fila-atendio"')

        def vender(var, token):
            cuerpo = {"token": token, "atendio": carla.pk, "items": [{"variante": var.pk, "cantidad": "1"}],
                      "pagos": [{"metodo": "EFE", "monto": "20"}]}
            self.assertEqual(self.client.post(reverse("ventas:registrar"), json.dumps(cuerpo), content_type="application/json").status_code, 200)
            return Venta.objects.order_by("-id").first()

        self.assertEqual(vender(corte, "t1").atendio_persona, carla)
        self.assertIsNone(vender(champu, "t2").atendio_persona)  # solo producto: no se pregunta


class RepartidorTests(Base):
    def test_pago_por_entrega(self):
        from mesas.models import Cuenta
        from personal.models import Persona
        from personal.pagos import cuentas

        luis = Persona.objects.create(nombre="Luis", reparte=True, pago_entrega=D("3.50"))
        ana = Persona.objects.create(nombre="Ana", reparte=True, sueldo=D("900"), pago_entrega=D("1.00"))
        ahora = timezone.now()
        for p, n in ((luis, 4), (ana, 2)):
            for _ in range(n):
                Cuenta.objects.create(tipo=Cuenta.Tipo.DELIVERY, mozo=self.jefe, estado_envio=Cuenta.Envio.ENTREGADO, repartidor_persona=p,
                                      entregado_en=ahora)
        Cuenta.objects.create(tipo=Cuenta.Tipo.DELIVERY, mozo=self.jefe, estado_envio=Cuenta.Envio.NO_ENTREGADO, repartidor_persona=luis,
                              entregado_en=ahora)
        hoy = timezone.localdate()
        filas = {f["persona"].nombre: f for f in cuentas(hoy, hoy)["filas"]}
        self.assertEqual((filas["Luis"]["entregas"], filas["Luis"]["por_entregas"], filas["Luis"]["sueldo"]), (4, D("14.00"), D("0")))
        self.assertEqual(filas["Ana"]["por_entregas"], D("2.00"))
        self.assertEqual(filas["Ana"]["toca"], filas["Ana"]["sueldo"] + D("2.00"))
        r = self.client.get(reverse("personal:pagos"), {"desde": hoy.isoformat(), "hasta": hoy.isoformat()})
        self.assertContains(r, "4 entregas")
        r = self.client.get(reverse("personal:persona", args=[luis.pk]))
        self.assertContains(r, 'name="pago_entrega"')


class GimnasioTests(Base):
    def test_ingresos_por_hora(self):
        from cobranzas.models import Asistencia, Plan
        from clientes.models import Cliente
        from reportes import servicios as s

        plan = Plan.objects.create(nombre="Mensual", precio=D("80"))
        from cobranzas.servicios import inscribir

        ins = inscribir(Cliente.objects.create(nombre="Rosa"), plan, self.jefe, inicio=timezone.localdate())
        base = timezone.localtime().replace(hour=7, minute=10)
        for h, n in ((7, 3), (9, 1)):
            for _ in range(n):
                Asistencia.objects.create(inscripcion=ins, usuario=self.jefe, fecha=base.replace(hour=h))
        hoy = timezone.localdate()
        filas = s.ingresos_por_hora(hoy, hoy)
        self.assertEqual([(f["etiqueta"], f["n"]) for f in filas], [("07:00", 3), ("08:00", 0), ("09:00", 1)])
        r = self.client.get(reverse("reportes:seccion", args=["tiempo"]), {"p": "hoy"})
        self.assertContains(r, "Ingresos de socios por hora")
