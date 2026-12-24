"""Boleta o factura de las cuotas (mensualidades): al cobrar, nota de crédito al anular, reporte de IGV."""
from decimal import Decimal as D

from django.urls import reverse

from core.models import Ajustes
from facturacion.models import Comprobante

from .models import Cuota, Pago
from .servicios import inscribir
from .tests import Base


class ComprobanteDeCuotasTests(Base):
    def setUp(self):
        super().setUp()
        Ajustes.objects.filter(pk=1).update(ruc="20123456789", razon_social="GIMNASIO SAC")
        self.insc = inscribir(self.ana, self.gym, self.cajero, inicio=self.hoy)
        self.cuota = Cuota.objects.get(inscripcion=self.insc, numero=1)
        self.client.force_login(self.cajero)

    def cobrar(self, **extra):
        datos = {"cuota": [self.cuota.pk], "monto": "90", "metodo": "EFE", "comp_tipo": "B", "comp_doc": "45123678",
                 "comp_nombre": "Ana Torres", **extra}
        return self.client.post(reverse("cobranzas:cobrar", args=[self.ana.pk]), datos)

    def test_boleta_al_cobrar_la_mensualidad(self):
        r = self.client.get(reverse("cobranzas:cuenta", args=[self.ana.pk]))
        self.assertContains(r, 'name="comp_tipo"')
        self.assertContains(r, 'value="45123678"')  # el DNI del socio ya viene
        self.cobrar()
        c = Comprobante.objects.get()
        p = Pago.objects.get()
        self.assertEqual((c.pago_cuota, c.tipo, c.total, c.gravada, c.igv, c.cliente_doc), (p, "03", D("90.00"), D("76.27"), D("13.73"), "45123678"))
        self.assertEqual(c.detalle[0]["unidad"], "ZZ")
        self.assertIn("Gimnasio mensual", c.detalle[0]["descripcion"])
        self.assertEqual(c.estado, "ACE")  # el proveedor de prueba responde al momento
        r = self.client.get(reverse("cobranzas:recibo", args=[p.pk]))
        self.assertContains(r, c.numero_str)
        self.assertContains(r, "IGV 18%")
        self.assertContains(r, "<svg")  # QR
        self.client.force_login(self.jefe)
        self.assertContains(self.client.get(reverse("reportes:seccion", args=["impuestos"])), "90.00")

    def test_recibo_interno_no_emite(self):
        self.cobrar(comp_tipo="N")
        self.assertFalse(Comprobante.objects.exists())
        self.assertTrue(Pago.objects.exists())

    def test_si_no_se_puede_emitir_no_se_cobra(self):
        r = self.cobrar(comp_tipo="F", comp_doc="45123678")  # factura sin RUC
        self.assertRedirects(r, reverse("cobranzas:cuenta", args=[self.ana.pk]), fetch_redirect_response=False)
        self.assertFalse(Pago.objects.exists())
        self.cuota.refresh_from_db()
        self.assertEqual(self.cuota.pagado, D("0"))

    def test_anular_el_recibo_emite_nota_de_credito(self):
        self.cobrar()
        p = Pago.objects.get()
        self.client.force_login(self.jefe)
        self.client.post(reverse("cobranzas:anular", args=[p.pk]), {"motivo": "se cobró dos veces"})
        nc = Comprobante.objects.get(tipo="07")
        self.assertEqual((nc.modifica.pago_cuota, nc.total, nc.serie), (p, D("90.00"), "BC01"))
