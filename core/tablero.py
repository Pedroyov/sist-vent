"""
Inicio (tablero): atajos, pendientes y números del día según los permisos de cada usuario.

Cada módulo nuevo agrega aquí su parte, por ejemplo:

    if puede(self.user, "ventas.vender"):
        self.atajos.append({"texto": "Vender", "url": reverse("ventas:pos"),
                            "icono": "bi-cart3", "color": "success"})
    if puede(self.user, "ventas.ver"):
        self.tarjetas.append({"titulo": "Ventas de hoy", "valor": soles(total),
                              "icono": "bi-graph-up", "color": "primary", "url": ...})
    self.pendientes.append(_pend("5 productos con stock bajo", reverse(...), "bi-box-seam", "danger"))
"""
from datetime import timedelta

from django.urls import reverse
from django.utils import timezone

from .permisos import puede
from .turnos import por_confirmar
from .utils import dias


def _pend(texto, url, icono="bi-exclamation-circle", color="warning", detalle=""):
    return {"texto": texto, "url": url, "icono": icono, "color": color, "detalle": detalle}


def _plural(n, singular, plural=None):
    return f"{n} {singular if n == 1 else (plural or singular + 's')}"


class Tablero:
    def __init__(self, user):
        self.user = user
        self.hoy = timezone.localdate()
        self.atajos = []
        self.pendientes = []
        self.tarjetas = []
        self.caja = None
        h = timezone.localtime().hour
        self.saludo = "Buenos días" if h < 12 else "Buenas tardes" if h < 19 else "Buenas noches"

    def construir(self):
        self._atajos()
        self._configuracion()
        if puede(self.user, "caja.usar", "caja.ver"):
            self._caja()
        if puede(self.user, "mesas.atender", "mesas.cobrar"):
            self._mesas()
        if puede(self.user, "reservas.ver"):
            self._reservas()
        if puede(self.user, "citas.ver", "citas.gestionar", "citas.mi_agenda"):
            self._citas()
        for clase in ("pedidos", "ordenes"):
            if puede(self.user, f"{clase}.ver"):
                self._encargos(clase)
        if puede(self.user, "ventas.vender", "ventas.ver"):
            self._ventas()
        if puede(self.user, "cobranzas.ver"):
            self._cobranzas()
        if puede(self.user, "clientes.ver"):
            self._clientes()
        self._cumpleanos()
        if puede(self.user, "productos.ver"):
            self._productos()
        if puede(self.user, "productos.agotar", "mesas.atender", "mesas.cocina"):
            self._porciones()
        if puede(self.user, "facturacion.ver"):
            self._facturacion()
        elif puede(self.user, "ventas.ver"):
            self._por_hacer()
        if puede(self.user, "compras.ver"):
            self._compras()
        if puede(self.user, "caja.ver", "caja.usar", "mesas.cobrar"):
            self._impresion()
        if puede(self.user, "ventas.conciliar"):
            self._conciliacion()
        if puede(self.user, "caja.ver"):
            self._bienes()
        if puede(self.user, "reportes.ver"):
            self._meta()
        return self

    def _meta(self):
        """La meta de ventas del mes: su avance en una tarjeta y un aviso si a este ritmo no se llega."""
        from reportes.metas import avance

        from .templatetags.sis import soles

        m = avance(self.hoy)
        if not m:
            return
        self.tarjetas.append({"titulo": f"Meta de {m['mes']}", "valor": f"{m['pct']} %", "icono": "bi-bullseye",
                              "color": "success" if m["cumplida"] or m["va_bien"] else "warning", "url": reverse("reportes:inicio") + "?p=mes"})
        if not m["cumplida"] and not m["va_bien"] and self.hoy.day >= 7:
            self.pendientes.append(_pend(f"A este ritmo cerrarías {m['mes']} con {soles(m['proyeccion'])} de tu meta de {soles(m['meta'])}",
                                         reverse("reportes:inicio") + "?p=mes", "bi-bullseye", "warning",
                                         f"Faltan {soles(m['falta'])}: {soles(m['por_dia'])} por día."))


    def _bienes(self):
        """Máquinas y equipos a los que ya les toca mantenimiento (función «Bienes del negocio»)."""
        from core.models import Ajustes

        if not Ajustes.cargar().usa_bienes:
            return
        from caja.bienes import por_revisar

        lista = por_revisar(self.hoy)
        if lista:
            texto = f"Toca mantenimiento: {lista[0].nombre}" + (f" y {_plural(len(lista) - 1, 'más', 'más')}" if len(lista) > 1 else "")
            url = reverse("caja:bien", args=[lista[0].pk]) if len(lista) == 1 else reverse("caja:bienes")
            self.pendientes.append(_pend(texto, url, "bi-tools", "warning"))

    def _por_hacer(self):
        """Sin el módulo de facturación: boletas o facturas que pidieron los clientes y aún no se hacen aparte."""
        from ventas.models import Venta

        n = Venta.objects.filter(pide_comprobante__in=("B", "F"), comprobante_aparte_en__isnull=True).exclude(estado=Venta.Estado.ANULADA).count()
        if n:
            self.pendientes.append(_pend(f"{_plural(n, 'boleta o factura', 'boletas o facturas')} por hacer", reverse("ventas:por_hacer"),
                                         "bi-receipt-cutoff", "warning", "La pidieron al cobrar: hazla aparte y mándala por WhatsApp."))

    def _impresion(self):
        """Impresión automática: avisa si la estación (PC de caja) no responde o si algo no se pudo imprimir."""
        from impresion.servicios import activa, estado_cola

        if not activa():
            return
        e = estado_cola()
        if not e["estacion"]:
            self.pendientes.append(_pend("La estación de impresión no responde", reverse("impresion:cola"), "bi-printer", "danger",
                                         (f"{_plural(e['pendientes'], 'impresión', 'impresiones')} en cola. " if e["pendientes"] else "")
                                         + "Prende la PC de caja y abre la Estación de impresión."))
        elif e["errores"]:
            self.pendientes.append(_pend(f"{_plural(e['errores'], 'impresión', 'impresiones')} no salieron", reverse("impresion:cola"),
                                         "bi-printer", "warning", "Revisa la ticketera y reimprime desde la cola."))

    def _conciliacion(self):
        """Yape, Plin, tarjeta o transferencias con movimiento y sin conciliar hace más de 2 días."""
        from ventas.conciliacion import pendientes

        for p in pendientes(self.hoy):
            self.pendientes.append(_pend(f"{p['nombre']} sin conciliar desde el {p['desde']:%d/%m}", reverse("ventas:conciliar"),
                                         "bi-bank", "warning", f"{_plural(p['dias'], 'día')} con cobros sin comparar con el banco."))

    def _compras(self):
        """Pagos a proveedores vencidos o que vencen en los próximos 7 días."""
        from compras.servicios import vencen_pronto

        lista = vencen_pronto(7)
        if not lista:
            return
        vencidas = [c for c in lista if c.vence < self.hoy]
        total = sum(c.saldo for c in (vencidas or lista))
        texto = (f"{_plural(len(vencidas), 'pago')} a proveedores vencido{'s' if len(vencidas) != 1 else ''}" if vencidas
                 else f"{_plural(len(lista), 'pago')} a proveedores vence{'n' if len(lista) != 1 else ''} esta semana")
        self.pendientes.append(_pend(texto, reverse("compras:por_pagar"), "bi-truck", "danger" if vencidas else "warning",
                                     f"S/ {total:.2f} en total."))

    def _facturacion(self):
        """Comprobantes que SUNAT aún no recibe: pasado el plazo pierden validez."""
        from datetime import timedelta

        from facturacion.servicios import atrasados, vence_envio

        lista = list(atrasados()[:50])
        if not lista:
            return
        vence = min(vence_envio(c) for c in lista)
        urgente = vence <= self.hoy + timedelta(days=1)
        self.pendientes.insert(0, _pend(
            f"{_plural(len(lista), 'comprobante')} sin aceptar por SUNAT", reverse("facturacion:lista") + "?estado=falta",
            "bi-receipt-cutoff", "danger" if urgente else "warning",
            f"El más antiguo vence el {vence:%d/%m}. Reenvíalos; si siguen fallando, revisa el internet o el proveedor."))

    def _atajos(self):
        from .glosario import palabras
        from .models import Ajustes

        a, u, t = self.atajos, self.user, palabras(Ajustes.cargar())
        if puede(u, "mesas.cocina"):
            a.append({"texto": "Pantalla de cocina", "url": reverse("mesas:cocina"), "icono": "bi-fire", "color": "warning"})
        if puede(u, "mesas.atender", "mesas.cobrar"):
            a.append({"texto": "Mesas", "url": reverse("mesas:mapa"), "icono": "bi-grid-3x3-gap", "color": "danger"})
        if puede(u, "citas.ver", "citas.gestionar"):
            a.append({"texto": "Citas", "url": reverse("citas:agenda"), "icono": "bi-calendar2-week", "color": "primary"})
        if puede(u, "citas.gestionar"):
            a.append({"texto": "Nueva cita", "url": reverse("citas:nueva"), "icono": "bi-calendar-plus", "color": "info"})
        # «Cliente sin cita»: quien atiende (su propio cliente) o quien hace las dos cosas, agendar y cobrar (la recepción).
        # Solo con el módulo Citas: sin él, esos permisos no existen.
        if (puede(u, "citas.mi_agenda") and not puede(u, "citas.gestionar")) or (puede(u, "citas.gestionar") and puede(u, "ventas.vender")):
            a.append({"texto": "Cliente sin cita", "url": reverse("citas:registrar"), "icono": "bi-person-plus", "color": "success"})
        if puede(u, "citas.mi_agenda"):
            a.append({"texto": "Mi agenda", "url": reverse("citas:mi_agenda"), "icono": "bi-person-badge", "color": "success"})
        if puede(u, "pedidos.gestionar"):
            a.append({"texto": "Nuevo pedido", "url": reverse("encargos:nuevo", args=["pedidos"]), "icono": "bi-bag-plus", "color": "primary"})
        if puede(u, "ordenes.gestionar"):
            a.append({"texto": "Nueva orden", "url": reverse("encargos:nuevo", args=["ordenes"]), "icono": "bi-tools", "color": "primary"})
        if puede(u, "reservas.ver"):
            a.append({"texto": "Reservas", "url": reverse("reservas:agenda"), "icono": "bi-calendar-event", "color": "primary"})
        if puede(u, "delivery.atender", "delivery.cobrar"):
            a.append({"texto": "Delivery", "url": reverse("mesas:pedidos"), "icono": "bi-scooter", "color": "danger"})
        if puede(u, "delivery.repartir"):
            a.append({"texto": "Mis entregas", "url": reverse("mesas:mis_entregas"), "icono": "bi-geo-alt", "color": "danger"})
        if puede(u, "cobranzas.ingreso"):
            aj = Ajustes.cargar()
            if aj.usa_ingreso:
                from .glosario import palabras

                t = palabras(aj)
                a.append({"texto": t["ingreso"], "url": reverse("cobranzas:ingreso"), "icono": t["ingreso_icono"], "color": "success"})
            if aj.usa_clases:
                a.append({"texto": "Clases", "url": reverse("cobranzas:clases"), "icono": "bi-people-fill", "color": "info"})
        if puede(u, "cobranzas.ver"):
            a.append({"texto": t["cobranzas"], "url": reverse("cobranzas:inicio"), "icono": "bi-calendar-check", "color": "primary"})
        if puede(u, "cobranzas.inscribir"):
            a.append({"texto": t["inscribir"], "url": reverse("cobranzas:inscribir"), "icono": "bi-person-plus", "color": "info"})
        if puede(u, "ventas.vender"):
            a.append({"texto": t["vender"], "url": reverse("ventas:pos"), "icono": "bi-cart-plus", "color": "success"})
        if puede(u, "ventas.vender", "ventas.ver"):
            a.append({"texto": "Ventas de hoy" if puede(u, "ventas.ver") else "Mis ventas", "url": reverse("ventas:lista"),
                      "icono": "bi-receipt", "color": "primary"})
        if puede(u, "clientes.ver"):
            a.append({"texto": "Clientes", "url": reverse("clientes:lista"), "icono": "bi-people", "color": "secondary"})
        if puede(u, "productos.ver"):
            a.append({"texto": t["productos"], "url": reverse("productos:lista"), "icono": "bi-box-seam", "color": "success"})
        if puede(u, "productos.stock"):
            a.append({"texto": "Movimientos de stock", "url": reverse("productos:kardex"), "icono": "bi-arrow-left-right", "color": "info"})
        if puede(u, "reportes.ver"):
            a.append({"texto": "Reportes", "url": reverse("reportes:inicio"), "icono": "bi-bar-chart", "color": "info"})
        if puede(u, "config.negocio"):
            a.append({"texto": "Datos del negocio", "url": reverse("core:datos_negocio"), "icono": "bi-shop", "color": "primary"})
        if puede(u, "config.usuarios"):
            a.append({"texto": "Usuarios", "url": reverse("core:usuario_lista"), "icono": "bi-person-gear", "color": "secondary"})

    def _configuracion(self):
        from .models import Ajustes

        if puede(self.user, "config.negocio") and not Ajustes.cargar().nombre:
            self.pendientes.append(_pend("Completa los datos del negocio", reverse("core:datos_negocio"), "bi-shop",
                                         detalle="Nombre, logo, RUC y contacto: salen en el ingreso y en los tickets."))

    def _caja(self):
        from caja.models import SesionCaja

        if puede(self.user, "caja.usar"):
            mia = SesionCaja.abierta_de(self.user)
            if mia is None:
                self.atajos.insert(0, {"texto": "Abrir caja", "url": reverse("caja:mi_caja"), "icono": "bi-unlock", "color": "warning"})
                if puede(self.user, "ventas.vender"):
                    self.pendientes.append(_pend("Abre tu caja para empezar a cobrar", reverse("caja:mi_caja"), "bi-safe2", "warning"))
            else:
                self.atajos.append({"texto": "Mi caja", "url": reverse("caja:sesion", args=[mia.pk]), "icono": "bi-safe2", "color": "dark"})
                if mia.de_dias_anteriores:
                    self.pendientes.append(_pend(f"Tu caja sigue abierta desde el {timezone.localtime(mia.abierta_en):%d/%m}",
                                                 reverse("caja:cerrar", args=[mia.pk]), "bi-safe2", "danger", "Ciérrala y abre una nueva."))
        if puede(self.user, "caja.ver"):
            viejas = [s for s in SesionCaja.objects.filter(estado=SesionCaja.Estado.ABIERTA).exclude(usuario=self.user).select_related("usuario")
                      if s.de_dias_anteriores]
            for s in viejas:
                self.pendientes.append(_pend(f"La caja de {s.usuario.get_full_name() or s.usuario.username} sigue abierta desde el {timezone.localtime(s.abierta_en):%d/%m}",
                                             reverse("caja:sesion", args=[s.pk]), "bi-safe2", "danger"))

    def _mesas(self):
        from mesas.models import Cuenta, Mesa

        abiertas = Cuenta.objects.filter(estado=Cuenta.Estado.ABIERTA)
        total = Mesa.objects.filter(activa=True).count()
        ocupadas = abiertas.filter(mesa__isnull=False).count()
        if total:
            self.tarjetas.append({"titulo": "Mesas ocupadas", "valor": f"{ocupadas} de {total}", "icono": "bi-grid-3x3-gap",
                                  "color": "danger" if ocupadas else "secondary", "url": reverse("mesas:mapa")})
        if puede(self.user, "mesas.cobrar"):
            n = abiertas.filter(pidio_cuenta=True).count()
            if n:
                self.pendientes.append(_pend(f"{_plural(n, 'mesa')} pidió la cuenta" if n == 1 else f"{n} mesas pidieron la cuenta",
                                             reverse("mesas:mapa"), "bi-receipt", "warning"))

    def _reservas(self):
        from reservas.servicios import atrasadas, cerrar_pasadas, resumen_dia
        from reservas.models import Reserva

        cerrar_pasadas(self.hoy)
        r = resumen_dia(self.hoy)
        url = reverse("reservas:agenda")
        self.tarjetas.append({"titulo": f"Reservas de hoy · {_plural(r['personas'], 'persona')}" if r["n"] else "Reservas de hoy", "valor": r["n"],
                              "icono": "bi-calendar-event", "color": "primary" if r["n"] else "secondary", "url": url})
        tarde = atrasadas()
        if tarde:
            nombres = ", ".join(f"{x.nombre} ({x.hora:%H:%M})" for x in tarde[:3])
            self.pendientes.append(_pend(f"{_plural(len(tarde), 'reserva')} sin llegar: {nombres}", url, "bi-hourglass-bottom", "danger",
                                         "Márcalas como «Llegaron» o «No vino»."))
        if puede(self.user, "reservas.gestionar"):
            n = por_confirmar(Reserva, self.hoy)
            if n:
                self.pendientes.append(_pend(f"{_plural(n, 'reserva')} por confirmar (hoy y mañana)", url, "bi-whatsapp", "warning",
                                             "Confírmalas por WhatsApp."))

    def _encargos(self, clase):
        from encargos.models import Encargo
        from encargos.servicios import conteos

        tipo = Encargo.Tipo.SERVICIO if clase == "ordenes" else Encargo.Tipo.PEDIDO
        c = conteos(tipo, self.hoy)
        url = reverse("encargos:lista", args=[clase])
        nombre = ("orden", "órdenes") if clase == "ordenes" else ("pedido", "pedidos")
        self.tarjetas.append({"titulo": f"{nombre[1].capitalize()} para hoy", "valor": c["hoy"],
                              "icono": "bi-tools" if clase == "ordenes" else "bi-bag-check", "color": "primary" if c["hoy"] else "secondary",
                              "url": url + "?ver=hoy"})
        if c["atrasados"]:
            self.pendientes.append(_pend(f"{_plural(c['atrasados'], nombre[0], nombre[1])} atrasad{'a' if clase == 'ordenes' else 'o'}"
                                         f"{'s' if c['atrasados'] != 1 else ''}", url + "?ver=atrasados", "bi-hourglass-bottom", "danger"))
        if c["listos"]:
            self.pendientes.append(_pend(f"{_plural(c['listos'], nombre[0], nombre[1])} list{'a' if clase == 'ordenes' else 'o'}"
                                         f"{'s' if c['listos'] != 1 else ''} por entregar", url + "?ver=listos", "bi-box-seam", "info"))

    def _citas(self):
        from citas.models import Cita
        from personal.models import Persona
        from citas.servicios import cerrar_pasadas, resumen_dia

        cerrar_pasadas(self.hoy)
        todas = puede(self.user, "citas.ver", "citas.gestionar")
        mio = None if todas else Persona.objects.filter(usuario=self.user, atiende_citas=True).first()
        if not todas and mio is None:
            return
        r = resumen_dia(self.hoy, mio)
        url = reverse("citas:agenda") if todas else reverse("citas:mi_agenda")
        self.tarjetas.append({"titulo": "Citas de hoy" if todas else "Mis citas de hoy", "valor": r["n"], "icono": "bi-calendar2-week",
                              "color": "primary" if r["n"] else "secondary", "url": url})
        if todas and not Persona.objects.filter(atiende_citas=True).exists() and puede(self.user, "personal.editar"):
            self.pendientes.append(_pend("Registra a tu personal y sus horarios para empezar a dar citas", reverse("personal:lista"),
                                         "bi-people", "primary"))
        if puede(self.user, "ventas.vender", "citas.gestionar"):
            from citas.servicios import contar_por_cobrar

            n = contar_por_cobrar()
            if n:
                self.pendientes.append(_pend(f"{_plural(n, 'servicio')} hecho{'s' if n != 1 else ''} por cobrar", reverse("citas:por_cobrar"),
                                             "bi-scissors", "info", "El personal ya avisó: cóbralos en caja."))
        if puede(self.user, "citas.gestionar"):
            n = por_confirmar(Cita, self.hoy)
            if n:
                self.pendientes.append(_pend(f"{_plural(n, 'cita')} por confirmar (hoy y mañana)", url, "bi-whatsapp", "warning",
                                             "Confírmalas por WhatsApp."))

    def _ventas(self):
        from ventas.models import Venta
        from ventas.servicios import resumen

        from .templatetags.sis import soles

        hoy = Venta.objects.filter(**dias("fecha", self.hoy))
        todas = puede(self.user, "ventas.ver")
        if not todas:
            hoy = hoy.filter(usuario=self.user)
        r = resumen(hoy)
        self.tarjetas.append({"titulo": "Vendido hoy" if todas else "Mis ventas de hoy", "valor": soles(r["total"]),
                              "icono": "bi-cash-stack", "color": "primary", "url": reverse("ventas:lista")})
        self.tarjetas.append({"titulo": f"Venta{'s' if r['n'] != 1 else ''} hoy", "valor": r["n"], "icono": "bi-receipt",
                              "color": "info", "url": reverse("ventas:lista")})
        self.caja = r if todas and r["n"] else None

    def _cobranzas(self):
        from cobranzas.models import Plan
        from cobranzas.servicios import al_dia, resumen

        from .templatetags.sis import soles

        if not Plan.objects.exists():
            if puede(self.user, "cobranzas.gestionar"):
                self.pendientes.append(_pend("Crea tus planes de cobranza", reverse("cobranzas:planes"), "bi-calendar-check", "primary",
                                             "El precio y cada cuánto se paga (mensual, por curso, pago único)."))
            return
        al_dia()
        r = resumen()
        self.tarjetas.append({"titulo": "Cobrado este mes (cuotas)", "valor": soles(r["cobrado_mes"]), "icono": "bi-cash-coin",
                              "color": "success", "url": reverse("cobranzas:inicio")})
        self.tarjetas.append({"titulo": "Cuotas vencidas", "valor": soles(r["vencido"]), "icono": "bi-exclamation-circle",
                              "color": "danger" if r["vencido"] else "secondary", "url": reverse("cobranzas:morosos")})
        if r["morosos"]:
            self.pendientes.append(_pend(f"{_plural(r['morosos'], 'persona')} con cuotas vencidas ({soles(r['vencido'])})",
                                         reverse("cobranzas:morosos"), "bi-calendar-x", "danger", "Mándales el recordatorio por WhatsApp."))
        if puede(self.user, "cobranzas.gestionar"):
            from cobranzas.models import Config
            from cobranzas.servicios import ya_no_vienen

            n = len(ya_no_vienen())
            if n:
                self.pendientes.append(_pend(f"{_plural(n, 'socio')} ya no {'viene' if n == 1 else 'vienen'}", reverse("cobranzas:ausentes"),
                                             "bi-person-dash", "secondary", f"Más de {Config.cargar().dias_baja} días sin pagar. Revisa y dales de baja."))
        if r["por_vencer"]:
            self.pendientes.append(_pend(f"Cuotas por vencer: {soles(r['por_vencer'])}", reverse("cobranzas:morosos") + "?ver=proximos",
                                         "bi-hourglass-split", "warning"))

    def _clientes(self):
        from clientes.servicios import total_por_cobrar

        from .templatetags.sis import soles

        total = total_por_cobrar()
        if total > 0:
            self.tarjetas.append({"titulo": "Por cobrar (fiado)", "valor": soles(total), "icono": "bi-journal-text",
                                  "color": "warning", "url": reverse("clientes:lista") + "?ver=deben"})
            from clientes.servicios import vencidos

            atrasos = vencidos()
            if atrasos:
                monto = sum(a["monto"] for a in atrasos.values())
                self.pendientes.append(_pend(f"{_plural(len(atrasos), 'cliente')} con fiado vencido", reverse("clientes:lista") + "?ver=vencido",
                                             "bi-journal-x", "danger", f"{soles(monto)} vencido. Recuérdales desde su ficha."))

    def _cumpleanos(self):
        """Clientes que cumplen años hoy y aún no se les saludó; y, para quien administra al personal, el equipo."""
        from clientes.servicios import cumpleanos

        hoy = [f["cliente"] for f in cumpleanos(self.hoy) if not f["saludado"]] if puede(self.user, "clientes.ver") else []
        if hoy:
            texto = f"Hoy cumple {hoy[0].nombre}" + (f" y {_plural(len(hoy) - 1, 'más', 'más')}" if len(hoy) > 1 else "")
            self.pendientes.append(_pend(texto, reverse("clientes:cumpleanos") + "?ver=hoy", "bi-cake2", "success", "Salúdalo por WhatsApp."))
        if puede(self.user, "personal.editar"):
            equipo = [f["persona"] for f in cumpleanos(self.hoy, personal=True)]
            if equipo:
                texto = f"Hoy cumple {equipo[0].nombre} (personal)" + (f" y {_plural(len(equipo) - 1, 'más', 'más')}" if len(equipo) > 1 else "")
                self.pendientes.append(_pend(texto, reverse("clientes:cumpleanos") + "?ver=hoy&de=personal", "bi-cake2", "success"))

    def _porciones(self):
        """Platos con porciones de hoy que se están acabando («quedan 3»)."""
        from productos.servicios import con_pocas_porciones

        lista = con_pocas_porciones()
        if lista:
            rojo = any(p.nivel != "pocas" for p in lista)
            self.pendientes.insert(0, _pend("Quedan pocas porciones", reverse("productos:agotados"), "bi-hourglass-split",
                                            "danger" if rojo else "warning",
                                            ", ".join(f"{p.nombre}: {p.porciones or 'agotado'}" for p in lista[:6])))

    def _productos(self):
        from productos.models import Categoria, Producto
        from productos.servicios import por_reponer

        activos = Producto.objects.filter(activo=True, es_insumo=False).count()
        self.tarjetas.append({"titulo": "Productos activos", "valor": activos, "icono": "bi-box-seam",
                              "color": "success", "url": reverse("productos:lista")})
        reponer = por_reponer().values("producto_id").distinct().count()
        self.tarjetas.append({"titulo": "Por reponer", "valor": reponer, "icono": "bi-exclamation-triangle",
                              "color": "warning" if reponer else "secondary",
                              "url": reverse("productos:lista") + "?estado=reponer"})
        if reponer and puede(self.user, "productos.stock"):
            self.pendientes.append(_pend(f"{_plural(reponer, 'producto')} por reponer",
                                         reverse("productos:lista") + "?estado=reponer", "bi-box-seam", "danger",
                                         "Llegaron a su stock mínimo o se acabaron."))
        from core.models import Ajustes

        if Ajustes.cargar().usa_recetas and puede(self.user, "productos.costos"):
            from productos.recetas import MARGEN_BAJO, bajos

            b = bajos()
            if b:
                self.pendientes.append(_pend(f"{_plural(len(b), 'producto')} con margen bajo", reverse("productos:recetas"), "bi-graph-down",
                                             "warning", f"Ganan menos del {MARGEN_BAJO:.0f} % por su receta: "
                                             + ", ".join(f["nombre"] for f in b[:4]) + (" y más" if len(b) > 4 else "") + "."))
        if Ajustes.cargar().usa_lotes:
            from productos.servicios import por_vencer

            lotes = list(por_vencer(15, self.hoy))
            vencidos = sum(1 for l in lotes if l.vence < self.hoy)
            if lotes:
                self.pendientes.append(_pend(
                    (f"{_plural(vencidos, 'lote vencido', 'lotes vencidos')}" + (" y " if len(lotes) > vencidos else "") if vencidos else "")
                    + (f"{_plural(len(lotes) - vencidos, 'lote')} por vencer en 15 días" if len(lotes) > vencidos else ""),
                    reverse("productos:vencimientos"), "bi-hourglass-split", "danger" if vencidos else "warning",
                    "Véndelos primero o dales de baja."))
        if not activos and puede(self.user, "productos.editar"):
            texto = "Registra tus productos o servicios"
            detalle = "Uno por uno o todos a la vez con la plantilla de Excel."
            if not Categoria.objects.exists():
                detalle = "Empieza creando las categorías (te sugerimos algunas según tu rubro)."
            self.pendientes.append(_pend(texto, reverse("productos:lista"), "bi-box-seam", "primary", detalle))
