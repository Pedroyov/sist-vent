"""Hojas A4 (core.documentos): cada documento abre, respeta permisos y, sin weasyprint, se ve para imprimir."""
from decimal import Decimal
from unittest import mock

from django.contrib.auth.models import Group, User
from django.test import TestCase
from django.urls import reverse

from caja.models import MovimientoCaja
from caja.servicios import abrir, calcular, cerrar, movimiento
from clientes.models import Cliente
from compras.models import Proveedor
from compras.servicios import registrar_compra
from core.models import Ajustes
from personal.models import Persona
from productos.models import MovimientoStock, Producto
from productos.servicios import asegurar_variante_unica, mover_stock
from ventas.servicios import registrar_venta

D = Decimal


@mock.patch("core.documentos.pdf_disponible", return_value=False)
class DocumentosA4Tests(TestCase):
    def setUp(self):
        Ajustes.objects.update_or_create(pk=1, defaults={"modulos_inactivos": [], "funciones_inactivas": []})
        self.jefe = User.objects.create_user("jefe", password="x-clave-123", first_name="Rosa")
        self.jefe.groups.add(Group.objects.get(name="Administración"))
        self.cajero = User.objects.create_user("cajero", password="x-clave-123")
        self.cajero.groups.add(Group.objects.get(name="Cajero"))
        self.caja = abrir(self.cajero, D("100"))
        self.arroz = asegurar_variante_unica(Producto.objects.create(nombre="Arroz 1 kg", precio=D("6")))
        mover_stock(self.arroz, 10, MovimientoStock.Tipo.INGRESO, costo_unitario=D("4"))
        self.ana = Cliente.objects.create(nombre="Ana Torres", limite_credito=D("100"))
        registrar_venta(self.cajero, [{"variante": self.arroz.pk, "cantidad": "2"}], [{"metodo": "EFE", "monto": "20"}])
        registrar_venta(self.cajero, [{"variante": self.arroz.pk, "cantidad": "1"}], [{"metodo": "CRE", "monto": "6"}],
                        cliente_id=self.ana.pk, puede_fiar=True)
        self.persona = Persona.objects.create(nombre="Marco", sueldo=D("1200"))
        movimiento(self.caja, MovimientoCaja.Tipo.EGRESO, D("50"), "Adelanto a Marco", self.cajero, MovimientoCaja.Categoria.PERSONAL,
                   persona=self.persona)
        prov = Proveedor.objects.create(nombre="DISTRIBUIDORA LIMA SAC", ruc="20100070970", plazo=15)
        registrar_compra(self.jefe, prov, [{"variante": self.arroz.pk, "cantidad": "5", "costo": "4"}], serie="F001", numero="12", credito=True)

    def test_cada_documento_abre_en_a4(self, _):
        self.client.force_login(self.jefe)
        casos = [
            (reverse("caja:imprimir", args=[self.caja.pk]) + "?formato=a4", "Corte de caja"),
            (reverse("clientes:imprimir", args=[self.ana.pk]) + "?formato=a4", "Lo que falta pagar"),
            (reverse("reportes:inicio") + "?p=hoy&formato=a4", "Lo más vendido"),
            (reverse("reportes:dinero") + "?p=hoy&formato=a4", "Día por día"),
            (reverse("compras:lista") + "?formato=a4", "Registro de compras"),
            (reverse("compras:por_pagar") + "?formato=a4", "Compras por pagar"),
            (reverse("personal:pagos") + "?formato=a4", "Pagos al personal"),
            (reverse("personal:pagos") + f"?formato=a4&persona={self.persona.pk}", "Recibí conforme"),
            (reverse("productos:inventario"), "Inventario valorizado"),
        ]
        for url, texto in casos:
            with self.subTest(url=url):
                r = self.client.get(url)
                self.assertEqual(r.status_code, 200)
                self.assertContains(r, texto)
                self.assertContains(r, "Imprimir o guardar PDF")
                self.assertContains(r, "Generado por Rosa")

    def test_montos_del_cierre_y_firmas(self, _):
        cerrar(self.caja, calcular(self.caja)["esperado"], self.cajero)
        self.client.force_login(self.jefe)
        r = self.client.get(reverse("caja:imprimir", args=[self.caja.pk]) + "?formato=a4")
        self.assertContains(r, "Cierre de caja")
        self.assertContains(r, "S/ 62.00")  # 100 inicial + 12 de la venta en efectivo − 50 del adelanto
        self.assertContains(r, "Recibe / supervisa")

    def test_cierre_ciego_no_muestra_montos_al_cajero(self, _):
        Ajustes.objects.filter(pk=1).update(cierre_ciego=True)
        self.client.force_login(self.cajero)
        r = self.client.get(reverse("caja:imprimir", args=[self.caja.pk]) + "?formato=a4")
        self.assertEqual(r.status_code, 200)
        self.assertNotContains(r, "Debe haber")
        self.assertNotContains(r, "De dónde entró")

    def test_inventario_sin_permiso_de_costos_no_valoriza(self, _):
        self.client.force_login(self.cajero)
        r = self.client.get(reverse("productos:inventario"))
        self.assertEqual(r.status_code, 200)
        self.assertNotContains(r, "valorizado")
        self.assertNotContains(r, "Valor total")

    def test_permisos(self, _):
        self.client.force_login(self.cajero)
        self.assertEqual(self.client.get(reverse("compras:lista") + "?formato=a4").status_code, 403)
        self.assertEqual(self.client.get(reverse("reportes:inicio") + "?formato=a4").status_code, 403)

    def test_numero_sin_prefijo_en_las_tablas(self, _):
        from core.templatetags.sis import monto

        self.assertEqual((monto(D("1234.5")), monto(None), monto(D("526.780000"))), ("1,234.50", "", "526.78"))
