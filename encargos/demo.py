"""Pedidos y órdenes de ejemplo para la demo de panadería y de taller (con adelantos y en distintos estados)."""
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.utils import timezone

from .models import Encargo

PEDIDOS = [  # (cliente, celular, días para la entrega, hora, [(producto, cantidad, detalle)], adelanto, estado)
    ("María Quispe", "987111222", 0, "16:00", [("Torta de chocolate", 1, "Feliz cumpleaños Sofía · 8 años")], "35", "LIS"),
    ("Jorge Ramos", "986333444", 1, "10:00", [("Ciento de bocaditos dulces", 2, ""), ("Ciento de bocaditos salados", 1, "")], "100", "PRO"),
    ("Lucía Torres", "985555666", 2, "", [("Torta tres leches", 1, "Sin pasas"), ("Alfajor", 24, "")], "", "PEN"),
    ("Carmen Díaz", "984777888", 3, "18:30", [("Torta personalizada (por kilo)", "2.5", "Diseño de Frozen, 2 pisos")], "80", "PEN"),
]
ORDENES = [  # (cliente, celular, días, equipo, detalle, [(servicio, cantidad)], adelanto, estado); ENT = ya entregada
    ("Julio Mendoza", "987300400", 0, "Celular Motorola G32", "Cambio de batería. Deja cargador.", [("Cambio de batería", 1)], "", "ENT"),
    ("Pedro Huamán", "983222111", 0, "Celular Samsung A54", "Pantalla rota, enciende. Deja funda. Sin chip.",
     [("Cambio de pantalla de celular", 1), ("Mica de vidrio", 1)], "80", "LIS"),
    ("Rosa Medina", "982444333", 1, "Laptop HP 14", "Se calienta y se apaga. Rayón en la tapa. Deja cargador.",
     [("Diagnóstico", 1), ("Mantenimiento de laptop", 1)], "20", "PRO"),
    ("Luis Paredes", "981666555", 2, "2 pantalones de vestir", "Basta 3 cm, color azul y negro.", [("Basta de pantalón", 2)], "", "PEN"),
]


def _variante(nombre):
    from productos.models import Variante

    return Variante.objects.filter(producto__nombre=nombre, activa=True).order_by("orden").first()


def cargar_encargos(rubro):
    from core.models import Rubro
    from ventas.models import MetodoPago

    from .servicios import cambiar_estado, cobrar_adelanto, guardar

    if Encargo.objects.exists():
        return 0
    User = get_user_model()
    usuario = User.objects.filter(username="cajero").first() or User.objects.filter(is_superuser=True).first()
    hoy = timezone.localdate()
    n = 0
    lote = PEDIDOS if rubro == Rubro.PANADERIA else ORDENES
    for fila in lote:
        if rubro == Rubro.PANADERIA:
            nombre, tel, dias, hora, lineas, adelanto, estado = fila
            datos = {"hora_entrega": hora or None}
            items = [{"variante": _variante(p).pk, "cantidad": str(c), "detalle": d} for p, c, d in lineas if _variante(p)]
            tipo = Encargo.Tipo.PEDIDO
        else:
            nombre, tel, dias, equipo, detalle, lineas, adelanto, estado = fila
            from personal.models import Persona

            costura = "pantal" in equipo.lower()
            datos = {"equipo": equipo, "detalle": detalle, "garantia_dias": 30,
                     "tecnico": Persona.objects.filter(activo=True, nombre__icontains="costura" if costura else "técnico").first()}
            items = [{"variante": _variante(p).pk, "cantidad": str(c)} for p, c in lineas if _variante(p)]
            tipo = Encargo.Tipo.SERVICIO
        if not items:
            continue
        if datos.get("hora_entrega"):
            from datetime import time

            h, m = datos["hora_entrega"].split(":")
            datos["hora_entrega"] = time(int(h), int(m))
        e = guardar({"nombre": nombre, "telefono": tel, "fecha_entrega": hoy + timedelta(days=dias), **datos}, items, usuario, tipo=tipo)
        if adelanto:
            try:
                cobrar_adelanto(e, Decimal(adelanto), MetodoPago.EFECTIVO if n % 2 == 0 else MetodoPago.YAPE, usuario, referencia="" if n % 2 == 0 else f"80{n}451")
            except Exception:  # sin caja abierta: queda sin adelanto
                pass
        if estado in ("PRO", "LIS"):
            cambiar_estado(e, "PRO", usuario)
        if estado in ("LIS", "ENT"):
            cambiar_estado(e, "LIS", usuario)
        if estado == "ENT":  # entregada hace 20 días: queda en garantía para probar el reclamo
            from .servicios import entregar

            try:
                entregar(e, usuario, [{"metodo": MetodoPago.EFECTIVO, "monto": str(e.total)}])
                atras = timezone.now() - timedelta(days=20)
                Encargo.objects.filter(pk=e.pk).update(entregado_en=atras, creado=atras - timedelta(days=2), fecha_entrega=atras.date())
            except Exception:  # sin caja abierta: se queda lista
                pass
        n += 1
    return n
