from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth.models import Group, User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.models import Ajustes

from . import bienes as bs
from .models import Bien, MovimientoCaja
from .servicios import CajaError, abrir, anular_gasto, calcular, gasto_fuera_de_caja, gastos, movimiento

D = Decimal


def encender():
    a = Ajustes.cargar()
    a.funciones_inactivas = [f for f in (a.funciones_inactivas or []) if f != "bienes"]
    a.save()


class BienesTests(TestCase):
    def setUp(self):
        encender()
        self.jefe = User.objects.create_user("jefe", password="x-clave-123")
        self.jefe.groups.add(Group.objects.get(name="Administración"))
        self.hoy = timezone.localdate()

    def test_valor_baja_en_partes_iguales(self):
        b = bs.registrar(self.jefe, bs.YA_LO_TENIA, "Trotadora", self.hoy - timedelta(days=740), D("6000"), 5)
        self.assertEqual(bs.por_mes(b), D("100.00"))
        self.assertEqual(bs.valor(b), D("3600.00"))  # 24 meses de 60
        self.assertEqual(bs.valor(b, self.hoy + timedelta(days=365 * 4)), D("0"))
        self.assertFalse(b.movimientos.exists())  # ya lo tenía: no mueve dinero

    def test_compra_no_es_gasto_pero_sale_dinero(self):
        s = abrir(self.jefe, D("100"))
        bs.registrar(self.jefe, bs.FUERA, "Elíptica", self.hoy, D("4800"), 6)
        b = bs.registrar(self.jefe, bs.DE_MI_CAJA, "Banca", self.hoy, D("80"), 5)
        gasto_fuera_de_caja(D("50"), "Luz", self.jefe, MovimientoCaja.Categoria.GASTO)
        g = gastos(self.hoy, self.hoy)
        self.assertEqual((g["bienes"], g["operativos"], g["total"]), (D("4880"), D("50"), D("4930")))
        self.assertEqual(calcular(s)["esperado"], D("20"))  # salió de la caja: cuenta en su cuadre
        from reportes.flujo import por_dia

        self.assertEqual(por_dia(self.hoy, self.hoy)["total"]["salio"], D("4930"))
        from reportes.finanzas import valor_hoy

        v = valor_hoy()
        self.assertEqual(v["bienes"], D("4880"))
        self.assertTrue(v["con_bienes"])
        self.assertEqual(b.movimientos.get().categoria, MovimientoCaja.Categoria.BIEN)

    def test_sin_caja_abierta_no_se_paga_de_caja(self):
        with self.assertRaisesMessage(CajaError, "caja abierta"):
            bs.registrar(self.jefe, bs.DE_MI_CAJA, "Horno", self.hoy, D("900"))
        self.assertFalse(Bien.objects.exists())  # no queda a medias

    def test_mantenimiento_es_gasto_ligado_y_mueve_la_proxima(self):
        b = bs.registrar(self.jefe, bs.YA_LO_TENIA, "Horno", self.hoy - timedelta(days=800), D("9000"), 10, mantener_cada=3,
                         revisado_en=self.hoy - timedelta(days=120))
        self.assertEqual(bs.por_revisar(self.hoy), [b])
        m = bs.mantenimiento(b, self.jefe, self.hoy, "Cambio de resistencia", D("150"), bs.FUERA)
        b.refresh_from_db()
        self.assertEqual((m.bien, m.tipo_gasto.nombre, b.revisado_en), (b, bs.TIPO_MANTENIMIENTO, self.hoy))
        self.assertEqual(bs.por_revisar(self.hoy), [])
        self.assertEqual(gastos(self.hoy, self.hoy)["variables"], D("150"))
        # sin monto: solo anota la revisión
        self.assertIsNone(bs.mantenimiento(b, self.jefe, self.hoy, "", None))
        # un gasto registrado en Caja o en Gastos con «¿De qué equipo?» también cuenta
        b2 = bs.registrar(self.jefe, bs.YA_LO_TENIA, "Amasadora", self.hoy - timedelta(days=400), D("3000"), 8, mantener_cada=6)
        gasto_fuera_de_caja(D("40"), "Faja", self.jefe, MovimientoCaja.Categoria.GASTO, self.hoy - timedelta(days=2), bien=b2)
        b2.refresh_from_db()
        self.assertEqual(b2.revisado_en, self.hoy - timedelta(days=2))
        # un pago a proveedor no se liga a un equipo
        p = gasto_fuera_de_caja(D("10"), "Harina", self.jefe, MovimientoCaja.Categoria.PROVEEDOR, bien=b2)
        self.assertIsNone(p.bien)

    def test_registrado_hoy_no_aparece_atrasado(self):
        bs.registrar(self.jefe, bs.YA_LO_TENIA, "Compresora", self.hoy - timedelta(days=2000), D("2500"), 8, mantener_cada=6)
        self.assertEqual(bs.por_revisar(self.hoy), [])

    def test_baja_con_venta_y_anular(self):
        s = abrir(self.jefe, D("0"))
        b = bs.registrar(self.jefe, bs.FUERA, "Congeladora", self.hoy, D("2000"), 8)
        bs.dar_de_baja(b, self.jefe, Bien.Baja.VENDIDO, "A un vecino", D("700"), a_mi_caja=True)
        b.refresh_from_db()
        self.assertFalse(b.activo)
        self.assertEqual((bs.valor(b), bs.total()), (D("0"), D("0")))
        self.assertEqual(calcular(s)["esperado"], D("700"))
        self.assertEqual(gastos(self.hoy, self.hoy)["operativos"], D("0"))  # la venta no es gasto ni resta
        with self.assertRaises(CajaError):
            bs.dar_de_baja(b, self.jefe, Bien.Baja.OTRO)
        # anular: el pago fuera de caja también se anula; desde Gastos no se puede anular suelto
        b2 = bs.registrar(self.jefe, bs.FUERA, "Error", self.hoy, D("300"), 3)
        with self.assertRaisesMessage(CajaError, "Bienes del negocio"):
            anular_gasto(bs.compra(b2), self.jefe, "x")
        self.assertIsNone(bs.anular(b2, self.jefe, "Se registró dos veces"))
        self.assertTrue(bs.compra(b2).anulado)
        self.assertEqual(gastos(self.hoy, self.hoy)["bienes"], D("2000"))
        # pagado de una caja: queda en su cierre y se avisa
        b3 = bs.registrar(self.jefe, bs.DE_MI_CAJA, "Error 2", self.hoy, D("50"), 3)
        self.assertEqual(bs.anular(b3, self.jefe, "error"), s)
        # con mantenimientos no se anula: se da de baja
        b4 = bs.registrar(self.jefe, bs.YA_LO_TENIA, "Lavadora", self.hoy, D("1500"), 5)
        bs.mantenimiento(b4, self.jefe, self.hoy, "", D("30"))
        with self.assertRaisesMessage(CajaError, "dalo de baja"):
            bs.anular(b4, self.jefe, "x")

    def test_pantallas(self):
        self.client.force_login(self.jefe)
        abrir(self.jefe, D("6000"))  # de la caja no sale más efectivo del que hay
        r = self.client.post(reverse("caja:bien_nuevo"), {"nombre": "Trotadora 3", "fecha_compra": self.hoy.isoformat(), "costo": "5000",
                                                         "pago": "caja", "vida_anios": "5", "mantener_cada": "3"})
        b = Bien.objects.get()
        self.assertRedirects(r, reverse("caja:bien", args=[b.pk]))
        r = self.client.get(reverse("caja:bienes"))
        self.assertContains(r, "Trotadora 3")
        self.assertContains(r, "Bienes del negocio")  # en el menú
        r = self.client.post(reverse("caja:bien_mantenimiento", args=[b.pk]),
                             {"fecha": self.hoy.isoformat(), "monto": "80", "pago": "fuera", "detalle": "Faja"})
        self.assertContains(self.client.get(reverse("caja:bien", args=[b.pk])), "Mantenimiento: Trotadora 3 – Faja")
        self.assertEqual(self.client.get(reverse("caja:bienes") + "?excel=1").status_code, 200)
        # editar: con pago, el costo y la fecha no se cambian
        r = self.client.get(reverse("caja:bien_editar", args=[b.pk]))
        self.assertNotContains(r, 'name="costo"')
        # en Caja → Sacar dinero se elige el equipo
        s = bs.compra(b).sesion
        self.assertContains(self.client.get(reverse("caja:egreso", args=[s.pk])), "¿De qué equipo?")
        r = self.client.post(reverse("caja:bien_baja", args=[b.pk]), {"motivo": "MAL", "detalle": "Motor quemado"})
        b.refresh_from_db()
        self.assertEqual(b.baja_motivo, "MAL")
        self.assertContains(self.client.get(reverse("caja:bienes") + "?ver=bajas"), "Trotadora 3")

    def test_inicio_avisa(self):
        bs.registrar(self.jefe, bs.YA_LO_TENIA, "Horno", self.hoy - timedelta(days=800), D("9000"), 10, mantener_cada=3,
                     revisado_en=self.hoy - timedelta(days=120))
        self.client.force_login(self.jefe)
        self.assertContains(self.client.get("/"), "Toca mantenimiento: Horno")

    def test_apagada(self):
        a = Ajustes.cargar()
        a.funciones_inactivas = list(a.funciones_inactivas or []) + ["bienes"]
        a.save()
        bs.registrar(self.jefe, bs.YA_LO_TENIA, "Horno", self.hoy, D("9000"), 10)
        self.client.force_login(self.jefe)
        self.assertEqual(self.client.get(reverse("caja:bienes")).status_code, 404)
        self.assertNotContains(self.client.get("/"), "Bienes del negocio")
        from reportes.finanzas import valor_hoy

        self.assertEqual(valor_hoy()["bienes"], D("0"))  # apagada no suma al capital
        s = abrir(self.jefe, D("10"))
        self.assertNotContains(self.client.get(reverse("caja:egreso", args=[s.pk])), "¿De qué equipo?")
