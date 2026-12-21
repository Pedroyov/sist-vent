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
        from core.models import PermisosRol

        pr = PermisosRol.objects.get(grupo__name="Cajero")  # en estas pruebas el cajero puede bajar precios (acordados con el cliente)
        pr.permisos = [*pr.permisos, "ventas.precio"]
        pr.save()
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


class LoteFinalTests(Base):
    def setUp(self):
        super().setUp()
        Ajustes.objects.filter(pk=1).update(ruc="20123456789", razon_social="MI NEGOCIO SAC")

    def test_entregar_con_boleta(self):
        from facturacion.servicios import preparar

        p = self.pedido()
        cobrar_adelanto(p, "40", MetodoPago.EFECTIVO, self.cajero)
        v = entregar(p, self.cajero, [{"metodo": "EFE", "monto": "50"}], comprobante=preparar({"comprobante": {"tipo": "B"}}))
        c = v._comprobante
        self.assertEqual((c.tipo, c.total), ("03", D("90.00")))  # sin anticipos facturados: boleta por el total

    def test_anticipo_con_boleta_y_la_entrega_lo_descuenta(self):
        from facturacion.models import Config
        from facturacion.servicios import preparar

        Config.objects.update_or_create(pk=1, defaults={"anticipos": True})
        p = self.pedido()
        a = cobrar_adelanto(p, "40", MetodoPago.EFECTIVO, self.cajero, comprobante=preparar({"comprobante": {"tipo": "B"}}))
        ca = a._comprobante
        self.assertEqual((ca.tipo, ca.total, ca.venta_id, ca.adelanto_id), ("03", D("40.00"), None, a.pk))
        self.assertIn("Anticipo", ca.detalle[0]["descripcion"])
        with self.assertRaisesMessage(EncargoError, "mismo tipo"):
            entregar(p, self.cajero, [{"metodo": "EFE", "monto": "50"}],
                     comprobante=preparar({"comprobante": {"tipo": "F", "doc": "20100070970", "nombre": "EMPRESA SAC", "direccion": "Lima"}}))
        v = entregar(p, self.cajero, [{"metodo": "EFE", "monto": "50"}], comprobante=preparar({"comprobante": {"tipo": "B"}}))
        c = v._comprobante
        self.assertEqual(c.total, D("50.00"))  # 90 − 40 ya facturados
        self.assertTrue(any(i.get("anticipo") for i in c.detalle))
        from facturacion.conectores import Nubefact

        datos = Nubefact(Config.cargar(), "20123456789").armar(c)
        self.assertEqual(datos["total_anticipo"], "40.00")
        self.assertTrue(any(i["anticipo_regularizacion"] for i in datos["items"]))

    def test_anular_el_adelanto_saca_su_nota_de_credito(self):
        from facturacion.models import Comprobante, Config
        from facturacion.servicios import preparar

        Config.objects.update_or_create(pk=1, defaults={"anticipos": True})
        p = self.pedido()
        a = cobrar_adelanto(p, "30", MetodoPago.EFECTIVO, self.cajero, comprobante=preparar({"comprobante": {"tipo": "B"}}))
        a = anular_adelanto(a, self.cajero, "Se equivocó")
        self.assertEqual(len(a._notas), 1)
        nota = Comprobante.objects.get(tipo="07")
        self.assertEqual((nota.adelanto_id, nota.modifica.adelanto_id, nota.total), (a.pk, a.pk, D("30.00")))

    def test_cancelar_a_saldo_a_favor(self):
        from clientes.saldo import saldo_a_favor

        p = self.pedido()
        cobrar_adelanto(p, "40", MetodoPago.EFECTIVO, self.cajero)
        p.refresh_from_db()
        self.assertIsNotNone(p.cliente_id)  # el celular lo registró como cliente
        cancelar(p, self.cajero, "Ya no lo quiere", a_saldo=True)
        p.refresh_from_db()
        self.assertTrue(p.adelanto_a_saldo)
        self.assertEqual(saldo_a_favor(p.cliente), D("40.00"))
        self.assertEqual(calcular(self.caja)["esperado"], D("90"))  # el dinero sigue en la caja

    def test_fiar_el_resto_al_entregar(self):
        p = self.pedido()
        cobrar_adelanto(p, "40", MetodoPago.EFECTIVO, self.cajero)
        p.refresh_from_db()
        p.cliente.limite_credito = D("100")
        p.cliente.save()
        v = entregar(p, self.cajero, [{"metodo": "CRE", "monto": "50"}], puede_fiar=True)
        self.assertEqual(dict(v.pagos.values_list("metodo", "monto")), {"ADE": D("40"), "CRE": D("50")})

    def test_por_entregar_y_cobros_del_cajero(self):
        from encargos.servicios import por_entregar
        from personal.reportes import reporte

        p = self.pedido()
        cobrar_adelanto(p, "40", MetodoPago.EFECTIVO, self.cajero)
        self.assertEqual(por_entregar()["total"], D("40.00"))
        fila = next(f for f in reporte(self.hoy, self.hoy, {"pedidos", "caja"})["filas"] if f["nombre"].startswith("Caja"))
        self.assertEqual((fila["adelantos_n"], fila["adelantos"]), (1, D("40")))
        entregar(p, self.cajero, [{"metodo": "EFE", "monto": "50"}])
        self.assertEqual(por_entregar()["total"], D("0.00"))

    def test_igv_del_periodo_en_reportes(self):
        from reportes.servicios import igv

        registrar_venta(self.cajero, [{"variante": self.va.pk, "cantidad": "1"}], [{"metodo": "EFE", "monto": "15"}])
        self.client.force_login(self.cajero)
        from django.contrib.auth.models import User as U

        jefe = U.objects.create_user("jefe", password="x-clave-123")
        from django.contrib.auth.models import Group as G

        jefe.groups.add(G.objects.get(name="Administración"))
        import json

        self.client.post(reverse("ventas:registrar"), json.dumps({"items": [{"variante": self.va.pk, "cantidad": "2"}],
                                                                  "pagos": [{"metodo": "EFE", "monto": "30"}], "comprobante": {"tipo": "B"}}),
                         content_type="application/json")
        g = igv(self.hoy, self.hoy)
        self.assertEqual((g["filas"][0]["nombre"], g["total"]["total"], g["sin_n"]), ("Boletas", D("30.00"), 1))
        self.client.force_login(jefe)
        self.assertContains(self.client.get(reverse("reportes:inicio") + "?p=hoy"), "IGV del periodo")


class CotizacionTests(Base):
    def cot(self):
        return guardar({"nombre": "Colegio San José", "telefono": "987654321", "fecha_entrega": self.hoy + timedelta(days=15)},
                       [{"variante": self.vt.pk, "cantidad": "3", "precio": "75"}], self.cajero, tipo=Encargo.Tipo.COTIZACION)

    def test_cotizacion_vender_y_pasar_a_pedido(self):
        from .servicios import a_pedido, mensaje_cotizacion

        c = self.cot()
        self.assertEqual((c.numero_str, c.total, c.estado_texto), ("CT-00001", D("225"), "Vigente"))
        self.assertIn("Válida hasta", mensaje_cotizacion(c))
        with self.assertRaisesMessage(EncargoError, "no recibe adelantos"):
            cobrar_adelanto(c, "50", MetodoPago.EFECTIVO, self.cajero)
        p = a_pedido(c, self.cajero, self.hoy + timedelta(days=3))
        c.refresh_from_db()
        self.assertEqual((p.numero_str, p.origen_id, p.total, c.estado_texto), ("PE-00001", c.pk, D("225"), "Pasó a pedido"))
        c2 = self.cot()
        v = entregar(c2, self.cajero, [{"metodo": "EFE", "monto": "225"}])
        c2.refresh_from_db()
        self.assertEqual((c2.estado_texto, v.total), ("Vendida", D("225")))
        anular_venta(v, self.cajero, "Error")
        c2.refresh_from_db()
        self.assertEqual(c2.estado_texto, "Vigente")
        Encargo.objects.filter(pk=c2.pk).update(fecha_entrega=self.hoy - timedelta(days=1))
        c2.refresh_from_db()
        self.assertEqual(c2.estado_texto, "Vencida")
        self.assertEqual([e.pk for e in lista(Encargo.Tipo.COTIZACION, "atrasados", hoy=self.hoy)], [c2.pk])

    def test_pantallas_y_permisos(self):
        self.client.force_login(self.vendedor)  # el vendedor cotiza, pero no vende
        r = self.client.get(reverse("encargos:nuevo", args=["cotizaciones"]))
        self.assertContains(r, "Válida hasta")
        self.assertNotContains(r, "Adelanto")
        c = self.cot()
        self.assertContains(self.client.get(reverse("encargos:detalle", args=[c.pk])), "Enviar por WhatsApp")
        self.assertContains(self.client.get(reverse("encargos:detalle", args=[c.pk])), "Pasar a pedido")
        self.assertEqual(self.client.get(reverse("encargos:entregar", args=[c.pk])).status_code, 403)
        self.assertContains(self.client.get(reverse("encargos:recepcion", args=[c.pk])), "Cotización válida hasta")
        self.client.force_login(self.cajero)
        self.assertContains(self.client.get(reverse("encargos:detalle", args=[c.pk])), "</i> Vender</a>")
        r = self.client.post(reverse("encargos:a_pedido", args=[c.pk]), {"fecha_entrega": (self.hoy + timedelta(days=2)).isoformat()})
        p = Encargo.objects.get(tipo=Encargo.Tipo.PEDIDO)
        self.assertRedirects(r, reverse("encargos:detalle", args=[p.pk]))


class PrecioRebajadoTests(Base):
    """Bajar el precio de lista en un pedido u orden necesita permiso de precios, como en Vender (y queda en la bitácora)."""

    def test_vendedor_no_baja_el_precio(self):
        datos = {"nombre": "Ana", "fecha_entrega": self.hoy + timedelta(days=2)}
        with self.assertRaisesMessage(EncargoError, "cuesta S/ 80.00"):
            guardar(datos, [{"variante": self.vt.pk, "cantidad": "1", "precio": "20"}], self.vendedor)
        p = guardar(datos, [{"variante": self.vt.pk, "cantidad": "1", "precio": "95"}], self.vendedor)  # más caro: sí
        self.assertEqual(p.total, D("95"))
        p = guardar(datos, [{"variante": self.vt.pk, "cantidad": "1", "precio": "60"}], self.cajero)  # con permiso
        from core.models import Bitacora

        self.assertTrue(Bitacora.objects.filter(accion="encargo.creado", descripcion__contains="Precio rebajado").exists())
        guardar({**datos, "nota": "con vela"}, [{"variante": self.vt.pk, "cantidad": "1", "precio": "60"}], self.vendedor, encargo=p)  # ya aprobado
