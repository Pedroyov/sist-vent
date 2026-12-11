from decimal import Decimal

from django import forms

DINERO = {"step": "0.10", "min": "0", "inputmode": "decimal"}


class EncargoForm(forms.Form):
    """Cabecera del encargo; los productos llegan en `items` (JSON) desde la pantalla. El adelanto es opcional."""

    telefono = forms.CharField(label="Celular", max_length=20, required=False,
                               widget=forms.TextInput(attrs={"inputmode": "tel", "placeholder": "987654321", "autocomplete": "off"}))
    nombre = forms.CharField(label="Cliente", max_length=150, widget=forms.TextInput(attrs={"placeholder": "Nombre"}))
    fecha_entrega = forms.DateField(label="Entrega", widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"))
    hora_entrega = forms.TimeField(label="Hora", required=False, widget=forms.TimeInput(attrs={"type": "time"}, format="%H:%M"))
    equipo = forms.CharField(label="Equipo o prenda", max_length=150, required=False,
                             widget=forms.TextInput(attrs={"placeholder": "Laptop HP 14, terno azul…"}))
    detalle = forms.CharField(label="Cómo se recibe", max_length=1000, required=False,
                              widget=forms.Textarea(attrs={"rows": 3, "placeholder": "Falla, rayones, accesorios que deja…"}))
    tecnico = forms.ModelChoiceField(label="Quién lo hace", queryset=None, required=False, empty_label="Sin asignar")
    nota = forms.CharField(label="Nota", max_length=300, required=False, widget=forms.TextInput(attrs={"placeholder": "Opcional"}))
    garantia_dias = forms.IntegerField(label="Garantía (días)", required=False, min_value=0, max_value=1095,
                                       widget=forms.NumberInput(attrs={"inputmode": "numeric", "placeholder": "Ej.: 30"}))
    items = forms.CharField(widget=forms.HiddenInput)
    adelanto = forms.DecimalField(label="Adelanto", required=False, min_value=Decimal("0"), decimal_places=2,
                                  widget=forms.NumberInput(attrs={**DINERO, "class": "text-end", "placeholder": "0.00"}))
    metodo = forms.ChoiceField(label="Cómo paga", required=False)
    referencia = forms.CharField(label="N° de operación", max_length=60, required=False,
                                 widget=forms.TextInput(attrs={"placeholder": "Opcional", "inputmode": "numeric"}))

    def __init__(self, *args, servicio=False, cobrar=False, metodos=(), **kwargs):
        super().__init__(*args, **kwargs)
        from clientes.servicios import attrs_sugerir

        for c in ("telefono", "nombre"):  # sugerencias mientras se escribe
            self.fields[c].widget.attrs.update(attrs_sugerir("encargos"))
        from personal.models import Persona

        self.fields["tecnico"].queryset = Persona.objects.filter(activo=True)
        if not servicio:
            for c in ("equipo", "detalle", "tecnico"):
                del self.fields[c]
        from core.models import Ajustes

        if not (servicio and Ajustes.cargar().usa_garantias):
            del self.fields["garantia_dias"]
        if not cobrar:
            for c in ("adelanto", "metodo", "referencia"):
                del self.fields[c]
        else:
            self.fields["metodo"].widget = forms.RadioSelect(attrs={"class": "btn-check"})
            self.fields["metodo"].choices = list(metodos)
            self.fields["metodo"].initial = metodos[0][0] if metodos else ""


class AdelantoForm(forms.Form):
    monto = forms.DecimalField(min_value=Decimal("0.01"), decimal_places=2, widget=forms.NumberInput(attrs={**DINERO, "class": "text-end"}))
    metodo = forms.ChoiceField()
    referencia = forms.CharField(max_length=60, required=False)

    def __init__(self, *args, metodos=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["metodo"].choices = list(metodos)
