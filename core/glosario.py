"""Palabras que cambian según el tipo de negocio (menú, títulos y botones).

En plantillas: {{ T.productos }}. En Python: palabras(ajustes)["productos"].
Para un rubro nuevo basta con agregar sus palabras aquí; lo que no se indique usa la palabra general.
"""
from .models import Rubro

GENERAL = {
    "productos": "Productos",          # menú y título del catálogo
    "vender": "Vender",                # pantalla de venta en mostrador
    "cobranzas": "Cobranzas",          # módulo de mensualidades
    "inscritos": "Inscritos",          # quienes pagan un plan
    "inscribir": "Inscribir",
    "planes": "Planes",
    "socio": "socio",                  # quien está inscrito (en minúscula; |capfirst para el título)
    "socios": "socios",
    "ingreso": "Ingreso de socios",    # la pantalla del control de ingreso
    "entraron": "Entraron hoy",
    "entrar": "Registrar ingreso",     # el botón de la puerta
    "ya_entro": "Ya entró hoy",
    "ingreso_corto": "Ingreso",        # pestaña de Cobranzas y ruta de arriba
    "ingreso_icono": "bi-door-open",
    "ingreso_por_hora": "Ingresos de socios por hora",  # Reportes → Días y horas
    "inscrito": "Inscrito",            # «Inscritos activos» en el Inicio de Cobranzas (pluralize en la plantilla)
}

POR_RUBRO = {
    Rubro.RESTAURANTE: {"productos": "Carta", "vender": "Venta rápida"},
    Rubro.PELUQUERIA: {"productos": "Servicios y productos", "vender": "Cobrar", "cobranzas": "Paquetes",
                       "inscritos": "Con paquete", "inscribir": "Vender paquete", "planes": "Paquetes"},
    Rubro.GIMNASIO: {"cobranzas": "Mensualidades", "inscritos": "Socios", "inscrito": "Socio"},
    # la academia usa el mismo control de ingreso como asistencia a clase
    Rubro.ACADEMIA: {"cobranzas": "Mensualidades", "inscritos": "Alumnos", "inscribir": "Matricular", "socio": "alumno",
                     "socios": "alumnos", "ingreso": "Asistencia", "entraron": "Vinieron hoy", "entrar": "Marcar asistencia",
                     "ya_entro": "Ya vino hoy", "ingreso_corto": "Asistencia", "ingreso_icono": "bi-person-check",
                     "ingreso_por_hora": "Asistencia por hora", "inscrito": "Alumno"},
    Rubro.TALLER: {"productos": "Servicios y repuestos", "vender": "Cobrar"},
}


def palabras(ajustes):
    return {**GENERAL, **POR_RUBRO.get(ajustes.rubro, {})}


# La ayuda («?») está escrita para el gimnasio; en la academia se dice alumno y Asistencia (el orden importa: lo largo primero)
_ACADEMIA = [("En la puerta: busca", "Al llegar a clase: busca"), ("mira si puede entrar", "mira si está al día"),
             ("Ingreso de socios", "Asistencia"), ("ingreso de socios", "asistencia"), ("Socios", "Alumnos"), ("socios", "alumnos"),
             ("Socio", "Alumno"), ("socio", "alumno"), ("Entraron hoy", "Vinieron hoy"), ("entraron hoy", "vinieron hoy"),
             ("Registrar ingreso", "Marcar asistencia")]


def adaptar(texto, ajustes):
    """Un texto escrito con las palabras del gimnasio, dicho como en el negocio (hoy solo cambia la academia)."""
    if ajustes.rubro != Rubro.ACADEMIA or not isinstance(texto, str):
        return texto
    for a, b in _ACADEMIA:
        texto = texto.replace(a, b)
    return texto
