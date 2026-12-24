from decimal import Decimal

from django.contrib.auth.models import Group, User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.models import Ajustes
from productos.models import MovimientoStock, Producto
from productos.servicios import asegurar_variante_unica, mover_stock
from ventas.servicios import registrar_venta

from .servicios import abrir, gastos

D = Decimal


class ComisionesTests(TestCase):
    def setUp(self):
        self.jefe = User.objects.create_user("jefe", password="x-clave-123")
        self.jefe.groups.add(Group.objects.get(name="Administración"))
        self.v = asegurar_variante_unica(Producto.objects.create(nombre="Polo", precio=D("100")))
        mover_stock(self.v, 10, MovimientoStock.Tipo.INGRESO, costo_unitario=D("40"))
        self.hoy = timezone.localdate()
        abrir(self.jefe, D("0"))
        registrar_venta(self.jefe, [{"variante": self.v.pk, "cantidad": "2"}], [{"metodo": "TAR", "monto": "200"}])
        registrar_venta(self.jefe, [{"variante": self.v.pk, "cantidad": "1"}], [{"metodo": "EFE", "monto": "100"}])

    def test_sin_porcentaje_no_hay_gasto(self):
        self.assertEqual(gastos(self.hoy, self.hoy)["comisiones"], D("0"))

    def test_comision_es_gasto_variable_y_sale_en_el_flujo(self):
        a = Ajustes.cargar()
        a.comisiones_cobro = {"TAR": "3.5"}
        a.save()
        g = gastos(self.hoy, self.hoy)
        self.assertEqual((g["comisiones"], g["variables"], g["operativos"]), (D("7.00"), D("7.00"), D("7.00")))
        from reportes.flujo import por_dia

        t = por_dia(self.hoy, self.hoy)["total"]
        self.assertEqual((t["comision"], t["salio"]), (D("7.00"), D("7.00")))
        self.client.force_login(self.jefe)
        r = self.client.get(reverse("ventas:conciliar_dia", args=[self.hoy.isoformat(), "TAR"]))
        self.assertContains(r, "te depositan")
        self.assertContains(r, "193.00")

    def test_al_tocar_la_comision_en_gastos_sale_su_detalle(self):
        a = Ajustes.cargar()
        a.comisiones_cobro = {"TAR": "3.5"}
        a.save()
        self.client.force_login(self.jefe)
        r = self.client.get(reverse("caja:gastos") + "?p=hoy")
        self.assertContains(r, "?p=hoy&motivo=comisiones")  # el enlace conserva el periodo
        r = self.client.get(reverse("caja:gastos") + "?p=hoy&motivo=comisiones")
        self.assertContains(r, "200.00")  # lo cobrado con tarjeta
        self.assertContains(r, "3.50 %")
        self.assertContains(r, "7.00")
        self.assertContains(r, "#cobro")

    def test_se_configura_en_datos_del_negocio(self):
        self.client.force_login(self.jefe)
        r = self.client.get(reverse("core:datos_negocio"))
        self.assertContains(r, "Comisión que cobra el banco o el POS")
        self.assertContains(r, 'name="comision_TAR"')


class FuncionesAgrupadasTests(TestCase):
    def test_cada_funcion_en_un_grupo(self):
        from core.rubros import CODIGOS_FUNCIONES, GRUPOS_FUNCIONES

        en_grupos = [c for _, cs in GRUPOS_FUNCIONES for c in cs]
        self.assertEqual(sorted(en_grupos), sorted(CODIGOS_FUNCIONES))
