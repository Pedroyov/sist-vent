from datetime import timedelta
from decimal import Decimal

from django.contrib.auth.models import Group, User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from caja.servicios import abrir, calcular, cerrar
from core.models import Ajustes
from productos.models import MovimientoStock, Producto, Variante
from productos.servicios import asegurar_variante_unica, mover_stock
from ventas.conciliacion import de_donde, operaciones
from ventas.models import MetodoPago, Venta
from ventas.servicios import VentaInvalida, anular_venta, registrar_venta

from .models import Encargo
from .servicios import (EncargoError, anular_adelanto, cambiar_estado, cancelar, cobrar_adelanto, conteos, entregar, guardar, lista,
                        mensaje_listo)

D = Decimal


class Base(TestCase):
    def setUp(self):
        a = Ajustes.cargar()
        a.modulos_inactivos = []
        a.save()
        self.hoy = timezone.localdate()
        self.cajero = User.objects.create_user("cajero", password="x-clave-123", first_name="Caja")
        self.cajero.groups.add(Group.objects.get(name="Cajero"))
        self.vendedor = User.objects.create_user("vendedor", password="x-clave-123")
        self.vendedor.groups.add(Group.objects.get(name="Vendedor"))
        self.caja = abrir(self.cajero, D("50"))
        self.torta = Producto.objects.create(nombre="Torta de chocolate", precio=D("80"), maneja_stock=True)
        self.vt = asegurar_variante_unica(self.torta)
        mover_stock(self.vt, 5, MovimientoStock.Tipo.INGRESO)
        self.arreglo = Producto.objects.create(nombre="Basta de pantalón", precio=D("15"), tipo="S", maneja_stock=False)
        self.va = asegurar_variante_unica(self.arreglo)

    def pedido(self, items=None, **datos):
        d = {"nombre": "Ana Torres", "telefono": "987654321", "fecha_entrega": self.hoy + timedelta(days=2), **datos}
        return guardar(d, items if items is not None else [{"variante": self.vt.pk, "cantidad": "1", "precio": "90", "detalle": "Feliz cumple Ana"}], self.cajero)


class PedidoTests(Base):
    def test_numeracion_y_total_con_precio_acordado(self):
        p1, p2 = self.pedido(), self.pedido()
        self.assertEqual((p1.numero_str, p2.numero_str), ("PE-00001", "PE-00002"))
        self.assertEqual(p1.total, D("90"))
        os = guardar({"nombre": "Luis", "fecha_entrega": self.hoy, "equipo": "Pantalón azul"}, [{"variante": self.va.pk, "cantidad": "2"}],
                     self.cajero, tipo=Encargo.Tipo.SERVICIO)
        self.assertEqual((os.numero_str, os.total), ("OS-00001", D("30")))  # sin precio: el del catálogo

    def test_validaciones(self):
        with self.assertRaisesMessage(EncargoError, "al menos un producto"):
            self.pedido(items=[])
        with self.assertRaisesMessage(EncargoError, "ya pasó"):
            self.pedido(fecha_entrega=self.hoy - timedelta(days=1))
        with self.assertRaisesMessage(EncargoError, "nombre"):
            self.pedido(nombre="  ")

    def test_adelanto_entra_a_la_caja_y_a_de_donde(self):
        p = self.pedido()
        cobrar_adelanto(p, "40", MetodoPago.EFECTIVO, self.cajero)
        cobrar_adelanto(p, "10", MetodoPago.YAPE, self.cajero, referencia="123")
        p.refresh_from_db()
        self.assertEqual((p.adelantado, p.saldo), (D("50"), D("40")))
        r = calcular(self.caja)
        self.assertEqual((r["adelantos"], r["adelantos_efectivo"], r["esperado"]), (D("50"), D("40"), D("90")))
        self.assertEqual(r["otros_medios"], D("10"))
        dd = de_donde(sesion=self.caja)
        fila = next(f for f in dd["filas"] if f["tipo"] == "adela")
        self.assertEqual(fila["total"], D("50"))
        self.assertTrue(any("Adelanto" in o["descripcion"] for o in operaciones(self.hoy, MetodoPago.YAPE)))
        with self.assertRaisesMessage(EncargoError, "no puede ser mayor"):
            cobrar_adelanto(p, "41", MetodoPago.EFECTIVO, self.cajero)
        with self.assertRaisesMessage(EncargoError, "no válido"):
            cobrar_adelanto(p, "5", MetodoPago.ADELANTO, self.cajero)

    def test_entregar_registra_la_venta_con_el_adelanto_sin_volver_a_sumar_efectivo(self):
        p = self.pedido()
        cobrar_adelanto(p, "40", MetodoPago.EFECTIVO, self.cajero)
        for estado in ("PRO", "LIS"):
            cambiar_estado(p, estado, self.cajero)
        p.refresh_from_db()
        self.assertIn("ya está listo", mensaje_listo(p))
        self.assertIn("S/ 50.00", mensaje_listo(p))
        v = entregar(p, self.cajero, [{"metodo": "EFE", "monto": "100"}])
        p.refresh_from_db()
        self.assertEqual((p.estado, p.venta_id), (Encargo.Estado.ENTREGADO, v.pk))
        self.assertEqual((v.total, v.vuelto), (D("90"), D("50")))
        self.assertEqual(dict(v.pagos.values_list("metodo", "monto")), {"ADE": D("40"), "EFE": D("50")})
        self.assertIn("Feliz cumple Ana", v.items.get().descripcion)
        self.assertEqual(Variante.objects.get(pk=self.vt.pk).stock, D("4"))  # el stock sale al entregar
        r = calcular(self.caja)
        self.assertEqual(r["esperado"], D("50") + D("40") + D("50"))  # inicial + adelanto + resto: el adelanto no se cuenta dos veces
        with self.assertRaisesMessage(EncargoError, "ya se cerró"):
            entregar(p, self.cajero, [])
        # anular la venta: el encargo vuelve a «Listo» con su adelanto
        anular_venta(v, self.cajero, "Se equivocó de pedido")
        p.refresh_from_db()
        self.assertEqual((p.estado, p.venta_id, p.adelantado), (Encargo.Estado.LISTO, None, D("40")))

    def test_pagado_completo_con_el_adelanto(self):
        p = self.pedido()
        cobrar_adelanto(p, "90", MetodoPago.EFECTIVO, self.cajero)
        v = entregar(p, self.cajero, [])
        self.assertEqual(list(v.pagos.values_list("metodo", flat=True)), ["ADE"])

    def test_el_adelanto_no_se_usa_al_vender_a_mano(self):
        with self.assertRaisesMessage(VentaInvalida, "no válido"):
            registrar_venta(self.cajero, [{"variante": self.va.pk, "cantidad": "1"}], [{"metodo": "ADE", "monto": "15"}])

    def test_cancelar_devolviendo_o_reteniendo(self):
        p = self.pedido()
        cobrar_adelanto(p, "40", MetodoPago.EFECTIVO, self.cajero)
        cancelar(p, self.cajero, "El cliente desistió")
        p.refresh_from_db()
        self.assertEqual((p.estado, p.adelantado, p.adelanto_retenido), (Encargo.Estado.CANCELADO, D("0"), False))
        self.assertEqual(calcular(self.caja)["esperado"], D("50"))
        q = self.pedido()
        cobrar_adelanto(q, "30", MetodoPago.EFECTIVO, self.cajero)
        cancelar(q, self.cajero, "No vino", devolver=False)
        q.refresh_from_db()
        self.assertTrue(q.adelanto_retenido)
        self.assertEqual(calcular(self.caja)["esperado"], D("80"))
        with self.assertRaisesMessage(EncargoError, "motivo"):
            cancelar(self.pedido(), self.cajero, "")

    def test_adelanto_anulado_de_un_turno_cerrado_sale_de_la_caja_abierta(self):
        p = self.pedido()
        a = cobrar_adelanto(p, "40", MetodoPago.EFECTIVO, self.cajero)
        cerrar(self.caja, D("90"), self.cajero)
        with self.assertRaisesMessage(EncargoError, "abre tu caja"):
            anular_adelanto(a, self.cajero, "error")
        nueva = abrir(self.cajero, D("90"))
        anular_adelanto(a, self.cajero, "Se cobró dos veces")
        self.assertEqual(calcular(nueva)["egresos"], D("40"))

    def test_editar_no_baja_el_total_por_debajo_del_adelanto(self):
        p = self.pedido()
        cobrar_adelanto(p, "60", MetodoPago.EFECTIVO, self.cajero)
        with self.assertRaisesMessage(EncargoError, "por debajo"):
            guardar({"nombre": "Ana", "fecha_entrega": p.fecha_entrega}, [{"variante": self.vt.pk, "cantidad": "1", "precio": "50"}],
                    self.cajero, encargo=p)
        p = guardar({"nombre": "Ana", "fecha_entrega": p.fecha_entrega}, [{"variante": self.vt.pk, "cantidad": "2", "precio": "50"}],
                    self.cajero, encargo=p)
        self.assertEqual((p.total, p.items.count()), (D("100"), 1))

    def test_listas_y_conteos(self):
        a = self.pedido(fecha_entrega=self.hoy)
        b = self.pedido()
        cambiar_estado(b, "LIS", self.cajero)
        Encargo.objects.filter(pk=a.pk).update(fecha_entrega=self.hoy - timedelta(days=1))
        c = conteos(Encargo.Tipo.PEDIDO, self.hoy)
        self.assertEqual((c["abiertos"], c["listos"], c["atrasados"]), (2, 1, 1))
        self.assertEqual([e.pk for e in lista(Encargo.Tipo.PEDIDO, "atrasados", hoy=self.hoy)], [a.pk])
        self.assertEqual([e.pk for e in lista(Encargo.Tipo.PEDIDO, q="Ana")][:1], [b.pk])


class VistasTests(Base):
    def test_flujo_por_pantallas(self):
        self.client.force_login(self.cajero)
        r = self.client.get(reverse("encargos:nuevo", args=["pedidos"]))
        self.assertContains(r, "Adelanto")
        r = self.client.post(reverse("encargos:nuevo", args=["pedidos"]), {
            "telefono": "987654321", "nombre": "Ana", "fecha_entrega": (self.hoy + timedelta(days=1)).isoformat(),
            "items": f'[{{"variante": {self.vt.pk}, "cantidad": "1", "precio": "90"}}]', "adelanto": "30", "metodo": "EFE"})
        e = Encargo.objects.get()
        self.assertRedirects(r, reverse("encargos:detalle", args=[e.pk]) + "?nuevo=1")
        self.assertEqual(e.adelantado, D("30"))
        self.assertContains(self.client.get(reverse("encargos:lista", args=["pedidos"])), "Ana")
        self.assertContains(self.client.get(reverse("encargos:recepcion", args=[e.pk])), "Saldo por pagar")
        self.assertContains(self.client.get(reverse("encargos:recepcion", args=[e.pk]) + "?formato=ticket"), "SALDO")
        r = self.client.post(reverse("encargos:entregar", args=[e.pk]), {"metodo": "EFE", "monto": "60"})
        v = Venta.objects.get()
        self.assertRedirects(r, reverse("ventas:ticket", args=[v.pk]))

    def test_sin_adelanto_no_queda_el_encargo_a_medias(self):
        Ajustes.objects.filter(pk=1).update(vender_sin_caja=False)
        otro = User.objects.create_user("otro", password="x-clave-123")
        otro.groups.add(Group.objects.get(name="Cajero"))
        self.client.force_login(otro)
        r = self.client.post(reverse("encargos:nuevo", args=["pedidos"]), {
            "nombre": "Ana", "fecha_entrega": self.hoy.isoformat(), "items": f'[{{"variante": {self.vt.pk}, "cantidad": "1"}}]',
            "adelanto": "30", "metodo": "EFE"})
        self.assertContains(r, "Abre tu caja")
        self.assertFalse(Encargo.objects.exists())

    def test_permisos_y_modulo_apagado(self):
        self.client.force_login(self.vendedor)  # el vendedor toma pedidos pero no cobra
        self.assertEqual(self.client.get(reverse("encargos:lista", args=["pedidos"])).status_code, 200)
        e = self.pedido()
        self.assertEqual(self.client.get(reverse("encargos:entregar", args=[e.pk])).status_code, 403)
        self.assertNotContains(self.client.get(reverse("encargos:nuevo", args=["pedidos"])), "Cómo paga")
        a = Ajustes.cargar()
        a.modulos_inactivos = ["pedidos"]
        a.save()
        self.client.force_login(self.cajero)
        self.assertEqual(self.client.get(reverse("encargos:lista", args=["pedidos"])).status_code, 403)
        self.assertEqual(self.client.get(reverse("encargos:lista", args=["ordenes"])).status_code, 200)
        self.assertEqual(self.client.get(reverse("encargos:lista", args=["otra"])).status_code, 404)


class DocumentoTests(Base):
    def test_sin_weasyprint_se_ve_la_hoja_para_imprimir(self):
        from unittest import mock

        e = self.pedido()
        self.client.force_login(self.cajero)
        with mock.patch("core.documentos.pdf_disponible", return_value=False):
            r = self.client.get(reverse("encargos:recepcion", args=[e.pk]) + "?pdf=1")
        self.assertEqual(r["Content-Type"].split(";")[0], "text/html")
        self.assertContains(r, "Imprimir o guardar PDF")
        self.assertNotContains(r, "Descargar PDF")
