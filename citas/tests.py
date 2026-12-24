from datetime import datetime, time, timedelta
from decimal import Decimal

from django.contrib.auth.models import Group, User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.models import Ajustes, PermisosRol
from productos.models import Producto
from productos.servicios import asegurar_variante_unica

from personal.models import Persona

from .models import Ausencia, Cita, Config, Horario
from clientes.servicios import historial

from .servicios import (CitaError, Dia, a_esa_hora, agendar, atender, cancelar, no_vino, cerrar_pasadas, m, mensaje_cita, mensaje_horarios,
                        mis_horarios, proximos, reabrir)

D = Decimal


def _proximo(dia_semana):
    """La próxima fecha (desde mañana) que cae en ese día de la semana (0 = lunes)."""
    f = timezone.localdate() + timedelta(days=1)
    while f.weekday() != dia_semana:
        f += timedelta(days=1)
    return f


class Base(TestCase):
    def setUp(self):
        Ajustes.objects.update_or_create(pk=1, defaults={"modulos_inactivos": [], "rubro": "PEL", "nombre": "Salón Bella"})
        Config.objects.update_or_create(pk=1, defaults={"intervalo": 15, "duracion": 30})
        self.cajero = User.objects.create_user("cajero", password="x-clave-123")
        self.cajero.groups.add(Group.objects.get(name="Cajero"))
        self.u_carla = User.objects.create_user("carla", password="x-clave-123")
        self.u_carla.groups.add(Group.objects.get(name="Profesional"))
        corte = Producto.objects.create(nombre="Corte", tipo=Producto.Tipo.SERVICIO, precio=D("25"), maneja_stock=False, duracion_min=30)
        tinte = Producto.objects.create(nombre="Tinte", tipo=Producto.Tipo.SERVICIO, precio=D("90"), maneja_stock=False, duracion_min=120)
        uñas = Producto.objects.create(nombre="Manicure", tipo=Producto.Tipo.SERVICIO, precio=D("20"), maneja_stock=False, duracion_min=40)
        self.corte, self.tinte, self.manicure = (asegurar_variante_unica(p) for p in (corte, tinte, uñas))
        self.carla = Persona.objects.create(nombre="Carla", usuario=self.u_carla)
        self.carla.servicios.set([corte, tinte])
        self.ana = Persona.objects.create(nombre="Ana")
        self.ana.servicios.set([uñas, corte])
        for p in (self.carla, self.ana):
            for d in range(6):
                Horario.objects.create(profesional=p, dia=d, entrada=time(9), salida=time(18), descanso_desde=time(13), descanso_hasta=time(14))
        self.lunes = _proximo(0)

    def cita(self, prof, hora, servicio=None, fecha=None, **kw):
        servicio = servicio or self.corte
        return agendar(self.cajero, profesional=prof, fecha=fecha or self.lunes, inicio=hora, duracion=servicio.producto.duracion_min,
                       servicio=servicio, nombre=kw.pop("nombre", "Carmen"), telefono=kw.pop("telefono", "987001122"), **kw)


class HorariosTests(Base):
    def test_libres_con_refrigerio_ausencia_y_citas(self):
        dia = Dia(self.lunes)
        self.assertEqual(dia.libres(self.carla), [(9 * 60, 13 * 60), (14 * 60, 18 * 60)])
        self.cita(self.carla, time(10))
        Ausencia.objects.create(profesional=self.carla, desde=self.lunes, hasta=self.lunes, hora_desde=time(16), hora_hasta=time(18), motivo="Permiso")
        dia = Dia(self.lunes)
        self.assertEqual(dia.libres(self.carla), [(9 * 60, 10 * 60), (10 * 60 + 30, 13 * 60), (14 * 60, 16 * 60)])
        # un tinte de 2 horas solo cabe donde hay 2 horas seguidas
        self.assertEqual(dia.horarios_libres(self.carla, 120, 15), [10 * 60 + 30, 10 * 60 + 45, 11 * 60, 14 * 60])
        self.assertEqual(Dia(self.lunes + timedelta(days=6)).libres(self.carla), [])  # domingo no trabaja

    def test_vacaciones(self):
        Ausencia.objects.create(profesional=self.carla, desde=self.lunes, hasta=self.lunes + timedelta(days=2), motivo="Vacaciones")
        dia = Dia(self.lunes)
        self.assertEqual(dia.libres(self.carla), [])
        self.assertEqual(dia.ausencia(self.carla).motivo, "Vacaciones")
        with self.assertRaisesMessage(CitaError, "no está libre"):
            self.cita(self.carla, time(10))

    def test_ocupada_recomienda_proxima_hora_y_otra_persona(self):
        self.cita(self.carla, time(9))
        with self.assertRaisesMessage(CitaError, "Carla no está libre"):
            self.cita(self.carla, time(9, 15), nombre="Otra")
        prox = proximos(self.carla, 30, self.lunes, m(time(9)), n=3)
        self.assertEqual(prox[0], (self.lunes, 9 * 60 + 30))
        otros = a_esa_hora(self.lunes, 9 * 60, 30, self.corte, sin=self.carla)
        self.assertEqual(otros, [(self.ana, 9 * 60)])
        self.assertEqual(a_esa_hora(self.lunes, 9 * 60, 120, self.tinte, sin=self.carla), [])  # Ana no hace tintes
        # quien gestiona puede agendar igual (cruzada)
        self.cita(self.carla, time(9, 15), nombre="Otra", forzar=True)

    def test_servicio_que_no_hace(self):
        with self.assertRaisesMessage(CitaError, "no hace"):
            self.cita(self.ana, time(10), servicio=self.tinte)

    def test_estados_y_reabrir(self):
        c = self.cita(self.carla, time(11))
        cancelar(c, self.cajero)
        otra = self.cita(self.carla, time(11), nombre="Otra")  # el horario quedó libre
        with self.assertRaisesMessage(CitaError, "ya se ocupó"):
            reabrir(c, self.cajero)
        atender(otra, self.cajero)
        reabrir(otra, self.cajero)
        self.assertEqual(otra.estado, Cita.Estado.CONFIRMADA)
        vieja = Cita.objects.create(fecha=timezone.localdate() - timedelta(days=1), inicio=time(9), fin=time(9, 30), profesional=self.ana,
                                    nombre="Ayer", creada_por=self.cajero)
        self.assertEqual(cerrar_pasadas(), 1)
        vieja.refresh_from_db()
        self.assertEqual(vieja.estado, Cita.Estado.NO_VINO)

    def test_preferido_y_mensajes(self):
        for i, d in enumerate((self.lunes, self.lunes + timedelta(days=1), self.lunes + timedelta(days=2))):
            atender(self.cita(self.carla if i < 2 else self.ana, time(10), fecha=d), self.cajero)
        h = historial("987 001 122")
        self.assertEqual((h["nombre"], h["citas"], h["preferido"]["nombre"], h["preferido"]["veces"]), ("Carmen", 3, "Carla", 2))
        c = self.cita(self.carla, time(15), nombre="Lucía", telefono="986")
        self.assertIn("con Carla en Salón Bella", mensaje_cita(c))
        self.assertIn("3:00 pm", mensaje_cita(c))
        texto = mensaje_horarios(self.carla, desde=self.lunes, dias=1)
        self.assertIn("9:00 am a 10:00 am", texto)
        self.assertIn("— Carla", texto)
        self.assertIn("*" + ("Hoy" if self.lunes == timezone.localdate() else "Mañana" if self.lunes == timezone.localdate() + timedelta(days=1) else "Lunes"), texto)
        self.assertEqual(mis_horarios(self.carla, desde=self.lunes, dias=1)[0][1][0], (9 * 60, 10 * 60))


class VistasTests(Base):
    def test_modulo_y_rol(self):
        from core.models import modulos_inactivos_iniciales

        self.assertIn("citas", modulos_inactivos_iniciales())
        self.assertIn("citas.mi_agenda", PermisosRol.objects.get(grupo__name="Profesional").permisos)

    def test_agenda_y_nueva_cita(self):
        self.client.force_login(self.cajero)
        self.cita(self.carla, time(10))
        resp = self.client.get(reverse("citas:agenda"), {"fecha": self.lunes.isoformat()})
        self.assertContains(resp, "agenda-cita")
        self.assertContains(resp, "Carmen")
        panel = self.client.get(reverse("citas:horarios"), {"servicio": self.corte.pk, "profesional": self.carla.pk,
                                                             "fecha": self.lunes.isoformat(), "hora": "10:00"})
        self.assertContains(panel, "Carla no está libre")
        self.assertContains(panel, "O a esa hora con")
        resp = self.client.post(reverse("citas:nueva"), {"servicio": self.corte.pk, "profesional": self.ana.pk, "fecha": self.lunes.isoformat(),
                                                         "hora": "10:00", "nombre": "Lucía", "telefono": "986002233"})
        c = Cita.objects.get(nombre="Lucía")
        self.assertRedirects(resp, reverse("citas:detalle", args=[c.pk]) + "?nueva=1", fetch_redirect_response=False)
        self.assertEqual((c.inicio, c.fin, c.servicio_nombre), (time(10), time(10, 30), "Corte"))
        # Atender y cobrar: lleva a Vender con el servicio
        resp = self.client.post(reverse("citas:accion", args=[c.pk, "atender"]), {"cobrar": "1"})
        self.assertRedirects(resp, f"{reverse('ventas:pos')}?citas={c.pk}", fetch_redirect_response=False)

    def test_profesional_ve_su_agenda_y_no_la_de_otros(self):
        mia = self.cita(self.carla, time(10))
        ajena = self.cita(self.ana, time(10), nombre="Otra")
        self.client.force_login(self.u_carla)
        self.assertRedirects(self.client.get(reverse("citas:agenda")), reverse("citas:mi_agenda"))
        resp = self.client.get(reverse("citas:mi_agenda"))
        self.assertContains(resp, "Compartir mis horarios")
        self.assertContains(resp, "wa.me/?text=")
        self.assertEqual(self.client.get(reverse("citas:detalle", args=[mia.pk])).status_code, 200)
        self.assertEqual(self.client.get(reverse("citas:detalle", args=[ajena.pk])).status_code, 403)
        self.assertEqual(self.client.get(reverse("citas:nueva")).status_code, 403)  # sin permiso de agendar
        self.client.post(reverse("citas:accion", args=[mia.pk, "atender"]))
        mia.refresh_from_db()
        self.assertEqual(mia.estado, Cita.Estado.ATENDIDA)

    def test_profesional_agenda_solo_las_suyas(self):
        pr = PermisosRol.objects.get(grupo__name="Profesional")
        pr.permisos = pr.permisos + ["citas.agendar_propias"]
        pr.save()
        self.client.force_login(self.u_carla)
        datos = {"servicio": self.corte.pk, "profesional": self.ana.pk, "fecha": self.lunes.isoformat(), "hora": "11:00", "nombre": "Amiga"}
        self.client.post(reverse("citas:nueva"), datos)
        self.assertEqual(Cita.objects.get(nombre="Amiga").profesional, self.carla)  # siempre con ella misma
        resp = self.client.post(reverse("citas:nueva"), {**datos, "nombre": "Cruce", "forzar": "1"})
        self.assertContains(resp, "no está libre")  # no puede forzar

    def test_vender_llega_con_el_servicio(self):
        self.client.force_login(self.cajero)
        resp = self.client.get(reverse("ventas:pos"), {"agregar": f"{self.corte.pk},x"})
        self.assertEqual(resp.context["agregar"], [self.corte.pk])

    def test_personal_y_horarios(self):
        jefe = User.objects.create_user("jefe", password="x-clave-123")
        jefe.groups.add(Group.objects.get(name="Administración"))
        self.client.force_login(jefe)
        datos = {"nombre": "Luis", "telefono": "", "usuario": "", "color": "#0d6efd", "orden": 0, "activo": "on", "atiende_citas": "on",
                 "h-TOTAL_FORMS": 7, "h-INITIAL_FORMS": 7, "h-MIN_NUM_FORMS": 7, "h-MAX_NUM_FORMS": 7}
        for d in range(7):
            if d in (1, 2):
                datos.update({f"h-{d}-trabaja": "on", f"h-{d}-entrada": "11:00", f"h-{d}-salida": "20:00",
                              f"h-{d}-descanso_desde": "15:00", f"h-{d}-descanso_hasta": "16:00"})
        resp = self.client.post(reverse("personal:nuevo"), datos)
        luis = Persona.objects.get(nombre="Luis")
        self.assertRedirects(resp, reverse("personal:persona", args=[luis.pk]))
        self.assertEqual(sorted(luis.horarios.values_list("dia", flat=True)), [1, 2])
        datos["h-1-salida"] = "10:00"  # salida antes de la entrada
        resp = self.client.post(reverse("personal:persona", args=[luis.pk]), datos)
        self.assertContains(resp, "La salida debe ser después de la entrada")
        resp = self.client.post(reverse("citas:ausencia", args=[luis.pk]), {"desde": self.lunes.isoformat(), "hasta": self.lunes.isoformat(),
                                                                            "motivo": "Vacaciones"})
        self.assertEqual(luis.ausencias.count(), 1)


class CobroTests(Base):
    def test_sin_cita_queda_por_cobrar_y_caja_lo_cobra(self):
        from caja.servicios import abrir

        from .servicios import por_cobrar, registrar_servicios

        self.client.force_login(self.u_carla)
        resp = self.client.post(reverse("citas:registrar"), {f"s{self.corte.pk}": "1", f"s{self.tinte.pk}": "1", "nombre": "Lucía",
                                                             "telefono": "986002233", "profesional": self.ana.pk, "momento": "termino"})
        self.assertRedirects(resp, reverse("citas:mi_agenda"))
        hechas = list(Cita.objects.filter(nombre="Lucía").order_by("inicio"))
        self.assertEqual([c.profesional for c in hechas], [self.carla, self.carla])  # siempre ella misma
        self.assertTrue(all(c.sin_cita and c.por_cobrar for c in hechas))
        self.assertEqual(hechas[0].fin, hechas[1].inicio)  # uno tras otro
        g = por_cobrar()
        self.assertEqual((len(g), g[0]["total"]), (1, D("115")))
        # caja: Vender llega con los dos servicios y, al cobrar, salen de «por cobrar»
        abrir(self.cajero, D("0"))
        self.client.force_login(self.cajero)
        ids = ",".join(str(c.pk) for c in hechas)
        resp = self.client.get(reverse("ventas:pos"), {"citas": ids})
        self.assertEqual(sorted(resp.context["agregar"]), sorted([self.corte.pk, self.tinte.pk]))
        self.assertContains(resp, "Cobrando: <strong>Lucía")
        import json

        datos = {"items": [{"variante": self.corte.pk, "cantidad": "1"}, {"variante": self.tinte.pk, "cantidad": "1"}],
                 "pagos": [{"metodo": "EFE", "monto": "115"}], "citas": [c.pk for c in hechas], "token": "t-1"}
        r = self.client.post(reverse("ventas:registrar"), json.dumps(datos), content_type="application/json")
        self.assertTrue(r.json()["ok"])
        self.assertEqual(por_cobrar(), [])
        self.assertTrue(all(c.venta_id for c in Cita.objects.filter(nombre="Lucía")))
        # algo más en una cita ya atendida
        c = self.cita(self.carla, time(10))
        atender(c, self.cajero)
        extra = registrar_servicios(self.u_carla, self.carla, [self.corte], cita=c)
        self.assertEqual((extra[0].nombre, extra[0].inicio, extra[0].sin_cita), ("Carmen", c.fin, False))
        with self.assertRaisesMessage(CitaError, "Marca al menos"):
            registrar_servicios(self.u_carla, self.carla, [])

    def test_una_tarjeta_por_registro(self):
        """Cada registro es su propia cuenta: dos clientes sin nombre el mismo día no se juntan, ni dos visitas del mismo celular;
        lo de un mismo registro va junto y lo «algo más» de una cita se suma a la de esa cita."""
        from .servicios import por_cobrar, registrar_servicios

        a = registrar_servicios(self.cajero, self.carla, [self.corte, self.tinte])  # corte + tinte, mismo registro
        b = registrar_servicios(self.cajero, self.ana, [self.manicure])  # otra persona, también sin nombre
        c1 = registrar_servicios(self.cajero, self.carla, [self.corte], "Rosa", "987333444")
        c2 = registrar_servicios(self.cajero, self.ana, [self.manicure], "Rosa", "987333444")  # mismo celular, otro registro
        self.assertEqual({x.nombre for x in a + b}, {"Cliente sin cita"})
        tarjetas = {g["cuenta"]: [x.pk for x in g["citas"]] for g in por_cobrar()}
        self.assertEqual(tarjetas, {a[0].pk: [a[0].pk, a[1].pk], b[0].pk: [b[0].pk], c1[0].pk: [c1[0].pk], c2[0].pk: [c2[0].pk]})
        cita = self.cita(self.carla, time(10))
        atender(cita, self.cajero)
        extra = registrar_servicios(self.cajero, self.carla, [self.tinte], cita=cita)
        g = next(g for g in por_cobrar() if g["cuenta"] == cita.pk)
        self.assertEqual(([x.pk for x in g["citas"]], g["total"]), ([cita.pk, extra[0].pk], D("115")))

    def test_cobrar_juntos(self):
        """Papá e hijo, con distinta persona: dos tarjetas que paga uno solo, en una sola venta."""
        import json

        from caja.servicios import abrir

        from .servicios import por_cobrar, registrar_servicios

        papa = registrar_servicios(self.cajero, self.carla, [self.corte], "Jorge")
        hijo = registrar_servicios(self.cajero, self.ana, [self.corte], "Jorgito")
        self.assertEqual(len(por_cobrar()), 2)
        abrir(self.cajero, D("0"))
        self.client.force_login(self.cajero)
        r = self.client.get(reverse("citas:por_cobrar"))
        self.assertContains(r, 'class="form-check-input mt-1 fs-5 juntar"', count=2)
        self.assertContains(r, 'id="barra-juntos"')
        ids = [papa[0].pk, hijo[0].pk]
        r = self.client.get(reverse("ventas:pos"), {"citas": ",".join(map(str, ids))})
        self.assertEqual(r.context["agregar"], [self.corte.pk, self.corte.pk])
        self.assertContains(r, "Cobrando: <strong>Jorge + Jorgito")
        datos = {"items": [{"variante": self.corte.pk, "cantidad": "2"}], "pagos": [{"metodo": "EFE", "monto": "50"}],
                 "citas": ids, "token": "t-juntos"}
        self.assertTrue(self.client.post(reverse("ventas:registrar"), json.dumps(datos), content_type="application/json").json()["ok"])
        self.assertEqual(por_cobrar(), [])
        venta = Cita.objects.get(pk=papa[0].pk).venta
        self.assertEqual(sorted(venta.citas.values_list("profesional__nombre", flat=True)), ["Ana", "Carla"])  # cada uno con su comisión

    def test_editar_la_cuenta(self):
        """Llegó sin registrarse: luego se le pone nombre y celular, se quita lo marcado por error y se agrega algo más."""
        from clientes.models import Cliente

        from .servicios import por_cobrar, registrar_servicios

        hechos = registrar_servicios(self.cajero, self.carla, [self.corte, self.tinte])
        cuenta = hechos[0].cuenta
        self.client.force_login(self.cajero)
        url = reverse("citas:cuenta", args=[cuenta])
        self.assertContains(self.client.get(url), "Agregar otro servicio")
        self.assertRedirects(self.client.post(url, {"nombre": "Pilar Soto", "telefono": "986 555 111"}), reverse("citas:por_cobrar"))
        cli = Cliente.objects.get(telefono="986555111")
        self.assertEqual({(c.nombre, c.cliente_id) for c in Cita.objects.filter(cuenta=cuenta)}, {("Pilar Soto", cli.pk)})
        # el tinte se marcó por error
        self.client.post(reverse("citas:cuenta_quitar", args=[hechos[1].pk]))
        self.assertEqual(Cita.objects.get(pk=hechos[1].pk).estado, Cita.Estado.CANCELADA)
        # se agrega una manicure con otra persona: va a la misma tarjeta y vuelve a ella
        r = self.client.post(f"{reverse('citas:registrar')}?cita={hechos[0].pk}&next={url}",
                             {"cita": hechos[0].pk, "profesional": self.ana.pk, f"s{self.manicure.pk}": "1", "next": url})
        self.assertRedirects(r, url)
        g = por_cobrar()
        self.assertEqual(len(g), 1)
        self.assertEqual(([c.servicio_nombre for c in g[0]["citas"]], g[0]["total"], g[0]["nombre"]), (["Corte", "Manicure"], D("45"), "Pilar Soto"))
        self.assertEqual(g[0]["citas"][1].profesional, self.ana)
        # la cita de la agenda no se quita desde aquí
        c = self.cita(self.carla, time(10))
        atender(c, self.cajero)
        self.client.post(reverse("citas:cuenta_quitar", args=[c.pk]))
        self.assertEqual(Cita.objects.get(pk=c.pk).estado, Cita.Estado.ATENDIDA)

    def test_cliente_elegido_en_caja(self):
        """Nadie anotó quién era, pero en caja eligen al cliente: el servicio queda a su nombre (y en su historial)."""
        import json

        from caja.servicios import abrir
        from clientes.models import Cliente

        from .servicios import registrar_servicios

        sin = registrar_servicios(self.cajero, self.carla, [self.corte])[0]
        con = registrar_servicios(self.cajero, self.ana, [self.manicure], "Jorgito")[0]  # este sí tiene nombre: se respeta
        cli = Cliente.objects.create(nombre="Jorge Paz", telefono="987111222")
        abrir(self.cajero, D("0"))
        self.client.force_login(self.cajero)
        datos = {"items": [{"variante": self.corte.pk, "cantidad": "1"}, {"variante": self.manicure.pk, "cantidad": "1"}],
                 "pagos": [{"metodo": "EFE", "monto": "45"}], "citas": [sin.pk, con.pk], "cliente_id": cli.pk, "token": "t-cli"}
        self.assertTrue(self.client.post(reverse("ventas:registrar"), json.dumps(datos), content_type="application/json").json()["ok"])
        sin.refresh_from_db()
        con.refresh_from_db()
        self.assertEqual((sin.cliente_id, sin.nombre, sin.telefono), (cli.pk, "Jorge Paz", "987111222"))
        self.assertEqual((con.cliente_id, con.nombre), (None, "Jorgito"))

    def test_registrar_en_el_celular(self):
        """El cliente va arriba, la barra fija trae total y botón, y se sabe qué servicios hace cada uno (los suyos primero)."""
        self.client.force_login(self.cajero)
        r = self.client.get(reverse("citas:registrar"))
        html = r.content.decode()
        self.assertLess(html.index('id="r-tel"'), html.index('id="servicios"'))
        self.assertContains(r, 'class="fixed-bottom bg-body border-top barra-fija')  # en PC y en celular
        self.assertContains(r, 'form="f-reg"')
        self.assertEqual(sorted(r.context["hacen"][str(self.ana.pk)]), sorted([self.manicure.producto_id, self.corte.producto_id]))

    def test_atender_y_cobrar_y_ya_cobrado(self):
        self.client.force_login(self.cajero)
        c = self.cita(self.carla, time(10))
        resp = self.client.post(reverse("citas:accion", args=[c.pk, "atender"]), {"cobrar": "1"})
        self.assertRedirects(resp, f"{reverse('ventas:pos')}?citas={c.pk}", fetch_redirect_response=False)
        self.assertContains(self.client.get(reverse("citas:por_cobrar")), "Carmen")
        self.client.post(reverse("citas:cobrada_aparte"), {"ids": str(c.pk)})  # sin motivo: no
        vendedor = User.objects.create_user("vende", password="x-clave-123")
        vendedor.groups.add(Group.objects.get(name="Vendedor"))
        self.client.force_login(vendedor)
        self.client.post(reverse("citas:cobrada_aparte"), {"ids": str(c.pk), "motivo": "pagó al dueño"})  # vendedor sin supervisor: no
        c.refresh_from_db()
        self.assertFalse(c.cobrada)
        self.client.post(reverse("citas:cobrada_aparte"), {"ids": str(c.pk), "motivo": "pagó al dueño", "sup_usuario": "cajero",
                                                           "sup_clave": "x-clave-123"})  # el cajero gestiona citas: autoriza
        c.refresh_from_db()
        self.assertTrue(c.cobrada)
        from core.models import Bitacora

        self.assertTrue(Bitacora.objects.filter(accion="cita.cobrada_aparte", descripcion__contains="pagó al dueño").exists())
        with self.assertRaisesMessage(CitaError, "ya se cobró"):
            reabrir(c, self.cajero)


class AtencionTests(Base):
    """Empezar y Terminar: quien atiende queda ocupado desde que empieza hasta que termina (aunque se pase) y se guarda el tiempo real."""

    def a_las(self, hora, minuto=0, fecha=None):
        from unittest import mock

        momento = timezone.make_aware(datetime.combine(fecha or self.lunes, time(hora, minuto)))
        return mock.patch("django.utils.timezone.now", return_value=momento)

    def test_sin_cita_ocupa_hasta_terminar(self):
        from .servicios import por_cobrar, registrar_servicios, terminar

        with self.a_las(15):
            c = registrar_servicios(self.cajero, self.carla, [self.corte], empezar=True)[0]
            self.assertEqual((c.estado, c.inicio, c.fin), (Cita.Estado.EN_ATENCION, time(15), time(15, 30)))
            libres = Dia(self.lunes).horarios_libres(self.carla, 30, 15)
            self.assertEqual(libres[0], 15 * 60 + 30)  # mientras atiende no le dan citas
            self.assertEqual(por_cobrar(), [])  # todavía no está para cobrar
        with self.a_las(15, 50):  # se pasó del tiempo: sigue ocupada
            libres = Dia(self.lunes).horarios_libres(self.carla, 30, 15)
            self.assertNotIn(15 * 60 + 30, libres)
            self.assertNotIn(15 * 60 + 45, libres)
            terminar(c, self.cajero)
        c.refresh_from_db()
        self.assertEqual((c.estado, c.inicio, c.fin, c.tiempo_real), (Cita.Estado.ATENDIDA, time(15), time(15, 50), True))
        with self.a_las(15, 50):
            self.assertEqual(len(por_cobrar()), 1)

    def test_cita_de_la_agenda_y_algo_mas(self):
        """Se empieza a la hora real; lo «algo más» sigue en atención con ella; el tiempo real se reparte entre los dos."""
        from .servicios import empezar, registrar_servicios, terminar

        c = self.cita(self.carla, time(10))
        with self.assertRaisesMessage(CitaError, "mismo día"):
            empezar(c, self.cajero)
        with self.a_las(10, 10):
            empezar(c, self.cajero)
            self.assertEqual((c.inicio, c.fin), (time(10, 10), time(10, 40)))
            extra = registrar_servicios(self.cajero, self.carla, [self.tinte], cita=c)[0]
            self.assertEqual((extra.estado, extra.inicio), (Cita.Estado.EN_ATENCION, time(10, 40)))
        with self.a_las(12, 10):  # 120 minutos reales para 150 estimados
            hechos = terminar(extra, self.cajero)
        self.assertEqual([(x.inicio, x.fin) for x in hechos], [(time(10, 10), time(10, 34)), (time(10, 34), time(12, 10))])
        self.assertTrue(all(x.tiempo_real and x.estado == Cita.Estado.ATENDIDA for x in Cita.objects.filter(pk__in=[c.pk, extra.pk])))

    def test_ya_termino_y_olvidadas(self):
        from .servicios import cerrar_pasadas, registrar_servicios

        with self.a_las(16):
            ya = registrar_servicios(self.cajero, self.ana, [self.manicure], empezo_hace=45)[0]
            olvidada = registrar_servicios(self.cajero, self.carla, [self.corte], empezar=True)[0]
        self.assertEqual((ya.estado, ya.inicio, ya.tiempo_real), (Cita.Estado.ATENDIDA, time(15, 15), False))
        cerrar_pasadas(self.lunes + timedelta(days=1))  # nadie tocó Terminar: al día siguiente pasa a Por cobrar (tiempo estimado)
        olvidada.refresh_from_db()
        self.assertEqual((olvidada.estado, olvidada.tiempo_real), (Cita.Estado.ATENDIDA, False))

    def test_reporte_tiempo_real(self):
        """El promedio real por servicio sale solo de lo marcado con Empezar/Terminar y con un solo servicio en la atención."""
        from personal.reportes import de_negocio

        from .servicios import registrar_servicios, terminar

        for empieza, termina in (((10, 0), (10, 40)), ((11, 0), (11, 50))):
            with self.a_las(*empieza):
                c = registrar_servicios(self.cajero, self.carla, [self.corte], empezar=True)[0]
            with self.a_las(*termina):
                terminar(c, self.cajero)
        with self.a_las(14):
            dos = registrar_servicios(self.cajero, self.ana, [self.corte, self.manicure], empezar=True)  # dos servicios: no cuenta
        with self.a_las(15):
            terminar(dos[0], self.cajero)
            registrar_servicios(self.cajero, self.ana, [self.corte], empezo_hace=90)  # estimado: no cuenta
            t = de_negocio(self.lunes, self.lunes)["tiempos"]
        self.assertEqual([(x["servicio"], x["veces"], x["real"], x["minimo"], x["maximo"], x["catalogo"], x["diferencia"]) for x in t],
                         [("Corte", 2, 45, 40, 50, 30, 15)])

    def test_pantallas(self):
        from caja.servicios import abrir

        self.client.force_login(self.u_carla)
        r = self.client.post(reverse("citas:registrar"), {f"s{self.corte.pk}": "1", "momento": "ahora"})
        self.assertRedirects(r, reverse("citas:mi_agenda"))
        c = Cita.objects.get(estado=Cita.Estado.EN_ATENCION)
        r = self.client.get(reverse("citas:mi_agenda"))
        self.assertContains(r, "Atendiendo ahora")
        self.assertContains(r, reverse("citas:accion", args=[c.pk, "terminar"]))
        self.assertContains(self.client.get(reverse("citas:registrar")), "Empieza ahora")
        abrir(self.cajero, D("0"))
        self.client.force_login(self.cajero)
        self.assertContains(self.client.get(reverse("citas:agenda")), "Atendiendo ahora")
        self.assertContains(self.client.get(reverse("citas:por_cobrar")), "Terminar y cobrar")
        r = self.client.post(reverse("citas:accion", args=[c.pk, "terminar"]), {"cobrar": "1"})
        self.assertRedirects(r, f"{reverse('ventas:pos')}?citas={c.pk}", fetch_redirect_response=False)
        c.refresh_from_db()
        self.assertTrue(c.por_cobrar and c.tiempo_real)
        # una cita de hoy: Empezar desde su ficha
        hoy = self.cita(self.ana, time(23, 0), fecha=timezone.localdate(), forzar=True) if timezone.localtime().hour < 22 else None
        if hoy:
            self.assertContains(self.client.get(reverse("citas:detalle", args=[hoy.pk])), "Empezar")


class ReporteTests(Base):
    def test_quien_atiende_y_comisiones(self):
        from personal.reportes import reporte

        from .servicios import registrar_servicios

        a = Ajustes.cargar()
        a.funciones_inactivas = []
        a.save()
        self.carla.comision = D("40")
        self.carla.save()
        atender(self.cita(self.carla, time(10)), self.cajero)
        atender(self.cita(self.carla, time(11), servicio=self.tinte, nombre="Lucía", telefono="986"), self.cajero)
        no_vino(self.cita(self.ana, time(10), nombre="Otra", telefono="985"), self.cajero)
        registrar_servicios(self.cajero, self.ana, [self.manicure], "Paola")
        hoy = timezone.localdate()
        r = reporte(min(hoy, self.lunes), max(hoy, self.lunes), {"citas"}, comisiones=True)
        carla = next(g for g in r["filas"] if g["persona"] == self.carla)
        ana = next(g for g in r["filas"] if g["persona"] == self.ana)
        self.assertEqual((carla["servicios"], carla["generado"], carla["clientes"], carla["comision"]), (2, D("115"), 2, D("46.00")))
        self.assertEqual((ana["servicios"], ana["sin_cita"], ana["no_vino"], ana["comision"]), (1, 1, 1, D("0.00")))
        self.assertEqual(r["filas"][0]["persona"], self.carla)  # la que más generó primero
        self.assertEqual({f["servicio"] for f in r["tabla"]}, {"Corte", "Tinte", "Manicure"})
        # en Reportes y en Mi agenda
        jefe = User.objects.create_user("jefe", password="x-clave-123")
        jefe.groups.add(Group.objects.get(name="Administración"))
        self.client.force_login(jefe)
        resp = self.client.get(reverse("reportes:seccion", args=["personal"]), {"desde": min(hoy, self.lunes).isoformat(), "hasta": max(hoy, self.lunes).isoformat()})
        self.assertContains(resp, "Servicios por persona")
        self.assertContains(resp, "Comisiones a pagar")
        self.assertEqual(self.client.get(reverse("reportes:seccion", args=["personal"]), {"excel": 1}).status_code, 200)
        Ajustes.objects.filter(pk=1).update(modulos_inactivos=["citas"], funciones_inactivas=["comisiones"])
        resp = self.client.get(reverse("reportes:seccion", args=["personal"]))
        self.assertNotContains(resp, "Servicios por persona")
        self.assertNotContains(resp, "Comisiones a pagar")

    def test_precio_cobrado(self):
        from caja.servicios import abrir

        from .servicios import marcar_cobradas
        from ventas.servicios import registrar_venta

        c = self.cita(self.carla, time(10))
        atender(c, self.cajero)
        abrir(self.cajero, D("0"))
        v = registrar_venta(self.cajero, [{"variante": self.corte.pk, "cantidad": "1", "precio": "20"}], [{"metodo": "EFE", "monto": "20"}],
                            puede_cambiar_precio=True)
        marcar_cobradas([c.pk], v)
        c.refresh_from_db()
        self.assertEqual((c.precio, c.cobrada), (D("20.00"), True))


class RecordarTests(Base):
    def test_citas_de_manana_por_recordar(self):
        from .servicios import contar_por_recordar, marcar_recordada, por_recordar

        manana = timezone.localdate() + timedelta(days=1)
        Horario.objects.filter(dia=manana.weekday()).delete()
        for p in (self.carla, self.ana):
            Horario.objects.create(profesional=p, dia=manana.weekday(), entrada=time(9), salida=time(18))
        c1 = self.cita(self.carla, time(10), fecha=manana)
        self.cita(self.ana, time(11), fecha=manana, telefono="")
        cancelar(self.cita(self.carla, time(15), fecha=manana), self.cajero)
        self.assertEqual(contar_por_recordar(), 1)  # sin celular y cancelada no cuentan
        citas = por_recordar(manana)
        self.assertEqual(len(citas), 2)
        self.assertIn("wa.me", citas[0].wa)
        self.client.force_login(self.cajero)
        self.assertContains(self.client.get(reverse("citas:agenda")), "1</strong> cita de mañana por recordar")
        r = self.client.post(reverse("citas:recordar"), {"cita": c1.pk})
        self.assertEqual(r.json(), {"ok": True})
        c1.refresh_from_db()
        self.assertEqual(c1.recordada_por, self.cajero)
        self.assertEqual(contar_por_recordar(), 0)
        primera = c1.recordada_en
        marcar_recordada(c1, self.cajero)
        self.assertEqual(c1.recordada_en, primera)
        r = self.client.get(reverse("citas:recordar"))
        self.assertEqual((r.context["hechas"], len(r.context["citas"])), (1, 2))
        self.client.force_login(self.u_carla)
        self.assertEqual(self.client.get(reverse("citas:recordar")).status_code, 403)
