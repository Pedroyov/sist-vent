from decimal import Decimal

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from core.models import Ajustes

from .forms import ProductoForm
from .models import Almacen, Producto, Seccion
from .servicios import asegurar_variante_unica


class UbicacionesTests(TestCase):
    def setUp(self):
        Ajustes.objects.update_or_create(pk=1, defaults={"funciones_inactivas": [], "modulos_inactivos": []})
        self.admin = User.objects.create_user("admin", password="x-clave-123", is_superuser=True)
        self.client.force_login(self.admin)

    def _post(self, **d):
        return self.client.post(reverse("productos:ubicaciones"), d, follow=True)

    def test_almacenes_y_secciones(self):
        self._post(accion="almacen", nombre="  Tienda ")
        a = Almacen.objects.get()
        self.assertEqual(a.nombre, "Tienda")
        self.assertEqual(str(a.secciones.get()), "Tienda")  # sin sección
        self._post(accion="seccion", almacen=a.pk, nombre="Estante 3")
        self.assertTrue(Seccion.objects.filter(almacen=a, nombre="Estante 3").exists())
        r = self._post(accion="seccion", almacen=a.pk, nombre="Estante 3")
        self.assertContains(r, "Ya existe")
        r = self._post(accion="almacen", nombre="")
        self.assertContains(r, "Escribe el nombre")
        s = Seccion.objects.get(nombre="Estante 3")
        self._post(accion="seccion", pk=s.pk, nombre="Estante 4")  # sin «activo»: deja de usarse
        s.refresh_from_db()
        self.assertEqual((s.nombre, s.activa), ("Estante 4", False))
        r = self.client.get(reverse("productos:ubicaciones"))
        self.assertContains(r, "Tienda")

    def test_producto_en_varios_lugares_y_filtro(self):
        a = Almacen.objects.create(nombre="Depósito")
        s1 = Seccion.objects.create(almacen=a, nombre="Pasillo 1")
        s2 = Seccion.objects.create(almacen=Almacen.objects.create(nombre="Tienda"), nombre="Vitrina")
        f = ProductoForm({"nombre": "Lapicero", "tipo": "P", "precio": "1.50", "unidad": "UND", "maneja_stock": "on", "activo": "on",
                          "ubicaciones": [s1.pk, s2.pk]}, initial={})
        self.assertIn("ubicaciones", f.fields)
        self.assertTrue(f.is_valid(), f.errors)
        p = f.save()
        asegurar_variante_unica(p)
        self.assertEqual(set(p.ubicaciones.all()), {s1, s2})
        otro = Producto.objects.create(nombre="Borrador", precio=Decimal("1"))
        asegurar_variante_unica(otro)
        lista = reverse("productos:lista")
        r = self.client.get(lista, {"ub": s1.pk})
        self.assertContains(r, "Lapicero")
        self.assertNotContains(r, "Borrador")
        r = self.client.get(lista, {"ub": f"a{a.pk}"})
        self.assertContains(r, "Lapicero")
        r = self.client.get(lista, {"ub": "sin"})
        self.assertContains(r, "Borrador")
        self.assertNotContains(r, "Lapicero")
        r = self.client.get(reverse("productos:detalle", args=[p.pk]))
        self.assertContains(r, "Depósito · Pasillo 1")
        r = self.client.get(reverse("productos:exportar"))
        self.assertEqual(r.status_code, 200)

    def test_apagado_no_se_ve(self):
        Ajustes.objects.filter(pk=1).update(funciones_inactivas=["ubicaciones"])
        self.assertNotIn("ubicaciones", ProductoForm().fields)
        r = self.client.get(reverse("productos:lista"))
        self.assertNotContains(r, "Almacenes")
