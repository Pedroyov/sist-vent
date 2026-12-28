"""Sin el módulo de facturación: el cliente pide boleta o factura al cobrar, el negocio la hace aparte, anota su número
y se la manda por WhatsApp. Con el módulo, el celular sirve para mandarle su comprobante."""
import json
from decimal import Decimal as D

from django.contrib.auth.models import Group, User
from django.test import TestCase
from django.urls import reverse

from caja.servicios import abrir
from core.models import Ajustes
from productos.models import Producto
from productos.servicios import asegurar_variante_unica

from .models import Venta


class PorHacerTests(TestCase):
    def setUp(self):
        Ajustes.objects.update_or_create(pk=1, defaults={"modulos_inactivos": ["facturacion"], "nombre": "Pollería Rosa"})
        self.cajero = User.objects.create_user("cajero", password="x-clave-123")
        self.cajero.groups.add(Group.objects.get(name="Cajero"))
        abrir(self.cajero, D("0"))
        self.v = asegurar_variante_unica(Producto.objects.create(nombre="1/4 pollo", precio=D("20"), maneja_stock=False))
        self.client.force_login(self.cajero)

    def _vender(self, comprobante):
        datos = {"items": [{"variante": self.v.pk, "cantidad": "1"}], "pagos": [{"metodo": "EFE", "monto": "20"}], "comprobante": comprobante}
        return self.client.post(reverse("ventas:registrar"), json.dumps(datos), content_type="application/json")

    def test_pide_factura_se_hace_aparte_y_se_envia(self):
        self.assertContains(self.client.get(reverse("ventas:pos")), 'data-aparte="1"')
        r = self._vender({"tipo": "F", "doc": "20100000009", "nombre": "EMPRESA SAC", "direccion": ""})
        self.assertContains(r, "fiscal", status_code=400)
        r = self._vender({"tipo": "F", "doc": "20100000009", "nombre": "EMPRESA SAC", "direccion": "Av. Lima 1", "celular": "12"})
        self.assertContains(r, "celular", status_code=400)
        r = self._vender({"tipo": "F", "doc": "20100000009", "nombre": "EMPRESA SAC", "direccion": "Av. Lima 1", "celular": "987 654 321"})
        self.assertEqual(r.status_code, 200, r.content)
        v = Venta.objects.get()
        self.assertEqual((v.pide_comprobante, v.cliente_documento, v.cliente_direccion, v.cliente_celular), ("F", "20100000009", "Av. Lima 1", "987 654 321"))
        self.assertTrue(v.comprobante_por_hacer)
        self.assertContains(self.client.get(reverse("ventas:ticket", args=[v.pk])), "Boletas y facturas por hacer")
        self.assertContains(self.client.get(reverse("core:inicio") + "?inicio=1"), "por hacer")
        lista = self.client.get(reverse("ventas:por_hacer"))
        self.assertContains(lista, "EMPRESA SAC")
        self.assertContains(lista, "Ya la hice")
        r = self.client.post(reverse("ventas:por_hacer"), {"venta": v.pk, "numero": "f001-45"})
        hechos = self.client.get(r.url)
        self.assertContains(hechos, "F001-45")
        self.assertContains(hechos, "wa.me/51987654321")
        v.refresh_from_db()
        self.assertFalse(v.comprobante_por_hacer)
        self.assertNotContains(self.client.get(reverse("ventas:por_hacer")), "EMPRESA SAC")
        self.assertEqual(self.client.get(reverse("ventas:por_hacer") + "?excel=1")["Content-Type"][:30], "application/vnd.openxmlformats")

    def test_nota_de_venta_y_boleta_aparte(self):
        self._vender(None)
        self._vender({"tipo": "N", "celular": "987654321"})  # nota de venta: solo guarda el celular
        self._vender({"tipo": "B", "doc": "", "nombre": ""})
        ventas = list(Venta.objects.order_by("id"))
        self.assertEqual([v.pide_comprobante for v in ventas], ["", "", "B"])
        self.assertEqual(ventas[1].cliente_celular, "987654321")
        self.assertIn("wa.me/51987654321", self.client.get(reverse("ventas:ticket", args=[ventas[1].pk])).content.decode())
        self.assertContains(self.client.get(reverse("ventas:por_hacer")), "Cliente sin nombre")

    def test_linea_sistema_pyrsoft_en_el_ticket(self):
        """Marca (26/12): «Sistema PyrSoft» al pie del ticket de venta, solo si el superusuario lo enciende."""
        self.assertEqual(self._vender(None).status_code, 200)
        url = reverse("ventas:ticket", args=[Venta.objects.get().pk])
        self.assertNotContains(self.client.get(url), "Sistema PyrSoft")  # apagado por defecto
        Ajustes.objects.update(ticket_pyrsoft=True)
        self.assertContains(self.client.get(url), "Sistema PyrSoft")

    def test_ticket_como_imagen_para_compartir(self):
        """WhatsApp no acepta archivos por enlace: el ticket sale como imagen y el celular lo comparte (gratis)."""
        self._vender(None)
        v = Venta.objects.get()
        self.assertContains(self.client.get(reverse("ventas:ticket", args=[v.pk])), reverse("ventas:ticket_imagen", args=[v.pk]))
        r = self.client.get(reverse("ventas:ticket_imagen", args=[v.pk]))
        self.assertEqual((r.status_code, r["Content-Type"]), (200, "image/png"))
        self.assertTrue(r.content.startswith(b"\x89PNG"))
        self.assertIn(f"ticket-{v.numero_str}.png", r["Content-Disposition"])
        # el mensaje de WhatsApp lleva el enlace firmado al ticket: abre sin usuario, con vista previa (og:image)
        import re
        from urllib.parse import unquote

        from core.recibo import token
        r = self.client.get(reverse("ventas:ticket", args=[v.pk]))
        self.assertIn(f"Ver tu ticket: http://testserver/r/{token('v', v.pk)}/", unquote(r.content.decode()))
        self.client.logout()
        self.assertEqual(self.client.get(reverse("ventas:ticket_imagen", args=[v.pk])).status_code, 302)  # sin usuario, no
        publico = reverse("recibo_publico", args=[token("v", v.pk)])
        r = self.client.get(publico)
        self.assertContains(r, f'<meta property="og:image" content="http://testserver{publico}?imagen=1">')
        self.assertEqual(self.client.get(publico + "?imagen=1")["Content-Type"], "image/png")
        r = self.client.get(publico + "?pdf=1")  # el mismo recibo en PDF
        self.assertEqual(r["Content-Type"], "application/pdf")
        self.assertTrue(r.content.startswith(b"%PDF"))
        self.assertIn(f"ticket-{v.numero_str}.pdf", r["Content-Disposition"])
        self.assertEqual(self.client.get(reverse("recibo_publico", args=[f"v{v.pk}-" + "x" * 12])).status_code, 404)  # firma falsa
        self.assertEqual(self.client.get(reverse("recibo_publico", args=[token("c", v.pk)])).status_code, 404)  # otro tipo
        self.assertTrue(re.fullmatch(r"v\d+-[\w-]{12}", token("v", v.pk)))
