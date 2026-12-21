"""Lote 13, correcciones de la revisión QA (defectos medios y bajos): rastro en la bitácora, bloqueos y validaciones."""
import json
from datetime import time, timedelta
from decimal import Decimal

from django.contrib.auth.models import Group, User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from caja.servicios import abrir
from clientes.models import Cliente
from clientes.servicios import ClienteError, registrar_abono
from cobranzas.models import Config as CobranzasConfig, Cuota
from cobranzas.servicios import al_dia, inscribir, quitar_mora
from cobranzas.tests import Base as BaseCobranzas
from compras.servicios import anular_compra, registrar_compra
from compras.tests import Base as BaseCompras
from core.models import Ajustes, Bitacora
from facturacion.servicios import ComprobanteError, _revisar_cliente
from mesas.models import Mesa, Zona
from mesas.servicios import abrir_cuenta, agregar, anular_cuenta, enviar_cocina, quitar
from productos.models import MovimientoStock, Producto
from productos.servicios import asegurar_variante_unica, mover_stock
from reservas.models import Config as ReservasConfig
from reservas.servicios import ReservaError, pedir_en_linea

from .servicios import VentaInvalida, armar_lineas

D = Decimal


def usuario(nombre, grupo):
    u = User.objects.create_user(nombre, password="x-clave-123")
    u.groups.add(Group.objects.get(name=grupo))
    return u


class BitacoraTests(TestCase):
    def setUp(self):
        Ajustes.objects.update_or_create(pk=1, defaults={"modulos_inactivos": []})
        self.jefe = usuario("jefe", "Administración")

    def test_cambio_de_contrasena_queda_anotado(self):  # CO-02
        self.client.force_login(self.jefe)
        r = self.client.post(reverse("password_change"), {"old_password": "x-clave-123", "new_password1": "Otra-clave-987",
                                                          "new_password2": "Otra-clave-987"})
        self.assertEqual(r.status_code, 302)
        self.assertTrue(Bitacora.objects.filter(accion="usuario.contrasena", usuario=self.jefe).exists())


class MesaQuitadoTests(TestCase):
    def setUp(self):
        Ajustes.objects.update_or_create(pk=1, defaults={"modulos_inactivos": ["cocina"]})
        self.mozo, self.jefe = usuario("mozo", "Vendedor"), usuario("jefe", "Administración")
        self.mesa = Mesa.objects.create(zona=Zona.objects.create(nombre="Salón"), nombre="1")
        self.gas = asegurar_variante_unica(Producto.objects.create(nombre="Inca Kola", precio=D("4")))
        mover_stock(self.gas, 10, MovimientoStock.Tipo.INGRESO)

    def cuenta(self):
        c = abrir_cuenta(self.mozo, self.mesa, 2)
        agregar(c, [{"variante": self.gas.pk, "cantidad": 2}], self.mozo)
        enviar_cocina(c)
        return c

    def test_quitar_lo_enviado_va_a_la_bitacora(self):  # ME-01
        c = self.cuenta()
        quitar(c.items.get(), self.jefe, "se equivocó", puede_anular=True)
        b = Bitacora.objects.get(accion="mesa.quitado")
        self.assertIn("se equivocó", b.descripcion)
        self.gas.refresh_from_db()
        self.assertEqual(self.gas.stock, D("10"))  # no se preparó: el stock no cambia

    def test_quitar_lo_preparado_sale_del_stock(self):  # ME-02
        c = self.cuenta()
        c.items.update(listo_en=timezone.now())
        quitar(c.items.get(), self.jefe, "se cayó", puede_anular=True)
        self.gas.refresh_from_db()
        self.assertEqual(self.gas.stock, D("8"))
        self.assertTrue(MovimientoStock.objects.filter(variante=self.gas, tipo="SAL", cantidad=D("-2")).exists())

    def test_anular_cuenta_con_enviados_va_a_la_bitacora(self):  # ME-01
        c = self.cuenta()
        anular_cuenta(c, self.jefe, "se fueron", puede_anular=True)
        self.assertEqual(Bitacora.objects.filter(accion="mesa.quitado").count(), 1)


class ComprasTests(BaseCompras):
    def test_anular_compra_devuelve_el_costo(self):  # CP-01
        abrir(self.jefe, D("100"))
        c = registrar_compra(self.jefe, self.prov, self.items(cant="10", costo="6"), "BOL", pago="caja")
        self.arroz.refresh_from_db()
        self.assertEqual(self.arroz.costo, D("5"))  # promedio de 10 a 4 y 10 a 6
        anular_compra(c, self.jefe, "error de digitación")
        self.arroz.refresh_from_db()
        self.assertEqual((self.arroz.stock, self.arroz.costo), (D("10"), D("4")))


class CobranzasTests(BaseCobranzas):
    def test_quitar_mora_va_a_la_bitacora(self):  # CB-03
        inscribir(self.ana, self.gym, self.cajero, inicio=self.hoy - timedelta(days=10))
        cfg = CobranzasConfig.cargar()
        cfg.mora_activa, cfg.mora_monto, cfg.dias_gracia = True, D("5"), 3
        cfg.save()
        al_dia()
        quitar_mora(Cuota.objects.get(numero=1), self.jefe, "primera vez")
        b = Bitacora.objects.get(accion="cuota.mora")
        self.assertIn("S/ 5.00", b.descripcion)
        self.assertIn("primera vez", b.descripcion)


class ValidacionesTests(TestCase):
    def setUp(self):
        Ajustes.objects.update_or_create(pk=1, defaults={"modulos_inactivos": [], "metodos_pago": ["EFE", "YAP"]})
        self.jefe = usuario("jefe", "Administración")

    def test_dni_incompleto_en_boleta(self):  # FA-03
        for doc in ("4512367", "4512367890"):
            with self.assertRaisesMessage(ComprobanteError, "8 dígitos"):
                _revisar_cliente({"tipo": "B", "doc": doc, "nombre": "Ana", "direccion": ""})
        _revisar_cliente({"tipo": "B", "doc": "45123678", "nombre": "Ana", "direccion": ""})
        _revisar_cliente({"tipo": "B", "doc": "001234567", "nombre": "Ana", "direccion": ""})  # carné de extranjería

    def test_abono_con_metodo_que_no_se_acepta(self):  # CL-03
        abrir(self.jefe, D("50"))
        ana = Cliente.objects.create(nombre="Ana")
        for metodo in ("TAR", "CRE", "SAL"):
            with self.assertRaisesMessage(ClienteError, "Método de pago no válido"):
                registrar_abono(ana, D("10"), metodo, self.jefe)
        try:  # Yape sí se acepta (aquí falla solo porque Ana no debe nada)
            registrar_abono(ana, D("10"), "YAP", self.jefe)
        except ClienteError as e:
            self.assertNotIn("Método", str(e))

    def test_montos_absurdos(self):  # VE-05
        v = asegurar_variante_unica(Producto.objects.create(nombre="Polo", precio=D("10")))
        with self.assertRaises(VentaInvalida):
            armar_lineas([{"variante": v.pk, "cantidad": "99999999"}], self.jefe)

    def test_reservas_por_internet_en_horario(self):  # RS-01
        manana = timezone.localdate() + timedelta(days=1)
        with self.assertRaisesMessage(ReservaError, "de 12:00 a 22:00"):
            pedir_en_linea(manana, time(3, 0), 2, "Ana", "987654321")
        cfg = ReservasConfig.cargar()
        cfg.desde = time(7, 0)
        cfg.save()
        self.assertEqual(pedir_en_linea(manana, time(8, 0), 2, "Ana", "987654321").nombre, "Ana")


class PermisosTests(TestCase):
    def setUp(self):
        Ajustes.objects.update_or_create(pk=1, defaults={"modulos_inactivos": [], "imprimir_auto": True})
        self.vendedor = usuario("vendedor", "Vendedor")
        self.mozo = usuario("mozo", "Mozo")

    def test_por_hacer_pide_ver_ventas(self):  # VE-04
        self.client.force_login(self.vendedor)
        self.assertEqual(self.client.get(reverse("ventas:por_hacer")).status_code, 403)

    def test_no_se_imprime_lo_que_uno_no_puede_ver(self):  # IM-01
        self.client.force_login(self.mozo)
        r = self.client.post(reverse("impresion:enviar"), json.dumps({"url": reverse("caja:imprimir", args=[1])}),
                             content_type="application/json")
        self.assertEqual(r.status_code, 403)
