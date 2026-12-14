"""Bienes del negocio para las demos: los equipos típicos de cada rubro, uno con mantenimiento al día y otro atrasado."""
from datetime import timedelta
from decimal import Decimal

from django.utils import timezone

from core.models import Rubro

# (nombre, detalle, años atrás, costo, años que dura, revisar cada meses)
BIENES = {
    Rubro.ACADEMIA: [("Trotadora 1", "Life Fitness T5", 2, "6000", 5, 3), ("Trotadora 2", "Life Fitness T5", 1, "6500", 5, 3),
                     ("Bicicletas de spinning (10)", "", 3, "12000", 6, 6), ("Rack de pesas y discos", "", 4, "4500", 10, None)],
    Rubro.RESTAURANTE: [("Cocina industrial 6 hornillas", "", 3, "4200", 10, 6), ("Refrigeradora vertical", "Coldex", 2, "3800", 8, 6),
                        ("Mesas y sillas del salón", "12 mesas, 48 sillas", 4, "7200", 8, None)],
    Rubro.PANADERIA: [("Horno rotativo", "", 4, "28000", 12, 3), ("Amasadora", "", 3, "6500", 10, 6), ("Vitrina refrigerada", "", 2, "3500", 8, 6)],
    Rubro.PELUQUERIA: [("Sillones de corte (3)", "", 2, "3600", 6, None), ("Lavacabezas", "", 2, "1800", 6, 12),
                       ("Secadoras y planchas", "", 1, "1200", 3, None)],
    Rubro.TALLER: [("Compresora", "", 3, "2500", 8, 6), ("Equipo de soldadura", "", 2, "1800", 6, 12), ("Herramientas", "Juego completo", 2, "3000", 5, None)],
    Rubro.TIENDA: [("Congeladora", "", 3, "2200", 8, 6), ("Exhibidora de bebidas", "", 2, "2800", 8, 6), ("Anaqueles", "", 4, "3000", 10, None)],
    Rubro.ROPA: [("Maniquíes y exhibidores", "", 2, "2400", 6, None), ("Probadores y espejos", "", 3, "1800", 8, None)],
    Rubro.LIBRERIA: [("Fotocopiadora", "Ricoh", 2, "9000", 5, 3), ("Anaqueles y vitrinas", "", 4, "4000", 10, None)],
}


def cargar_bienes(rubro, usuario):
    from . import bienes as bs

    hoy = timezone.localdate()
    for i, (nombre, detalle, anios, costo, vida, cada) in enumerate(BIENES.get(rubro, BIENES[Rubro.TIENDA])):
        compra = hoy - timedelta(days=365 * anios + 20)
        b = bs.registrar(usuario, bs.YA_LO_TENIA, nombre, compra, Decimal(costo), vida, detalle, cada)
        if cada:
            if i == 0:  # al día: un mantenimiento reciente pagado fuera de caja
                bs.mantenimiento(b, usuario, hoy - timedelta(days=20), "Revisión y lubricación", Decimal("120"), bs.FUERA)
            elif i == 1:  # atrasado: la última revisión fue hace más tiempo del que toca
                bs.revisado(b, hoy - timedelta(days=31 * cada + 10))
