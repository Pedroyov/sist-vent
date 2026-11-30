from django.contrib import admin

from .models import Adelanto, Encargo, EncargoItem


class ItemInline(admin.TabularInline):
    model = EncargoItem
    extra = 0


class AdelantoInline(admin.TabularInline):
    model = Adelanto
    extra = 0


@admin.register(Encargo)
class EncargoAdmin(admin.ModelAdmin):
    list_display = ("numero_str", "tipo", "nombre", "fecha_entrega", "estado", "total")
    list_filter = ("tipo", "estado")
    search_fields = ("nombre", "telefono", "equipo")
    inlines = [ItemInline, AdelantoInline]
