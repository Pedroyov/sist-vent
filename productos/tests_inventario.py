from datetime import timedelta
from decimal import Decimal

from django.contrib.auth.models import Group, User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.models import Ajustes

from . import inventario as inv
from .models import Almacen, Categoria, MovimientoStock, Producto, Seccion, TomaInventario
from .servicios import asegurar_variante_unica, mover_stock

D = Decimal
T = MovimientoStock.Tipo


class Base(TestCase):
    def setUp(self):
        Ajustes.objects.update_or_create(pk=1, defaults={"funciones_inactivas": [], "modulos_inactivos": []})
        self.jefe = User.objects.create_user("jefe", password="x-clave-123", is_superuser=True)
        self.rosa = User.objects.create_user("rosa", password="x-clave-123")
        self.rosa.groups.add(Group.objects.get(name="Vendedor"))
        self.luis = User.objects.create_user("luis", password="x-clave-123")
        self.luis.groups.add(Group.objects.get(name="Cajero"))
        self.utiles = Categoria.objects.create(nombre="Útiles")
        self.cuaderno = self._producto("Cuaderno", 20, costo="3.00", cat=self.utiles, codigo="775001")
        self.lapiz = self._producto("Lápiz", 50, costo="0.50", cat=self.utiles)
        self.gaseosa = self._producto("Gaseosa", 10, costo="2.00")

    def _producto(self, nombre, stock, costo=None, cat=None, codigo=""):
        p = Producto.objects.create(nombre=nombre, precio=D("5"), costo=D(costo) if costo else None, categoria=cat)
        v = asegurar_variante_unica(p)
        if codigo:
            v.codigo = codigo
            v.save(update_fields=["codigo"])
        mover_stock(v, stock, T.INICIAL)
        return v

    def stock(self, v):
        v.refresh_from_db()
        return v.stock


class TomaTests(Base):
    def test_flujo_completo_respeta_lo_vendido(self):
        self.client.force_login(self.jefe)
        r = self.client.post(reverse("productos:tomas"), {"nombre": "Diciembre", "categoria": self.utiles.pk})
        t = TomaInventario.objects.get()
        self.assertRedirects(r, reverse("productos:toma", args=[t.pk]))
        self.assertEqual(t.alcance, "Útiles")
        # Rosa (vendedora) cuenta desde su celular: por código y por nombre
        self.client.force_login(self.rosa)
        r = self.client.get(reverse("productos:toma", args=[t.pk]), {"q": "775001"})
        self.assertContains(r, "Cuántos hay")
        self.assertNotContains(r, "Sistema 20")  # cuenta a ciegas: no ve cuánto dice el sistema
        self.client.post(reverse("productos:toma", args=[t.pk]), {"accion": "contar", "variante": self.cuaderno.pk, "cantidad": "12", "lugar": "Tienda"})
        # se vende 2 mientras cuentan en el depósito
        mover_stock(self.cuaderno, -2, T.VENTA)
        self.client.force_login(self.luis)
        self.client.post(reverse("productos:toma", args=[t.pk]), {"accion": "contar", "variante": self.cuaderno.pk, "cantidad": "5", "lugar": "Depósito"})
        self.client.post(reverse("productos:toma", args=[t.pk]), {"accion": "contar", "variante": self.lapiz.pk, "cantidad": "50"})
        # Luis no puede corregir lo de Rosa
        c_rosa = t.conteos.get(usuario=self.rosa)
        r = self.client.post(reverse("productos:toma", args=[t.pk]), {"accion": "corregir", "conteo": c_rosa.pk, "cantidad": "99"}, follow=True)
        self.assertContains(r, "Solo quien lo contó")
        self.assertEqual(self.client.get(reverse("productos:toma_revisar", args=[t.pk])).status_code, 403)
        # Revisión: sistema al primer conteo = 20; contado 12 + 5 = 17 → faltan 3 (S/ 9.00); lápiz coincide
        self.client.force_login(self.jefe)
        r = self.client.get(reverse("productos:toma_revisar", args=[t.pk]))
        self.assertEqual((r.context["r"]["con_diferencia"], r.context["r"]["faltante"]), (1, D("9.00")))
        self.assertNotIn(self.gaseosa.pk, [f["vid"] for f in r.context["r"]["filas"]])  # fuera de la categoría
        self.assertEqual(self.client.get(reverse("productos:toma_revisar", args=[t.pk]), {"formato": "a4"}).status_code, 200)
        self.assertEqual(self.client.get(reverse("productos:toma_revisar", args=[t.pk]), {"excel": "1"}).status_code, 200)
        self.client.post(reverse("productos:toma_revisar", args=[t.pk]), {"accion": "aplicar"})
        t.refresh_from_db()
        self.assertEqual((t.estado, t.faltante, t.cerrada_por), (TomaInventario.Estado.APLICADA, D("9.00"), self.jefe))
        # stock: 20 − 2 vendidos − 3 que faltaban = 15 (y no 17: lo vendido se respeta)
        self.assertEqual(self.stock(self.cuaderno), D("15"))
        self.assertEqual(self.stock(self.lapiz), D("50"))
        m = MovimientoStock.objects.get(tipo=T.AJUSTE)
        self.assertEqual((m.cantidad, m.referencia), (D("-3"), f"Toma {t.pk}"))
        # aplicada: ya no se cuenta ni se aplica otra vez
        with self.assertRaises(inv.TomaInvalida):
            inv.contar(t, self.lapiz, 1, self.jefe)
        with self.assertRaises(inv.TomaInvalida):
            inv.aplicar(t, self.jefe)
        self.assertEqual(MovimientoStock.objects.filter(tipo=T.AJUSTE).count(), 1)
        # el resultado queda fijo aunque cambie el costo
        Producto.objects.filter(pk=self.cuaderno.producto_id).update(costo=D("100"))
        self.assertEqual(inv.resumen(t)["faltante"], D("9.00"))
        r = self.client.get(reverse("reportes:seccion", args=["inventario"]), {"p": "hoy"})
        self.assertContains(r, "Tomas de inventario aplicadas")

    def test_no_contados_a_cero_y_correcciones(self):
        t = inv.crear("Todo", self.jefe)
        c = inv.contar(t, self.cuaderno, "21", self.rosa)
        inv.corregir(c, "19", self.rosa)
        otro = inv.contar(t, self.lapiz, "3", self.rosa)
        inv.quitar(otro, self.jefe, ajusta=True)
        with self.assertRaises(inv.TomaInvalida):
            inv.contar(t, self.lapiz, "-1", self.rosa)
        with self.assertRaises(inv.TomaInvalida):
            inv.contar(t, self.lapiz, "abc", self.rosa)
        r = inv.resumen(t)
        self.assertEqual((r["contados"], r["no_contados"], r["con_diferencia"]), (1, 2, 1))
        self.assertEqual(inv.resumen(t, no_contados_a_cero=True)["con_diferencia"], 3)
        mover_stock(self.gaseosa, 4, T.INGRESO)  # llega mercadería antes de aplicar: igual queda en 0
        inv.aplicar(t, self.jefe, no_contados_a_cero=True)
        self.assertEqual((self.stock(self.cuaderno), self.stock(self.lapiz), self.stock(self.gaseosa)), (D("19"), D("0"), D("0")))

    def test_cancelar_y_alcance_por_seccion(self):
        a = Almacen.objects.create(nombre="Depósito")
        s = Seccion.objects.create(almacen=a, nombre="Pasillo A")
        self.gaseosa.producto.ubicaciones.add(s)
        t = inv.crear("Pasillo", self.jefe, seccion=s)
        self.assertEqual((t.almacen, list(inv.del_alcance(t))), (a, [self.gaseosa]))
        with self.assertRaises(inv.TomaInvalida):
            inv.cancelar(t, self.jefe, "  ")
        with self.assertRaises(inv.TomaInvalida):
            inv.aplicar(t, self.jefe)  # nada contado
        self.client.force_login(self.jefe)
        self.client.post(reverse("productos:toma_revisar", args=[t.pk]), {"accion": "cancelar", "motivo": "Se contó mal"})
        t.refresh_from_db()
        self.assertEqual((t.estado, t.motivo), (TomaInventario.Estado.CANCELADA, "Se contó mal"))
        self.assertFalse(MovimientoStock.objects.filter(tipo=T.AJUSTE).exists())
        r = self.client.get(reverse("productos:tomas"))
        self.assertContains(r, "Cancelada")
        with self.assertRaises(inv.TomaInvalida):
            inv.crear("  ", self.jefe)

    def test_vendedor_no_abre_tomas(self):
        self.client.force_login(self.rosa)
        self.assertEqual(self.client.post(reverse("productos:tomas"), {"nombre": "X"}).status_code, 403)
        self.assertContains(self.client.get(reverse("productos:tomas")), "No hay ninguna toma abierta")
        sin_permiso = User.objects.create_user("mozo", password="x-clave-123")
        sin_permiso.groups.add(Group.objects.get(name="Mozo"))
        self.client.force_login(sin_permiso)
        self.assertEqual(self.client.get(reverse("productos:tomas")).status_code, 403)


class SinMovimientoTests(Base):
    def test_lo_parado_y_su_valor(self):
        hace = lambda d: timezone.now() - timedelta(days=d)
        # cuaderno: última venta hace 100 días; lápiz: vendió ayer; gaseosa: nunca se vendió y llegó hace 200 días
        m = mover_stock(self.cuaderno, -1, T.VENTA)
        MovimientoStock.objects.filter(pk=m.pk).update(fecha=hace(100))
        mover_stock(self.lapiz, -1, T.VENTA)
        MovimientoStock.objects.filter(variante=self.gaseosa).update(fecha=hace(200))
        nuevo = self._producto("Recién llegado", 5, costo="1.00")  # nunca se vendió, pero llegó hoy
        self.client.force_login(self.jefe)
        r = self.client.get(reverse("productos:sin_movimiento"), {"dias": "90"})
        filas = r.context["filas"]
        self.assertEqual({v.pk for v in filas}, {self.cuaderno.pk, self.gaseosa.pk})
        self.assertNotIn(nuevo.pk, {v.pk for v in filas})
        self.assertEqual(r.context["valor"], D("19") * D("3.00") + D("10") * D("2.00"))
        r = self.client.get(reverse("productos:sin_movimiento"), {"dias": "180"})
        self.assertEqual([v.pk for v in r.context["filas"]], [self.gaseosa.pk])
        self.assertEqual(self.client.get(reverse("productos:sin_movimiento"), {"excel": "1"}).status_code, 200)


class KardexTests(Base):
    def test_kardex_a4_y_filtro_de_fechas(self):
        m = mover_stock(self.cuaderno, 5, T.INGRESO, referencia="F001-9")
        viejo = mover_stock(self.cuaderno, -1, T.SALIDA, nota="Se mojó")
        MovimientoStock.objects.filter(pk=viejo.pk).update(fecha=timezone.now() - timedelta(days=40))
        self.client.force_login(self.jefe)
        r = self.client.get(reverse("productos:kardex_a4", args=[self.cuaderno.producto_id]))
        self.assertContains(r, "F001-9")
        self.assertNotContains(r, "Se mojó")
        hoy = timezone.localdate()
        r = self.client.get(reverse("productos:kardex_a4", args=[self.cuaderno.producto_id]),
                            {"desde": (hoy - timedelta(days=60)).isoformat(), "hasta": hoy.isoformat()})
        self.assertContains(r, "Se mojó")
        # la lista de movimientos ahora sí filtra por fechas
        r = self.client.get(reverse("productos:kardex"), {"desde": hoy.isoformat()})
        self.assertNotIn(viejo.pk, [x.pk for x in r.context["pagina"]])
        self.assertIn(m.pk, [x.pk for x in r.context["pagina"]])
        r = self.client.get(reverse("productos:kardex"), {"desde": "ayer"})
        self.assertEqual(r.status_code, 200)


class SinPisarTests(Base):
    def _datos(self, form_html, **cambios):
        import re

        huella = re.search(r'name="huella_ficha" value="([^"]*)"', form_html).group(1)
        p = self.cuaderno.producto
        datos = {"nombre": p.nombre, "tipo": "P", "precio": "5", "costo": "3.00", "unidad": "UND", "maneja_stock": "on", "activo": "on",
                 "categoria": self.utiles.pk, "stock_minimo": "0", "huella_ficha": huella}
        datos.update(cambios)
        return datos

    def test_avisa_si_otro_cambio_la_ficha(self):
        self.client.force_login(self.jefe)
        url = reverse("productos:editar", args=[self.cuaderno.producto_id])
        html = self.client.get(url).content.decode()
        mio = self._datos(html, nombre="Cuaderno A4")
        # mientras tanto, otra persona cambia el precio
        Producto.objects.filter(pk=self.cuaderno.producto_id).update(precio=D("6.50"))
        r = self.client.post(url, mio)
        self.assertContains(r, "otra persona guardó cambios")
        self.assertContains(r, "precio de venta")
        self.assertEqual(Producto.objects.get(pk=self.cuaderno.producto_id).nombre, "Cuaderno")
        # Guardar otra vez (con la huella nueva que trae el formulario) confirma
        r2 = self.client.post(url, self._datos(r.content.decode(), nombre="Cuaderno A4"))
        self.assertEqual(r2.status_code, 302)
        self.assertEqual(Producto.objects.get(pk=self.cuaderno.producto_id).nombre, "Cuaderno A4")
        # sin cambios de otro, guarda directo
        html = self.client.get(url).content.decode()
        self.assertEqual(self.client.post(url, self._datos(html, nombre="Cuaderno A5", precio="5")).status_code, 302)

    def test_clientes_y_proveedores(self):
        from clientes.forms import ClienteForm
        from clientes.models import Cliente
        from compras.forms import ProveedorForm
        from compras.models import Proveedor

        c = Cliente.objects.create(nombre="Ana", telefono="987654321")
        huella = ClienteForm(instance=c)["huella_ficha"].value()
        Cliente.objects.filter(pk=c.pk).update(telefono="912345678")
        f = ClienteForm({"tipo_documento": c.tipo_documento, "nombre": "Ana María", "telefono": "987654321", "limite_credito": "0",
                         "activo": "on", "huella_ficha": huella}, instance=Cliente.objects.get(pk=c.pk))
        self.assertFalse(f.is_valid())
        self.assertIn("celular" if "celular" in str(f.non_field_errors()) else "tel", str(f.non_field_errors()).lower())
        p = Proveedor.objects.create(nombre="Distribuidora")
        f = ProveedorForm({"nombre": "Distribuidora SAC", "plazo": "0", "activo": "on"}, instance=p)  # sin huella: no revisa
        self.assertTrue(f.is_valid(), f.errors)
