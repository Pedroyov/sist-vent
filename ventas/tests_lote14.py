"""Lote 14: IGV por producto, bolsas (ICBPER), tasa de restaurantes, comisión guardada en cada venta y ajustes por página."""
import json
from datetime import date, timedelta
from decimal import Decimal as D

from django.contrib.auth.models import Group, User
from django.test import RequestFactory, TestCase
from django.urls import reverse
from django.utils import timezone

from compras.servicios import registrar_compra
from compras.tests import Base as BaseCompras
from core.middleware import AjustesPorPedido
from core.models import Ajustes
from facturacion.models import Comprobante, Config
from facturacion.servicios import nota_credito_parcial
from facturacion.tests import Base as BaseFacturacion
from personal.models import Persona
from personal.reportes import reporte
from productos.models import Producto
from productos.servicios import asegurar_variante_unica

from .models import Venta
from .servicios import registrar_venta


class IgvPorProductoTests(BaseFacturacion):
    def setUp(self):
        super().setUp()
        self.fruta = asegurar_variante_unica(Producto.objects.create(nombre="Plátano", precio=D("10"), maneja_stock=False, afectacion="E"))
        self.bolsa = asegurar_variante_unica(Producto.objects.create(nombre="Bolsa", precio=D("0.60"), maneja_stock=False, es_bolsa=True))

    def vender(self, items):
        datos = {"items": items, "pagos": [{"metodo": "EFE", "monto": "200"}], "comprobante": {"tipo": "B"}}
        r = self.client.post(reverse("ventas:registrar"), json.dumps(datos), content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)
        return Comprobante.objects.latest("id")

    def test_gravado_y_exonerado_en_la_misma_boleta(self):
        c = self.vender([{"variante": self.v.pk, "cantidad": "1"}, {"variante": self.fruta.pk, "cantidad": "1"}])
        self.assertEqual((c.total, c.gravada, c.exonerada, c.igv), (D("38.00"), D("23.73"), D("10.00"), D("4.27")))
        self.assertEqual([i["afectacion"] for i in c.detalle], ["G", "E"])
        self.assertEqual(Nubefact_items(c), [1, 8])

    def test_bolsa_separa_el_icbper(self):
        c = self.vender([{"variante": self.v.pk, "cantidad": "1"}, {"variante": self.bolsa.pk, "cantidad": "2"}])
        bolsa = c.detalle[1]
        self.assertEqual((bolsa["icbper"], bolsa["bolsas"], bolsa["subtotal"], bolsa["igv"]), ("1.00", 2, "0.17", "0.03"))
        self.assertEqual((c.icbper, c.total), (D("1.00"), D("29.20")))
        self.assertEqual(c.gravada + c.igv + c.icbper, c.total)
        from facturacion.conectores import Nubefact

        d = Nubefact(Config.cargar(), "20123456789").armar(c)
        self.assertEqual((d["total_impuestos_bolsas"], d["items"][1]["impuesto_bolsas"]), ("1.00", "1.00"))
        self.assertContains(self.client.get(reverse("ventas:imprimir", args=[c.venta_id])), "ICBPER")

    def test_bolsa_regalada_en_boleta_avisa(self):
        datos = {"items": [{"variante": self.v.pk, "cantidad": "1"}, {"variante": self.bolsa.pk, "cantidad": "1", "precio": "0"}],
                 "pagos": [{"metodo": "EFE", "monto": "28"}], "comprobante": {"tipo": "B"}}
        from caja.servicios import abrir

        abrir(self.jefe, D("0"))
        self.client.force_login(self.jefe)
        r = self.client.post(reverse("ventas:registrar"), json.dumps(datos), content_type="application/json")
        self.assertContains(r, "aunque la regales", status_code=400)
        self.assertFalse(Venta.objects.exists())

    def test_nota_de_credito_respeta_la_afectacion(self):
        c = self.vender([{"variante": self.v.pk, "cantidad": "1"}, {"variante": self.fruta.pk, "cantidad": "1"}])
        item = c.venta.items.get(variante=self.fruta)
        Producto.objects.filter(pk=self.fruta.producto_id).update(afectacion="G")  # cambió después: manda el comprobante
        item.refresh_from_db()
        nc = nota_credito_parcial(c, [(item, D("1"), D("10"))], "devolución", self.jefe)
        self.assertEqual((nc.exonerada, nc.igv), (D("10.00"), D("0.00")))

    def test_tasa_de_restaurantes_por_anio(self):
        cfg = Config.cargar()
        cfg.tasa_reducida = True
        cfg.save()
        self.assertEqual((cfg.igv_de_ventas(date(2026, 6, 1)), cfg.igv_de_ventas(date(2027, 1, 1)), cfg.igv_de_ventas(date(2028, 1, 1))),
                         (D("10.5"), D("15"), D("18")))
        c = self.vender([{"variante": self.v.pk, "cantidad": "1"}])
        self.assertEqual(c.igv_pct, cfg.igv_de_ventas(timezone.localdate()))


def Nubefact_items(c):
    from facturacion.conectores import Nubefact

    return [i["tipo_de_igv"] for i in Nubefact(Config.cargar(), "20123456789").armar(c)["items"]]


class CompraConExoneradoTests(BaseCompras):
    def test_igv_solo_de_lo_gravado(self):
        fruta = asegurar_variante_unica(Producto.objects.create(nombre="Plátano", precio=D("2"), afectacion="E"))
        c = registrar_compra(self.jefe, self.prov, [{"variante": self.arroz.pk, "cantidad": "10", "costo": "5.90"},
                                                    {"variante": fruta.pk, "cantidad": "10", "costo": "1"}], "FAC", "F001", "9", pago="fuera")
        self.assertEqual((c.total, c.igv, c.base), (D("69.00"), D("9.00"), D("60.00")))


class ComisionGuardadaTests(TestCase):  # PE-02
    def setUp(self):
        Ajustes.objects.update_or_create(pk=1, defaults={"modulos_inactivos": [], "funciones_inactivas": []})
        self.cajero = User.objects.create_user("cajero", password="x-clave-123")
        self.cajero.groups.add(Group.objects.get(name="Cajero"))
        from caja.servicios import abrir

        abrir(self.cajero, D("0"))
        self.ana = Persona.objects.create(nombre="Ana", comision=D("10"))
        self.polo = asegurar_variante_unica(Producto.objects.create(nombre="Polo", precio=D("100"), maneja_stock=False))

    def test_el_porcentaje_de_ese_dia(self):
        v = registrar_venta(self.cajero, [{"variante": self.polo.pk, "cantidad": "1"}], [{"metodo": "EFE", "monto": "100"}])
        v.atendio_persona = self.ana
        v.save(update_fields=["atendio_persona"])
        self.assertEqual(Venta.objects.get(pk=v.pk).comision_pct, D("10"))
        Persona.objects.filter(pk=self.ana.pk).update(comision=D("20"))  # sube después
        hoy = timezone.localdate()
        f = next(f for f in reporte(hoy - timedelta(days=1), hoy, {"ventas"}, comisiones=True, atendio=True)["filas"] if f["persona"] == self.ana)
        self.assertEqual(f["comision"], D("10.00"))


class AjustesPorPaginaTests(TestCase):  # CO-04
    def test_una_lectura_y_copias_independientes(self):
        Ajustes.cargar()
        visto = {}

        def vista(request):
            from django.db import connection
            from django.http import HttpResponse
            from django.test.utils import CaptureQueriesContext

            with CaptureQueriesContext(connection) as q:
                a = Ajustes.cargar()
                a.razon_social = "SIN GUARDAR"  # un formulario a medio validar
                b = Ajustes.cargar()
            visto["consultas"], visto["b"] = len(q.captured_queries), b.razon_social
            b.razon_social = "GUARDADO"
            b.save()
            visto["despues"] = Ajustes.cargar().razon_social
            return HttpResponse()

        AjustesPorPedido(vista)(RequestFactory().get("/"))
        self.assertEqual(visto["consultas"], 1)
        self.assertNotEqual(visto["b"], "SIN GUARDAR")
        self.assertEqual(visto["despues"], "GUARDADO")
