"""El Manual de usuario dentro del sistema y el enlace desde el «?» de cada pantalla."""
from django.contrib.auth.models import Group, User
from django.test import TestCase
from django.urls import reverse

from core.management.commands.generar_manual import id_seccion
from core.models import Ajustes


class ManualTests(TestCase):
    def setUp(self):
        Ajustes.objects.update_or_create(pk=1, defaults={"modulos_inactivos": []})
        u = User.objects.create_user("cajero", password="x-clave-123")
        u.groups.add(Group.objects.get(name="Cajero"))
        self.client.force_login(u)

    def test_manual_y_enlace_desde_la_ayuda(self):
        self.assertEqual((id_seccion("6.3"), id_seccion("6."), id_seccion("10")), ("s-6-3", "s-6", "s-10"))
        r = self.client.get(reverse("core:manual"))
        self.assertContains(r, 'id="s-6-3"')  # cada sección con su ancla
        self.assertContains(r, 'href="#s-7-2"')  # el índice
        self.assertContains(r, "buscar-manual")
        self.assertContains(r, "Imprimir o guardar PDF")
        self.assertContains(self.client.get(reverse("core:inicio") + "?inicio=1"), reverse("core:manual"))  # en el menú del usuario
        self.assertContains(self.client.get(reverse("caja:mi_caja")), reverse("core:manual") + "#s-6-1")
        self.client.logout()
        self.assertEqual(self.client.get(reverse("core:manual")).status_code, 302)


class ManualPorNegocioTests(TestCase):
    """Solo sale lo que el negocio usa: un gimnasio no ve Mesas ni Cocina; si enciende Delivery, aparece."""

    def test_gimnasio(self):
        Ajustes.objects.update_or_create(pk=1, defaults={"modulos_inactivos": ["mesas", "cocina", "delivery", "reservas", "citas"],
                                                         "funciones_inactivas": ["menu", "agotados", "combos"]})
        u = User.objects.create_user("jefe", password="x-clave-123")
        u.groups.add(Group.objects.get(name="Administración"))
        self.client.force_login(u)
        r = self.client.get(reverse("core:manual"))
        for no in ('id="s-8"', 'id="s-10"', 'id="s-11"', 'id="s-5"', 'id="s-4-10"', 'href="#s-8"', 'id="s-3-4"'):
            self.assertNotContains(r, no)
        self.assertNotContains(r, 'id="s-1"')  # la parte 1 (la demo, cómo leer el manual) solo está en el Word
        for si in ('id="s-2"', 'id="s-15"', 'id="s-6-3"', 'id="s-12"', 'id="s-13-9"', 'id="s-20"'):
            self.assertContains(r, si)
        a = Ajustes.cargar()
        a.modulos_inactivos = ["mesas", "cocina", "reservas", "citas"]
        a.save()
        self.assertContains(self.client.get(reverse("core:manual")), 'id="s-11"')

    def test_filtrar_respeta_secciones_anidadas(self):
        from core.manual_filtro import filtrar

        html = ('<section id="s-1" class="level1"><h1>1</h1><section id="s-1-1" class="level2"><h2>1.1</h2></section></section>'
                '<section id="s-2" class="level1"><h1>2</h1><section id="s-2-1" class="level2"><h2>2.1</h2></section>'
                '<section id="s-2-2" class="level2"><h2>2.2</h2></section></section>')
        indice = [{"id": "s-1"}, {"id": "s-1-1"}, {"id": "s-2"}, {"id": "s-2-1"}, {"id": "s-2-2"}]
        h, i = filtrar(html, indice, {"s-1", "s-2-1"})
        self.assertEqual(h, '<section id="s-2" class="level1"><h1>2</h1><section id="s-2-2" class="level2"><h2>2.2</h2></section></section>')
        self.assertEqual([e["id"] for e in i], ["s-2", "s-2-2"])


    def test_capturas_del_rubro(self):
        from django.conf import settings

        from core.manual_filtro import capturas_del_rubro

        b = settings.STATIC_URL + "manual/capturas/"
        html = f'<img src="{b}41_vender.jpg" width="760" height="455" loading="lazy"><img src="{b}20_mi_caja.jpg" width="760" height="594">'
        h = capturas_del_rubro(html, "ACA", {"ACA": {"41_vender": [760, 460]}})
        self.assertIn(f'src="{b}aca/41_vender.jpg" width="760" height="460"', h)
        self.assertIn(f'src="{b}20_mi_caja.jpg" width="760" height="594"', h)  # sin la propia: la de siempre
        self.assertEqual(capturas_del_rubro(html, "TIE", {"ACA": {"41_vender": [1, 1]}}), html)
        self.assertIn("capturas/aca/41_vender.jpg", capturas_del_rubro(html, "GIM", {"ACA": {"41_vender": [760, 460]}}))  # el gimnasio usa las suyas


class PantallaDeTrabajoTests(TestCase):
    """El cajero o la recepción van a su pantalla de trabajo; el dueño se queda en el Inicio; tras cobrar, «Volver a …»."""

    def _usuario(self, rol):
        u = User.objects.create_user(f"u{rol}", password="x-clave-123")
        u.groups.add(Group.objects.get(name=rol))
        self.client.force_login(u)
        return u

    def _rubro(self, rubro):
        a = Ajustes.cargar()
        a.rubro, a.modulos_inactivos, a.funciones_inactivas = rubro, [], []
        a.save()

    def test_segun_el_negocio(self):
        from core.pantalla import pantalla_trabajo

        u = self._usuario("Cajero")
        for rubro, url in (("TIE", reverse("ventas:pos")), ("RES", reverse("mesas:mapa")), ("PEL", reverse("citas:ahora")),
                           ("ACA", reverse("cobranzas:ingreso"))):
            self._rubro(rubro)
            self.assertEqual(pantalla_trabajo(u)[0], url, rubro)
        self.assertRedirects(self.client.get(reverse("core:inicio")), reverse("cobranzas:ingreso"), fetch_redirect_response=False)
        self.assertEqual(self.client.get(reverse("core:inicio") + "?inicio=1").status_code, 200)  # el Inicio sigue a mano

    def test_el_dueno_se_queda_en_el_inicio(self):
        self._rubro("PEL")
        self._usuario("Administración")
        self.assertEqual(self.client.get(reverse("core:inicio")).status_code, 200)
