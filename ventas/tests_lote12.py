"""Lote 12, correcciones de la revisión QA: lo que mueve dinero sin autorización ni rastro."""
from datetime import date
from decimal import Decimal

from django.contrib.auth.models import Group, User
from django.test import TestCase
from django.urls import reverse

from caja.models import MovimientoCaja, PuntoCaja, SesionCaja
from caja.servicios import CajaError, abrir, movimiento
from clientes.models import Cliente
from clientes.saldo import saldo_a_favor
from clientes.servicios import registrar_abono
from core.models import Ajustes, Bitacora

from .devoluciones import devolver
from .servicios import VentaInvalida, anular_venta, registrar_venta
from .tests_devoluciones import Base

D = Decimal


class DineroDelFiadoTests(Base):
    def setUp(self):
        super().setUp()
        self.ana = Cliente.objects.create(nombre="Ana", tipo_documento="DNI", numero_documento="45123678", limite_credito=D("500"))

    def fiar(self, monto="80"):
        return self.vender(pagos=[{"metodo": "CRE", "monto": monto}], cliente_id=self.ana.pk, puede_fiar=True)

    def test_devolucion_de_fiado_baja_la_deuda_no_saca_efectivo(self):  # VE-01
        v = self.fiar()
        abrir(self.jefe, D("100"))
        d = devolver(v, [{"item": self.item(v, self.polo), "cantidad": "2"}, {"item": self.item(v, self.gorra), "cantidad": "1"}],
                     "CAJ", self.jefe, "no le gustó")
        self.assertIsNone(d.movimiento)  # no salió efectivo
        self.assertEqual(Cliente.objects.get(pk=self.ana.pk).saldo, D("0"))

    def test_devolucion_de_fiado_ya_pagado_en_parte(self):  # VE-01: lo pendiente a la deuda, lo pagado en efectivo
        v = self.fiar()
        registrar_abono(self.ana, D("50"), "EFE", self.jefe)
        abrir(self.jefe, D("100"))
        d = devolver(v, [{"item": self.item(v, self.polo), "cantidad": "2"}, {"item": self.item(v, self.gorra), "cantidad": "1"}],
                     "CAJ", self.jefe, "no le gustó")
        self.assertEqual((d.abono.monto, d.movimiento.monto), (D("30"), D("50")))
        self.assertEqual(Cliente.objects.get(pk=self.ana.pk).saldo, D("0"))

    def test_anular_fiado_abonado_deja_saldo_a_favor(self):  # VE-02
        v = self.fiar()
        registrar_abono(self.ana, D("50"), "EFE", self.jefe)
        v = anular_venta(v, self.jefe, "error")
        self.assertEqual(v.a_saldo, D("50"))
        self.assertEqual((Cliente.objects.get(pk=self.ana.pk).saldo, saldo_a_favor(self.ana)), (D("0"), D("50")))

    def test_fiar_solo_con_nombre_no(self):  # CL-01
        with self.assertRaisesMessage(VentaInvalida, "elige al cliente de la lista"):
            self.vender(pagos=[{"metodo": "CRE", "monto": "80"}], cliente_nombre="Ana", puede_fiar=True)
        v = self.vender(pagos=[{"metodo": "CRE", "monto": "80"}], cliente_nombre="Ana", cliente_documento="45123678", puede_fiar=True)
        self.assertEqual(v.cliente, self.ana)

    def test_limite_general(self):  # CL-02
        sin_limite = Cliente.objects.create(nombre="Beto", tipo_documento="DNI", numero_documento="45123679")
        self.assertEqual(sin_limite.limite, D("100"))  # el general
        with self.assertRaisesMessage(VentaInvalida, "su límite es S/ 100.00"):
            registrar_venta(self.cajero, [{"variante": self.polo.pk, "cantidad": "4"}], [{"metodo": "CRE", "monto": "120"}],
                            cliente_id=sin_limite.pk, puede_fiar=True)
        Ajustes.objects.filter(pk=1).update(limite_fiado=0)  # 0 = sin límite general
        registrar_venta(self.cajero, [{"variante": self.polo.pk, "cantidad": "4"}], [{"metodo": "CRE", "monto": "120"}],
                        cliente_id=sin_limite.pk, puede_fiar=True)


class ControlDeCajaTests(TestCase):
    def setUp(self):
        Ajustes.objects.update_or_create(pk=1, defaults={"modulos_inactivos": [], "cierre_ciego": True})
        self.a = User.objects.create_user("ana", password="x-clave-123")
        self.a.groups.add(Group.objects.get(name="Cajero"))
        self.b = User.objects.create_user("beto", password="x-clave-123")
        self.b.groups.add(Group.objects.get(name="Cajero"))

    def test_un_cajon_un_turno(self):  # CA-01
        caja1 = PuntoCaja.objects.create(nombre="Caja 1")
        PuntoCaja.objects.create(nombre="Caja 2")
        abrir(self.a, D("100"), punto=caja1)
        with self.assertRaisesMessage(CajaError, "Caja 1 la tiene abierta ana"):
            abrir(self.b, D("50"), punto=caja1)

    def test_no_sale_mas_de_lo_que_hay(self):  # CA-02
        s = abrir(self.a, D("100"))
        with self.assertRaisesMessage(CajaError, "no hay S/ 500.00"):  # cierre ciego: sin decir cuánto hay
            movimiento(s, MovimientoCaja.Tipo.EGRESO, D("500"), "retiro", self.a, MovimientoCaja.Categoria.RETIRO)
        movimiento(s, MovimientoCaja.Tipo.EGRESO, D("100"), "retiro", self.a, MovimientoCaja.Categoria.RETIRO)

    def test_cierre_ciego_sin_totales_en_ventas(self):  # CA-03
        from productos.models import Producto
        from productos.servicios import asegurar_variante_unica

        v = asegurar_variante_unica(Producto.objects.create(nombre="Gaseosa", precio=D("3"), maneja_stock=False))
        abrir(self.a, D("100"))
        registrar_venta(self.a, [{"variante": v.pk, "cantidad": "5"}], [{"metodo": "EFE", "monto": "15"}])
        self.client.force_login(self.a)
        r = self.client.get(reverse("ventas:lista"))
        self.assertNotContains(r, "Vendido")
        self.assertEqual(self.client.get(reverse("ventas:lista"), {"excel": "1"}).status_code, 403)
        SesionCaja.objects.filter(usuario=self.a).update(estado=SesionCaja.Estado.CERRADA)  # con su caja cerrada ve los totales
        self.assertContains(self.client.get(reverse("ventas:lista")), "Vendido")


class SueldoDeQuienSeVaTests(TestCase):  # PE-01
    def test_sueldo_hasta_el_cese(self):
        from personal.models import Persona
        from personal.pagos import cuentas

        Ajustes.objects.update_or_create(pk=1, defaults={"modulos_inactivos": ["citas"], "funciones_inactivas": []})
        p = Persona.objects.create(nombre="Luis", sueldo=D("1200"), sueldo_cada="MES", activo=False, cese=date(2026, 11, 15))
        fila = next(f for f in cuentas(date(2026, 11, 1), date(2026, 11, 30))["filas"] if f["persona"] == p)
        self.assertEqual(fila["sueldo"], D("600.00"))
        jefe = User.objects.create_user("jefe", password="x-clave-123")
        jefe.groups.add(Group.objects.get(name="Administración"))
        self.client.force_login(jefe)
        otra = Persona.objects.create(nombre="Rosa", sueldo=D("900"))
        r = self.client.post(reverse("personal:persona", args=[otra.pk]), {"nombre": "Rosa", "color": "#0d6efd", "orden": "0", "sueldo": "900",
                                                                           "sueldo_cada": "MES", "comision": "0"})  # sin «activo»: se desactiva
        self.assertEqual(r.status_code, 302, r.context and r.context["form"].errors)
        otra.refresh_from_db()
        self.assertFalse(otra.activo)
        self.assertIsNotNone(otra.cese)  # su último día: hoy


class PrecioDeInscripcionTests(TestCase):  # CB-01
    def test_precio_especial_necesita_permiso(self):
        from cobranzas.models import Inscripcion, Plan

        Ajustes.objects.update_or_create(pk=1, defaults={"modulos_inactivos": []})
        cajero = User.objects.create_user("cajero", password="x-clave-123")
        cajero.groups.add(Group.objects.get(name="Cajero"))
        abrir(cajero, D("0"))
        plan = Plan.objects.create(nombre="Gimnasio", precio=D("90"))
        datos = {"nombre": "Pedro", "documento": "41239876", "plan": plan.pk, "inicio": date.today().isoformat(), "precio": "1"}
        self.client.force_login(cajero)
        r = self.client.post(reverse("cobranzas:inscribir"), datos)
        self.assertContains(r, "Un precio especial lo pone quien tiene permiso")
        self.assertFalse(Inscripcion.objects.exists())
        jefe = User.objects.create_user("jefe", password="x-clave-123")
        jefe.groups.add(Group.objects.get(name="Administración"))
        self.client.force_login(jefe)
        self.client.post(reverse("cobranzas:inscribir"), datos)
        self.assertEqual(Inscripcion.objects.get().precio, D("1"))
        self.assertTrue(Bitacora.objects.filter(accion="cobranza.precio_especial").exists())


class AdministracionTests(TestCase):  # CO-01, CO-02
    def setUp(self):
        Ajustes.objects.update_or_create(pk=1, defaults={"modulos_inactivos": []})
        self.jefe = User.objects.create_user("jefe", password="x-clave-larga-123", email="jefe@ejemplo.pe")
        self.jefe.groups.add(Group.objects.get(name="Administración"))
        self.client.force_login(self.jefe)

    def test_clave_de_10_al_crear_o_subir_a_administracion(self):
        datos = {"username": "nuevo", "first_name": "A", "last_name": "B", "is_active": "on", "rol": ["Administración"],
                 "password1": "Qw7!kd9z", "password2": "Qw7!kd9z"}
        self.assertContains(self.client.post(reverse("core:usuario_nuevo"), datos), "al menos 10 caracteres")
        caj = User.objects.create_user("caj", password="x-clave-123")
        caj.groups.add(Group.objects.get(name="Cajero"))
        r = self.client.post(reverse("core:usuario_editar", args=[caj.pk]), {**datos, "username": "caj", "password1": "", "password2": ""})
        self.assertContains(r, "ponle una contraseña nueva")
        self.assertFalse(caj.groups.filter(name="Administración").exists())

    def test_codigo_por_correo_sin_correo_no_entra(self):
        otro = User.objects.create_user("otro", password="x-clave-larga-456")
        otro.groups.add(Group.objects.get(name="Administración"))
        Ajustes.objects.filter(pk=1).update(codigo_ingreso=Ajustes.SegundoPaso.CORREO)
        self.client.logout()
        r = self.client.post(reverse("login"), {"username": "otro", "password": "x-clave-larga-456"})
        self.assertRedirects(r, reverse("login"), fetch_redirect_response=False)
        self.assertNotIn("_auth_user_id", self.client.session)
