from datetime import date, timedelta
from decimal import Decimal
from unittest import mock

from django.contrib.auth.models import Group, User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from caja.servicios import abrir, calcular, cerrar
from clientes.models import Cliente
from core.models import Ajustes, Bitacora

from .models import Config, Cuota, Inscripcion, Plan
from .servicios import (CobranzaError, adelantar, al_dia, anular_pago, cambiar_precio, cobrar, dar_baja, exonerar, generar,
                        inscribir, mensaje, pendientes, quitar_mora, reactivar, resumen, sumar_meses, vencidas)

D = Decimal


def activar():
    a = Ajustes.cargar()
    a.modulos_inactivos = []
    a.save()


class Base(TestCase):
    def setUp(self):
        activar()
        self.hoy = timezone.localdate()
        self.cajero = User.objects.create_user("cajero", password="x-clave-123")
        self.cajero.groups.add(Group.objects.get(name="Cajero"))
        self.vendedor = User.objects.create_user("vendedor", password="x-clave-123")
        self.vendedor.groups.add(Group.objects.get(name="Vendedor"))
        self.jefe = User.objects.create_user("jefe", password="x-clave-123")
        self.jefe.groups.add(Group.objects.get(name="Administración"))
        self.caja = abrir(self.cajero, D("50"))
        self.gym = Plan.objects.create(nombre="Gimnasio mensual", precio=D("90"))
        self.ingles = Plan.objects.create(nombre="Inglés básico", precio=D("150"), num_cuotas=6, matricula=D("50"))
        self.taller = Plan.objects.create(nombre="Taller de verano", precio=D("200"), frecuencia=Plan.Frecuencia.UNICO)
        self.ana = Cliente.objects.create(tipo_documento="DNI", numero_documento="45123678", nombre="Ana Torres", telefono="987654321")


class CuotasTests(Base):
    def test_fechas_de_las_cuotas(self):
        self.assertEqual(sumar_meses(date(2026, 1, 31), 1, 31), date(2026, 2, 28))
        self.assertEqual(sumar_meses(date(2026, 11, 15), 2, 5), date(2027, 1, 5))
        insc = inscribir(self.ana, self.gym, self.cajero, inicio=date(2026, 1, 31))
        fechas = list(insc.cuotas.values_list("vence", flat=True)[:3])
        self.assertEqual(fechas, [date(2026, 1, 31), date(2026, 2, 28), date(2026, 3, 31)])
        self.assertEqual(insc.cuotas.first().concepto, "Mensualidad ene. 2026")

    def test_plan_sin_fin_genera_hasta_hoy_y_lo_que_vence_pronto(self):
        inicio = sumar_meses(self.hoy, -3, self.hoy.day)
        insc = inscribir(self.ana, self.gym, self.cajero, inicio=inicio)
        # 4 cuotas: hace 3, 2 y 1 mes y la de este mes (la del mes siguiente aún no)
        self.assertEqual(insc.cuotas.count(), 4)
        self.assertEqual(vencidas().count(), 3)
        self.assertEqual(generar(insc), 0)  # no duplica
        # con el paso del tiempo, al_dia() genera la siguiente sola
        with mock.patch("django.utils.timezone.localdate", return_value=sumar_meses(self.hoy, 1, self.hoy.day)):
            al_dia()
        self.assertEqual(insc.cuotas.count(), 5)
        self.assertEqual(adelantar(insc, 2), 2)
        self.assertEqual(insc.cuotas.count(), 7)

    def test_curso_con_matricula_y_cuotas_fijas(self):
        insc = inscribir(self.ana, self.ingles, self.cajero, alumno="Luis Torres")
        self.assertEqual(list(insc.cuotas.values_list("concepto", flat=True))[:2], ["Matrícula", "Cuota 1 de 6"])
        self.assertEqual(insc.cuotas.count(), 7)
        self.assertEqual(insc.quien, "Luis Torres")
        with self.assertRaisesMessage(CobranzaError, "ya está inscrito"):
            inscribir(self.ana, self.ingles, self.cajero, alumno="luis   torres".title())
        sin_mat = inscribir(self.ana, self.ingles, self.cajero, alumno="Sofía", cobrar_matricula=False, precio="120")
        self.assertEqual(sin_mat.cuotas.count(), 6)
        self.assertEqual(sin_mat.cuotas.first().monto, D("120"))
        unico = inscribir(self.ana, self.taller, self.cajero)
        self.assertEqual(list(unico.cuotas.values_list("concepto", "monto")), [("Taller de verano", D("200"))])


class CobroTests(Base):
    def test_cobro_parcial_en_orden_y_caja(self):
        insc = inscribir(self.ana, self.ingles, self.cajero)  # matrícula 50 + 6 × 150
        mat, c1, c2 = insc.cuotas.all()[:3]
        with self.assertRaisesMessage(CobranzaError, "suman S/ 200.00"):
            cobrar(self.ana, [c1.pk, mat.pk], "250", "EFE", self.cajero)
        with self.assertRaisesMessage(CobranzaError, "Método"):
            cobrar(self.ana, [c1.pk], "10", "CRE", self.cajero)
        p = cobrar(self.ana, [c1.pk, mat.pk], "120", "EFE", self.cajero)
        mat.refresh_from_db()
        c1.refresh_from_db()
        self.assertEqual((mat.pagado, c1.pagado, c1.estado), (D("50"), D("70"), "parcial"))  # primero la más antigua
        self.assertEqual(p.detalles.count(), 2)
        cobrar(self.ana, [c1.pk, c2.pk], "100", "YAP", self.cajero)
        r = calcular(self.caja)
        self.assertEqual((r["cuotas"], r["cuotas_efectivo"], r["esperado"]), (D("220"), D("120"), D("170")))
        # anular devuelve la deuda y saca el efectivo de la caja
        anular_pago(p, self.jefe, "error de digitación")
        mat.refresh_from_db()
        self.assertEqual(mat.pagado, D("0"))
        self.assertEqual(calcular(self.caja)["esperado"], D("50"))
        with self.assertRaisesMessage(CobranzaError, "ya estaba anulado"):
            anular_pago(p, self.jefe, "otra vez")

    def test_anular_con_caja_cerrada_sale_de_la_caja_abierta(self):
        insc = inscribir(self.ana, self.gym, self.cajero)
        p = cobrar(self.ana, [insc.cuotas.first().pk], "90", "EFE", self.cajero)
        cerrar(self.caja, D("140"), self.cajero)
        nueva = abrir(self.cajero, D("0"))
        anular_pago(p, self.cajero, "se devolvió")
        self.assertEqual(calcular(nueva)["egresos"], D("90"))

    def test_sin_caja_no_cobra(self):
        insc = inscribir(self.ana, self.gym, self.vendedor)
        with self.assertRaisesMessage(CobranzaError, "Abre tu caja"):
            cobrar(self.ana, [insc.cuotas.first().pk], "90", "EFE", self.vendedor)

    def test_plan_fijo_termina_al_pagar_todo(self):
        insc = inscribir(self.ana, self.taller, self.cajero)
        p = cobrar(self.ana, list(insc.cuotas.values_list("pk", flat=True)), "200", "TAR", self.cajero)
        insc.refresh_from_db()
        self.assertEqual(insc.estado, Inscripcion.Estado.TERMINADA)
        anular_pago(p, self.jefe, "tarjeta rechazada")
        insc.refresh_from_db()
        self.assertEqual(insc.estado, Inscripcion.Estado.ACTIVA)


class ReglasTests(Base):
    def test_baja_y_reactivar(self):
        insc = inscribir(self.ana, self.gym, self.cajero, inicio=sumar_meses(self.hoy, -1, self.hoy.day))
        adelantar(insc, 2)
        self.assertEqual(insc.cuotas.count(), 4)
        n = dar_baja(insc, self.cajero, "se mudó")
        self.assertEqual(n, 2)  # las adelantadas se quitan; lo vencido se sigue debiendo
        self.assertEqual(sum(c.pendiente for c in insc.cuotas.all()), D("180"))
        self.assertEqual(generar(insc), 0)
        reactivar(insc)
        # Vuelve el mismo día: sigue su cuota de este mes, sin cobrarle de nuevo lo adelantado que se quitó
        self.assertEqual(sum(c.pendiente for c in insc.cuotas.all()), D("180"))

    def test_vuelve_despues_de_meses(self):
        """Se fue en agosto, vuelve en diciembre: no paga los meses que no vino, empieza hoy y paga el precio nuevo.
        Lo que debía al irse se sigue debiendo. El de precio especial lo conserva."""
        hace4 = sumar_meses(self.hoy, -4, self.hoy.day)
        ana = inscribir(self.ana, self.gym, self.cajero, inicio=hace4)          # paga el precio del plan (90)
        beto = inscribir(Cliente.objects.create(nombre="Beto Paz"), self.gym, self.cajero, inicio=hace4, precio=D("70"))
        for i in (ana, beto):
            dar_baja(i, self.cajero, "dejó de venir")
            i.cuotas.filter(vence__gt=sumar_meses(hace4, 1, hace4.day)).update(anulada=True, nota="Simula meses sin cuota")
        self.gym.precio = D("120")
        self.gym.save()
        reactivar(ana, self.cajero)
        ana.refresh_from_db()
        self.assertEqual((ana.estado, ana.precio, ana.dia_pago), (Inscripcion.Estado.ACTIVA, D("120"), self.hoy.day))
        nueva = ana.cuotas.filter(anulada=False).order_by("-numero").first()
        self.assertEqual((nueva.vence, nueva.monto), (self.hoy, D("120")))
        vivas = ana.cuotas.filter(anulada=False, vence__gt=sumar_meses(hace4, 1, hace4.day), vence__lt=self.hoy)
        self.assertFalse(vivas.exists())  # nada de los meses que estuvo fuera
        self.assertTrue(ana.cuotas.filter(anulada=False, vence=hace4, pagado=0).exists())  # lo de antes de irse sigue
        reactivar(beto)
        beto.refresh_from_db()
        self.assertEqual(beto.precio, D("70"))
        self.assertTrue(Bitacora.objects.filter(accion="cobranza.reactivar", objeto_id=str(ana.pk)).exists())

    def test_mora_opcional_y_perdon(self):
        inscribir(self.ana, self.gym, self.cajero, inicio=self.hoy - timedelta(days=10))
        al_dia()
        self.assertFalse(Cuota.objects.filter(mora__gt=0).exists())  # apagada por defecto
        cfg = Config.cargar()
        cfg.mora_activa, cfg.mora_monto, cfg.dias_gracia = True, D("5"), 3
        cfg.save()
        al_dia()
        al_dia()
        c = Cuota.objects.get(numero=1)
        self.assertEqual((c.mora, c.pendiente), (D("5"), D("95")))
        quitar_mora(c)
        al_dia()
        c.refresh_from_db()
        self.assertEqual((c.mora, c.mora_perdonada), (D("0"), True))

    def test_exonerar_y_cambiar_precio(self):
        insc = inscribir(self.ana, self.ingles, self.cajero)
        mat = insc.cuotas.get(numero=0)
        with self.assertRaisesMessage(CobranzaError, "motivo"):
            exonerar(mat, self.jefe, "")
        exonerar(mat, self.jefe, "promoción")
        self.assertEqual(pendientes(self.ana).count(), 6)
        self.assertEqual(cambiar_precio(insc, "100"), 6)  # las 6 cuotas: ninguna vencida ni pagada
        self.assertTrue(insc.cuotas.filter(numero=6, monto=D("100")).exists())

    def test_resumen_y_mensaje(self):
        insc = inscribir(self.ana, self.gym, self.cajero, inicio=sumar_meses(self.hoy, -1, self.hoy.day), alumno="Luis")
        r = resumen()
        self.assertEqual((r["vencido"], r["morosos"], r["activos"]), (D("90"), 1, 1))
        texto = mensaje(self.ana, list(pendientes(self.ana)))
        self.assertIn("Hola Ana", texto)
        self.assertIn("de Luis", texto)
        self.assertIn("Total: S/ 180.00", texto)
        self.assertEqual(insc.cuotas.count(), 2)


class VistasTests(Base):
    def test_flujo_completo_por_pantallas(self):
        self.client.force_login(self.cajero)
        self.assertEqual(self.client.get(reverse("cobranzas:inicio")).status_code, 200)
        r = self.client.post(reverse("cobranzas:inscribir"), {
            "nombre": "Pedro Ríos", "documento": "41239876", "telefono": "986111222", "alumno": "Mateo Ríos",
            "plan": self.ingles.pk, "inicio": self.hoy.isoformat(), "cobrar_matricula": "on"})
        pedro = Cliente.objects.get(numero_documento="41239876")
        self.assertRedirects(r, reverse("cobranzas:cuenta", args=[pedro.pk]))
        self.assertEqual(pedro.telefono, "986111222")
        r = self.client.get(reverse("cobranzas:cuenta", args=[pedro.pk]))
        self.assertContains(r, "Mateo Ríos")
        self.assertContains(r, 'form="f-cobro"')  # celular: monto y Cobrar en la barra fija
        self.assertContains(r, "wa.me/51986111222")
        ids = list(pendientes(pedro).values_list("pk", flat=True)[:2])
        r = self.client.post(reverse("cobranzas:cobrar", args=[pedro.pk]), {"cuota": ids, "monto": "200", "metodo": "EFE"})
        pago = pedro.pagos_cobranza.get()
        self.assertRedirects(r, reverse("cobranzas:cuenta", args=[pedro.pk]) + f"?recibo={pago.pk}", fetch_redirect_response=False)
        r = self.client.get(reverse("cobranzas:recibo", args=[pago.pk]))
        self.assertContains(r, "RECIBO DE PAGO")
        self.assertContains(r, "Matrícula")
        for nombre in ("morosos", "inscritos"):
            self.assertEqual(self.client.get(reverse(f"cobranzas:{nombre}")).status_code, 200)
            r = self.client.get(reverse(f"cobranzas:{nombre}") + "?excel=1")
            self.assertEqual(r["Content-Type"][:30], "application/vnd.openxmlformats")
        self.assertContains(self.client.get(reverse("cobranzas:buscar") + "?q=mateo"), "Pedro Ríos")
        self.assertNotContains(self.client.get(reverse("caja:sesion", args=[self.caja.pk])), "Cobrado de cuotas")  # cierre ciego
        self.client.force_login(self.jefe)
        self.assertContains(self.client.get(reverse("caja:sesion", args=[self.caja.pk])), "Cobrado de cuotas")
        self.client.force_login(self.cajero)
        self.assertContains(self.client.get(reverse("clientes:detalle", args=[pedro.pk])), "Inglés básico")
        self.assertContains(self.client.get(reverse("core:inicio") + "?inicio=1"), "Cobranzas")
        # el cajero no gestiona: planes, reporte y anular no
        self.assertEqual(self.client.get(reverse("cobranzas:planes")).status_code, 403)
        self.assertEqual(self.client.post(reverse("cobranzas:anular", args=[pago.pk]), {"motivo": "x"}).status_code, 403)

    def test_gestion_y_permisos(self):
        self.client.force_login(self.jefe)
        r = self.client.post(reverse("cobranzas:plan_nuevo"), {"nombre": "Natación", "precio": "120", "frecuencia": "MEN",
                                                               "num_cuotas": "0", "matricula": "0", "activo": "on", "orden": "0"})
        self.assertRedirects(r, reverse("cobranzas:planes"))
        r = self.client.post(reverse("cobranzas:configurar"), {"dias_aviso": "5", "mora_activa": "on", "mora_monto": "10", "dias_gracia": "2"})
        self.assertTrue(Config.cargar().cobra_mora)
        insc = inscribir(self.ana, self.gym, self.cajero)
        cuota = insc.cuotas.first()
        self.client.post(reverse("cobranzas:accion_cuota", args=[cuota.pk, "exonerar"]), {"motivo": "beca"})
        cuota.refresh_from_db()
        self.assertTrue(cuota.anulada)
        self.client.post(reverse("cobranzas:accion_inscripcion", args=[insc.pk, "baja"]), {"motivo": ""})
        insc.refresh_from_db()
        self.assertEqual(insc.estado, Inscripcion.Estado.BAJA)
        self.assertEqual(self.client.get(reverse("cobranzas:reporte") + f"?mes={self.hoy:%Y-%m}").status_code, 200)
        # el vendedor ve, pero no cobra
        self.client.force_login(self.vendedor)
        self.assertEqual(self.client.get(reverse("cobranzas:cuenta", args=[self.ana.pk])).status_code, 200)
        self.assertEqual(self.client.post(reverse("cobranzas:cobrar", args=[self.ana.pk]), {}).status_code, 403)

    def test_modulo_apagado(self):
        a = Ajustes.cargar()
        a.modulos_inactivos = ["cobranzas"]
        a.save()
        self.client.force_login(self.jefe)
        self.assertEqual(self.client.get(reverse("cobranzas:inicio")).status_code, 403)
        self.assertNotContains(self.client.get(reverse("core:inicio") + "?inicio=1"), reverse("cobranzas:inicio"))
        # sin Clientes, Cobranzas también se apaga
        a.modulos_inactivos = ["clientes"]
        a.save()
        self.assertEqual(self.client.get(reverse("cobranzas:inicio")).status_code, 403)


class GimnasioTests(Base):
    """Planes por vigencia, control de ingreso, clases, congelar y el precio nuevo de un plan."""

    def setUp(self):
        super().setUp()
        a = Ajustes.cargar()
        a.funciones_inactivas = []
        a.save()
        self.cfg = Config.cargar()

    def _insc(self, insc):
        from .servicios import para_ingreso

        return para_ingreso(Inscripcion.objects.filter(pk=insc.pk)).get()

    def _pagar(self, insc):
        cuotas = [q for q in insc.cuotas.all() if q.pendiente]
        cobrar(insc.cliente, [q.pk for q in cuotas], str(sum(q.pendiente for q in cuotas)), "EFE", self.cajero)

    def test_trimestral_vigencia_y_tolerancia(self):
        from .servicios import estado_ingreso, vigencia

        tri = Plan.objects.create(nombre="Trimestral", precio=D("240"), frecuencia=Plan.Frecuencia.TRIMESTRAL)
        inicio = self.hoy - timedelta(days=10)
        insc = inscribir(self.ana, tri, self.cajero, inicio=inicio)
        self.assertTrue(insc.cuotas.first().concepto.startswith("Trimestre desde"))
        e = estado_ingreso(self._insc(insc), self.hoy)
        self.assertEqual((e["puede"], e["titulo"]), (False, "Aún no paga"))
        self._pagar(insc)
        fin = sumar_meses(inicio, 3, inicio.day) - timedelta(days=1)
        insc = self._insc(insc)
        self.assertEqual(vigencia(insc, self.hoy)["hasta"], fin)
        self.assertEqual((estado_ingreso(insc, self.hoy)["puede"], estado_ingreso(insc, self.hoy)["color"]), (True, "success"))
        self.assertEqual(estado_ingreso(insc, fin - timedelta(days=1))["color"], "warning")  # vence pronto
        despues = fin + timedelta(days=1)
        self.assertFalse(estado_ingreso(insc, despues, self.cfg)["puede"])
        self.cfg.dias_tolerancia = 3
        self.cfg.save()
        e = estado_ingreso(insc, despues, self.cfg)
        self.assertEqual((e["puede"], e["color"]), (True, "warning"))
        self.assertFalse(estado_ingreso(insc, fin + timedelta(days=4), self.cfg)["puede"])

    def test_pase_paquete_de_clases_e_ingreso(self):
        from core.models import Bitacora

        from .models import Asistencia
        from .servicios import estado_ingreso, registrar_ingreso

        self.cfg.dias_tolerancia = 3
        self.cfg.save()
        pase = Plan.objects.create(nombre="Pase diario", precio=D("10"), frecuencia=Plan.Frecuencia.UNICO, duracion_dias=1)
        paquete = Plan.objects.create(nombre="Paquete", precio=D("100"), frecuencia=Plan.Frecuencia.UNICO, duracion_dias=30, clases=2)
        i1 = inscribir(self.ana, pase, self.cajero, inicio=self.hoy - timedelta(days=2))
        self._pagar(i1)
        e = estado_ingreso(self._insc(i1), self.hoy, self.cfg)
        self.assertEqual((e["puede"], e["titulo"]), (False, f"Pagado hasta el {self.hoy - timedelta(days=2):%d/%m}"))  # un pase no tiene tolerancia
        al_dia()
        i1.refresh_from_db()
        self.assertEqual(i1.estado, Inscripcion.Estado.TERMINADA)
        i2 = inscribir(self.ana, paquete, self.cajero, inicio=self.hoy - timedelta(days=1))
        self._pagar(i2)
        i2.refresh_from_db()
        self.assertEqual(i2.estado, Inscripcion.Estado.ACTIVA)  # pagado pero vigente: sigue activo
        Asistencia.objects.create(inscripcion=i2, usuario=self.cajero, fecha=timezone.now() - timedelta(days=1))
        registrar_ingreso(self._insc(i2), self.cajero)
        with self.assertRaisesMessage(CobranzaError, "ya entró hoy"):
            registrar_ingreso(self._insc(i2), self.cajero)
        e = estado_ingreso(self._insc(i2), self.hoy + timedelta(days=1))
        self.assertEqual((e["puede"], e["titulo"], e["quedan"]), (False, "Ya usó sus clases", 0))
        with self.assertRaisesMessage(CobranzaError, "motivo"):
            registrar_ingreso(self._insc(i2), self.cajero, permitir=True, hoy=self.hoy + timedelta(days=1))
        a = registrar_ingreso(self._insc(i2), self.cajero, permitir=True, nota="paga a la salida", hoy=self.hoy + timedelta(days=1))
        self.assertTrue(a.con_permiso)
        self.assertTrue(Bitacora.objects.filter(accion="socio.ingreso_sin_pago").exists())

    def test_congelar_y_volver_antes(self):
        from .servicios import congelar, descongelar, estado_ingreso

        insc = inscribir(self.ana, self.gym, self.cajero, inicio=self.hoy - timedelta(days=5))
        self._pagar(insc)
        with self.assertRaisesMessage(CobranzaError, "no está permitido"):
            congelar(insc, self.hoy, 10, "viaje", self.cajero)
        self.cfg.congelar_dias = 20
        self.cfg.save()
        with self.assertRaisesMessage(CobranzaError, "hasta 20"):
            congelar(insc, self.hoy, 25, "viaje", self.cajero)
        with self.assertRaisesMessage(CobranzaError, "motivo"):
            congelar(insc, self.hoy, 10, "", self.cajero)
        with self.assertRaisesMessage(CobranzaError, "hoy o después"):
            congelar(insc, self.hoy - timedelta(days=1), 10, "viaje", self.cajero)
        siguiente = sumar_meses(insc.inicio, 1, insc.dia_pago)
        c = congelar(insc, self.hoy, 10, "viaje", self.cajero)
        q2 = insc.cuotas.get(numero=2)
        self.assertEqual(q2.vence, siguiente + timedelta(days=10))
        e = estado_ingreso(self._insc(insc), self.hoy)
        self.assertEqual((e["puede"], e["color"]), (False, "info"))
        with self.assertRaisesMessage(CobranzaError, "Ya tiene un congelamiento"):
            congelar(insc, self.hoy + timedelta(days=5), 3, "otro", self.cajero)
        self.assertEqual(descongelar(c, self.cajero, hoy=self.hoy + timedelta(days=4)), 6)  # usó 4 días
        q2.refresh_from_db()
        self.assertEqual(q2.vence, siguiente + timedelta(days=4))
        c.refresh_from_db()
        self.assertEqual(c.hasta, self.hoy + timedelta(days=3))

    def test_pantalla_de_ingreso_carne_y_permisos(self):
        from .servicios import codigo_carne, por_codigo

        insc = inscribir(self.ana, self.gym, self.cajero, inicio=self.hoy)
        self.assertIsNone(por_codigo(codigo_carne(insc)[:-1] + "x"))  # un código inventado no sirve
        self.assertEqual(por_codigo(codigo_carne(insc).lower()), insc)
        self.client.force_login(self.vendedor)
        url = reverse("cobranzas:ingreso")
        r = self.client.get(url, {"q": codigo_carne(insc)})
        self.assertContains(r, "Ana Torres")
        self.assertContains(r, "Aún no paga")
        self.assertNotContains(r, 'name="permitir"')  # el vendedor no cobra: no puede dejar pasar
        r = self.client.post(reverse("cobranzas:ingreso_registrar", args=[insc.pk]), {"permitir": "1", "nota": "x"})
        self.assertFalse(insc.asistencias.exists())
        self.client.force_login(self.cajero)
        self.client.post(reverse("cobranzas:ingreso_registrar", args=[insc.pk]), {"permitir": "1", "nota": "paga luego"})
        self.assertTrue(insc.asistencias.get().con_permiso)
        self.assertContains(self.client.get(reverse("cobranzas:carne", args=[insc.pk])), "<svg")
        self.assertContains(self.client.get(reverse("cobranzas:cuenta", args=[self.ana.pk])), reverse("cobranzas:carne", args=[insc.pk]))
        a = Ajustes.cargar()
        a.funciones_inactivas = ["ingreso"]
        a.save()
        self.assertRedirects(self.client.get(url), reverse("cobranzas:inicio"))  # función apagada

    def test_precio_nuevo_del_plan_para_los_inscritos(self):
        ana = inscribir(self.ana, self.gym, self.cajero, inicio=self.hoy)
        beto = Cliente.objects.create(nombre="Beto Ruiz", telefono="987111222")
        beca = inscribir(beto, self.gym, self.cajero, inicio=self.hoy, precio=D("70"))
        self.client.force_login(self.jefe)
        datos = {"nombre": self.gym.nombre, "precio": "100", "frecuencia": "MEN", "num_cuotas": "0", "matricula": "0", "orden": "0",
                 "activo": "on", "aplicar_inscritos": "on"}
        r = self.client.post(reverse("cobranzas:plan_editar", args=[self.gym.pk]), datos)
        self.assertContains(r, "Avisar")
        self.assertEqual([a["insc"].pk for a in r.context["avisos"]], [ana.pk])  # el de precio especial se queda
        ana.refresh_from_db()
        beca.refresh_from_db()
        self.assertEqual((ana.precio, beca.precio), (D("100"), D("70")))
        self.assertEqual(ana.cuotas.get(numero=1).monto, D("100"))  # vence hoy y no se pagó: ya con el precio nuevo


class PaquetesTests(Base):
    """Paquete de sesiones (5 masajes): cada sesión se descuenta en la cuenta del cliente o al cobrar su cita."""

    def setUp(self):
        super().setUp()
        from productos.models import Producto
        from productos.servicios import asegurar_variante_unica

        masaje = Producto.objects.create(nombre="Masaje", tipo=Producto.Tipo.SERVICIO, precio=D("60"), maneja_stock=False, duracion_min=60)
        self.masaje = asegurar_variante_unica(masaje)
        self.paq = Plan.objects.create(nombre="5 masajes", precio=D("250"), frecuencia=Plan.Frecuencia.UNICO, duracion_dias=90,
                                       clases=5, servicio=self.masaje)
        self.insc = inscribir(self.ana, self.paq, self.cajero)
        cobrar(self.ana, [q.pk for q in pendientes(self.ana)], D("250"), "EFE", self.cajero)

    def test_usar_sesiones_varias_el_mismo_dia_y_se_acaba(self):
        from .servicios import paquete_para, usar_sesion

        self.assertEqual(paquete_para(self.ana, self.masaje).quedan, 5)
        for _ in range(5):
            usar_sesion(self.insc, self.cajero)
        self.assertIsNone(paquete_para(self.ana, self.masaje))
        with self.assertRaises(CobranzaError):
            usar_sesion(self.insc, self.cajero)

    def test_por_cobrar_con_paquete_sin_venta(self):
        from datetime import time

        from citas.models import Cita
        from personal.models import Persona

        p = Persona.objects.create(nombre="Rosa")
        c = Cita.objects.create(profesional=p, fecha=self.hoy, inicio=time(10), fin=time(11), servicio=self.masaje,
                                servicio_nombre="Masaje", nombre=self.ana.nombre, cliente=self.ana, estado=Cita.Estado.ATENDIDA, creada_por=self.cajero)
        self.client.force_login(self.cajero)
        self.assertContains(self.client.get(reverse("citas:por_cobrar")), "Con su paquete (quedan 5)")
        self.client.post(reverse("citas:con_paquete", args=[c.pk]))
        c.refresh_from_db()
        self.assertTrue(c.cobrada)
        self.assertIsNone(c.venta)
        self.assertEqual(self.insc.asistencias.count(), 1)
        # sin Cobranzas no aparece: todo se cobra en Vender
        a = Ajustes.cargar()
        a.modulos_inactivos = ["cobranzas"]
        a.save()
        c2 = Cita.objects.create(profesional=p, fecha=self.hoy, inicio=time(12), fin=time(13), servicio=self.masaje,
                                servicio_nombre="Masaje", nombre=self.ana.nombre, cliente=self.ana, estado=Cita.Estado.ATENDIDA, creada_por=self.cajero)
        self.assertNotContains(self.client.get(reverse("citas:por_cobrar")), "Con su paquete (quedan")

    def test_registrar_sesion_desde_la_cuenta(self):
        self.client.force_login(self.cajero)
        self.assertContains(self.client.get(reverse("cobranzas:cuenta", args=[self.ana.pk])), "Registrar sesión")
        self.client.post(reverse("cobranzas:sesion", args=[self.insc.pk]))
        self.assertEqual(self.insc.asistencias.count(), 1)
        self.assertContains(self.client.get(reverse("cobranzas:cuenta", args=[self.ana.pk])), "4 sesiones")

    def test_formulario_del_plan_con_servicio(self):
        self.client.force_login(self.jefe)
        r = self.client.get(reverse("cobranzas:plan_nuevo"))
        self.assertContains(r, "Servicio del paquete")
        r = self.client.post(reverse("cobranzas:plan_nuevo"), {"nombre": "10 terapias", "precio": "400", "frecuencia": "UNI", "num_cuotas": "1",
                                                              "matricula": "0", "duracion_dias": "120", "clases": "", "servicio": self.masaje.pk,
                                                              "activo": "on", "orden": "0"})
        self.assertContains(r, "necesita cuántas sesiones")


class FichaDelClienteTests(Base):
    """La tarjeta grande de la ficha suma fiado y cuotas: antes decía «No debe nada» con cuotas impagas al lado."""

    def test_la_ficha_suma_las_cuotas_y_oculta_el_fiado_si_no_se_fia(self):
        inscribir(self.ana, self.gym, self.jefe, inicio=sumar_meses(self.hoy, -2, self.hoy.day))
        self.client.force_login(self.jefe)
        url = reverse("clientes:detalle", args=[self.ana.pk])
        r = self.client.get(url)
        self.assertEqual(r.context["deuda_total"], D("270"))
        self.assertContains(r, "en cuotas")
        self.assertNotContains(r, "No debe nada")
        self.assertContains(r, "Estado de cuenta (fiado)")  # acepta Fiado (lo de siempre)
        a = Ajustes.cargar()
        a.metodos_pago = ["EFE", "YAP"]  # un gimnasio que no fía
        a.save()
        r = self.client.get(url)
        self.assertNotContains(r, "Estado de cuenta (fiado)")
        self.assertNotContains(r, "formato=a4")
        self.assertContains(r, "Debe")


class ReciboImagenTests(Base):
    def test_recibo_como_imagen_y_el_mismo_texto(self):
        from io import BytesIO

        from PIL import Image

        from core.recibo import a_png
        from .servicios import lineas_recibo, texto_recibo

        insc = inscribir(self.ana, self.gym, self.cajero)
        pago = cobrar(self.ana, list(insc.cuotas.values_list("pk", flat=True)[:1]), D("90"), "EFE", self.cajero)
        texto = texto_recibo(pago, "Vida Activa Gym")
        self.assertIn("*Vida Activa Gym*", texto)
        self.assertIn("*Pagó (Efectivo): S/ 90.00*", texto)
        self.assertIn("¡Gracias!", texto)
        # la imagen sale de las mismas líneas; con más cuotas, más alta
        alto = Image.open(BytesIO(a_png(lineas_recibo(pago, "Vida Activa Gym")))).height
        self.assertGreater(Image.open(BytesIO(a_png(lineas_recibo(pago, "Vida Activa Gym") + [("item", "Otra", "S/ 1.00")] * 3))).height, alto)
        self.client.force_login(self.cajero)
        r = self.client.get(reverse("cobranzas:cuenta", args=[self.ana.pk]))
        self.assertContains(r, reverse("cobranzas:recibo_imagen", args=[pago.pk]))
        r = self.client.get(reverse("cobranzas:recibo_imagen", args=[pago.pk]))
        self.assertEqual((r.status_code, r["Content-Type"]), (200, "image/png"))
        from urllib.parse import unquote

        from core.recibo import token
        enlace = f"http://testserver/r/{token('c', pago.pk)}/"
        self.assertIn(f"Ver tu recibo: {enlace}", unquote(self.client.get(reverse("cobranzas:cuenta", args=[self.ana.pk])).content.decode()))
        self.client.logout()
        self.assertContains(self.client.get(enlace), "og:image")  # sin usuario: lo abre el socio
        self.client.force_login(User.objects.create_user("nadie", password="x-clave-123"))  # sin permiso de cobranzas
        self.assertEqual(self.client.get(reverse("cobranzas:recibo_imagen", args=[pago.pk])).status_code, 403)


class FichaPrincipalTests(Base):
    """La ficha del cliente es la principal; la cuenta de Mensualidades es para cobrar. Cada una dice cuál es."""

    def setUp(self):
        super().setUp()
        a = Ajustes.cargar()
        a.funciones_inactivas = []  # con Control de ingreso
        a.save()

    def _insc(self, insc):
        from .servicios import para_ingreso

        return para_ingreso(Inscripcion.objects.filter(pk=insc.pk)).get()

    def test_ficha_y_cuenta_dicen_que_pantalla_son_y_la_fecha_lejana_lleva_anio(self):
        from .servicios import dia_mes, estado_ingreso

        self.assertEqual(dia_mes(date(2026, 11, 15), date(2026, 12, 27)), "15/11")
        self.assertEqual(dia_mes(date(2027, 11, 15), date(2026, 12, 27)), "15/11/2027")
        anual = Plan.objects.create(nombre="Anual", precio=D("900"), frecuencia=Plan.Frecuencia.ANUAL)
        insc = inscribir(self.ana, anual, self.cajero, inicio=self.hoy)
        cobrar(self.ana, list(insc.cuotas.values_list("pk", flat=True)), D("900"), "EFE", self.cajero)
        self.client.force_login(self.jefe)
        r = self.client.get(reverse("clientes:detalle", args=[self.ana.pk]))
        self.assertContains(r, "Ficha del cliente")
        hasta = estado_ingreso(self._insc(insc))["hasta"]
        self.assertNotEqual(hasta.year, self.hoy.year)
        self.assertContains(r, f"Al día hasta el {hasta:%d/%m/%Y}")  # en la tarjeta de la ficha, con el año
        self.assertContains(self.client.get(reverse("cobranzas:cuenta", args=[self.ana.pk])), "Cuenta de ")


class ReporteColorTests(Base):
    def test_el_porcentaje_cobrado_tiene_color_segun_lo_ya_vencido(self):
        """Verde desde 90 %, amarillo desde 70 %, rojo debajo; lo que aún no vence no cuenta para el color."""
        insc = inscribir(self.ana, self.gym, self.cajero, inicio=self.hoy.replace(day=1))
        q = insc.cuotas.get(vence__month=self.hoy.month, vence__year=self.hoy.year)
        self.client.force_login(self.jefe)
        url = reverse("cobranzas:reporte") + f"?mes={self.hoy:%Y-%m}"
        r = self.client.get(url)
        self.assertEqual(r.context["color_pct"], "danger" if q.vence <= self.hoy else "light border")
        cobrar(self.ana, [q.pk], D("90"), "EFE", self.cajero)
        self.assertEqual(self.client.get(url).context["color_pct"], "success" if q.vence <= self.hoy else "light border")


class DemoAcademiaTests(TestCase):
    def test_demo_de_la_academia_de_talleres(self):
        """Academia (no gimnasio): alumnos con apoderado, matrícula, horarios con profesor y la asistencia con sus palabras."""
        from io import StringIO

        from django.core.management import call_command

        from .models import Asistencia, Clase

        call_command("datos_demo", "--rubro", "ACA", stdout=StringIO())
        a = Ajustes.cargar()
        self.assertEqual(a.rubro, "ACA")
        self.assertTrue(a.usa_ingreso and a.usa_clases)
        self.assertNotIn("CRE", a.metodos_aceptados)  # no fía
        self.assertTrue(Inscripcion.objects.exclude(alumno="").exists())  # paga el papá, va el hijo
        self.assertTrue(Plan.objects.filter(nombre="Guitarra", matricula__gt=0).exists())
        self.assertEqual(Clase.objects.count(), 9)
        self.assertTrue(Asistencia.objects.exists())
        self.client.force_login(User.objects.get(username="admin"))
        r = self.client.get(reverse("cobranzas:ingreso"))
        self.assertContains(r, "Vinieron hoy")
        self.assertEqual(r.context["AYUDA"]["titulo"], "Asistencia")  # la ayuda también dice alumno y Asistencia
        self.assertNotContains(r, "socio")
        self.assertTrue(User.objects.filter(username="profesor", groups__name="Profesor").exists())
