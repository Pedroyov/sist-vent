from decimal import Decimal

from django import forms
from django.contrib.auth import get_user_model

from .models import Persona


class PersonaForm(forms.ModelForm):
    """Cada módulo muestra solo sus campos: sin Citas no se ven los servicios; sin Delivery, «reparte»; sin comisiones, el %."""

    class Meta:
        model = Persona
        fields = ["nombre", "telefono", "cumpleanos", "usuario", "color", "comision", "sueldo", "sueldo_cada", "pago_entrega", "atiende_citas", "reparte", "servicios",
                  "orden", "activo", "cese"]
        widgets = {"sueldo": forms.NumberInput(attrs={"step": "0.10", "min": "0", "inputmode": "decimal"}),
                   "pago_entrega": forms.NumberInput(attrs={"step": "0.10", "min": "0", "inputmode": "decimal", "placeholder": "0.00"}), "servicios": forms.CheckboxSelectMultiple(attrs={"class": "form-check-input"}), "color": forms.RadioSelect,
                   "telefono": forms.TextInput(attrs={"type": "tel", "inputmode": "tel"}),
                   "cese": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")}

    cumpleanos = forms.CharField(label="Cumpleaños", required=False, max_length=5,
                                 widget=forms.TextInput(attrs={"placeholder": "dd/mm", "inputmode": "numeric"}))

    def __init__(self, *args, modulos=(), comisiones=False, pagos=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["cumpleanos"].initial = self.instance.cumpleanos
        from productos.models import Producto

        usados = Persona.objects.exclude(pk=self.instance.pk).exclude(usuario=None).values_list("usuario_id", flat=True)
        User = get_user_model()
        self.fields["usuario"].queryset = User.objects.filter(is_active=True, is_superuser=False).exclude(pk__in=usados).order_by("first_name", "username")
        self.fields["usuario"].label_from_instance = lambda u: f"{u.get_full_name() or u.username} ({u.username})"
        self.fields["usuario"].empty_label = "Sin usuario (no entra al sistema)"
        self.fields["orden"].label = "Orden en las listas"
        self.fields["orden"].help_text = ("En qué lugar sale esta persona en la agenda de citas, en «¿Quién atendió?» y en los pagos: "
                                          "el número menor sale primero. Con todos en 0 se ordenan por nombre.")
        if "citas" in modulos:
            self.fields["servicios"].queryset = Producto.objects.filter(tipo=Producto.Tipo.SERVICIO, activo=True).order_by("nombre")
            self.fields["servicios"].label = "Servicios que hace"
        else:
            del self.fields["servicios"]
            del self.fields["atiende_citas"]
        if "delivery" not in modulos:
            del self.fields["reparte"]
        if not comisiones:
            del self.fields["comision"]
        if not pagos:
            del self.fields["sueldo"]
            del self.fields["sueldo_cada"]
        else:
            self.fields["sueldo"].required = self.fields["sueldo_cada"].required = False
        if not pagos or "delivery" not in modulos:
            del self.fields["pago_entrega"]
        else:
            self.fields["pago_entrega"].required = False
            self.fields["pago_entrega"].help_text = ""

    def clean_cumpleanos(self):
        from clientes.servicios import leer_cumpleanos

        try:
            return leer_cumpleanos(self.cleaned_data.get("cumpleanos"))
        except ValueError as e:
            raise forms.ValidationError(str(e))

    def save(self, commit=True):
        self.instance.cumple_dia, self.instance.cumple_mes = self.cleaned_data.get("cumpleanos") or (None, None)
        return super().save(commit)

    def clean(self):
        datos = super().clean()
        if datos.get("activo", True):
            datos["cese"] = None
        elif not datos.get("cese"):
            from django.utils import timezone

            datos["cese"] = self.instance.cese or timezone.localdate()  # se desactiva hoy: hoy es su último día
        return datos

    def clean_sueldo(self):
        return self.cleaned_data.get("sueldo") or Decimal("0")

    def clean_pago_entrega(self):
        return self.cleaned_data.get("pago_entrega") or Decimal("0")

    def clean_sueldo_cada(self):
        return self.cleaned_data.get("sueldo_cada") or "MES"
