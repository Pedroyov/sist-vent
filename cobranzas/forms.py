from django import forms
from django.utils import timezone

from .models import Clase, Config, Inscripcion, Plan


class PlanForm(forms.ModelForm):
    aplicar_inscritos = forms.BooleanField(
        required=False, label="Cobrar el precio nuevo a los inscritos",
        help_text="Solo a quienes pagan el precio del plan (los que tienen precio especial o beca se quedan como están), "
                  "desde su próxima cuota sin pagar. Después te muestra la lista para avisarles por WhatsApp.")

    class Meta:
        model = Plan
        fields = ["nombre", "precio", "frecuencia", "num_cuotas", "matricula", "duracion_dias", "clases", "servicio", "descripcion",
                  "promo_pct", "promo_meses", "promo_desde", "promo_hasta", "activo", "orden"]
        widgets = {"precio": forms.NumberInput(attrs={"step": "0.10", "inputmode": "decimal"}),
                   "matricula": forms.NumberInput(attrs={"step": "0.10", "inputmode": "decimal"}),
                   "promo_desde": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
                   "promo_hasta": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")}

    def clean(self):
        d = super().clean()
        d["duracion_dias"] = d.get("duracion_dias") or 0
        if "clases" in self.fields:
            d["clases"] = d.get("clases") or 0
        if d.get("servicio") and not d.get("clases"):
            self.add_error("clases", "Un paquete de sesiones necesita cuántas sesiones trae.")
        d["promo_pct"] = d.get("promo_pct") or 0
        d["promo_meses"] = d.get("promo_meses") or 1
        if d.get("promo_desde") and d.get("promo_hasta") and d["promo_hasta"] < d["promo_desde"]:
            self.add_error("promo_hasta", "Termina antes de empezar.")
        if d.get("frecuencia") == Plan.Frecuencia.UNICO:
            d["num_cuotas"] = 0
        elif d.get("duracion_dias"):
            d["duracion_dias"] = 0  # la vigencia de los demás planes sale de sus cuotas
        return d

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        from core.models import Ajustes

        from core.permisos import modulos_activos

        con_citas = "citas" in modulos_activos()
        if not (Ajustes.cargar().usa_ingreso or con_citas):  # sin control de ingreso ni citas no hay cómo contar las clases
            self.fields.pop("clases")
        if con_citas:  # paquetes de sesiones: cada cita de ese servicio usa una
            from productos.models import Variante

            self.fields["servicio"].queryset = Variante.objects.filter(activa=True, producto__activo=True, producto__tipo="S").select_related("producto")
            self.fields["servicio"].label_from_instance = lambda v: v.nombre_completo
            self.fields["servicio"].empty_label = "Ninguno"
            self.fields["servicio"].required = False
        else:
            self.fields.pop("servicio")
        if not self.instance.pk:  # al crear un plan no hay inscritos
            self.fields.pop("aplicar_inscritos")
        for c in ("duracion_dias", "clases", "promo_pct", "promo_meses"):
            if c in self.fields:
                self.fields[c].required = False


class ConfigForm(forms.ModelForm):
    class Meta:
        model = Config
        fields = ["dias_aviso", "dias_baja", "mora_activa", "mora_monto", "dias_gracia", "dias_tolerancia", "congelar_dias"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        from core.models import Ajustes

        if not Ajustes.cargar().usa_ingreso:  # opciones de gimnasio: solo con Control de ingreso
            self.fields.pop("dias_tolerancia")
        for c in ("dias_baja", "dias_tolerancia", "congelar_dias"):
            if c in self.fields:
                self.fields[c].required = False

    def clean(self):
        d = super().clean()
        for c in ("dias_baja", "dias_tolerancia", "congelar_dias"):
            if c in self.fields and d.get(c) is None:
                d[c] = getattr(self.instance, c)
        return d


class InscripcionForm(forms.Form):
    """Inscribir: el cliente se elige de la lista (cliente_id) o se escribe uno nuevo."""

    cliente_id = forms.IntegerField(required=False, widget=forms.HiddenInput)
    nombre = forms.CharField(label="Cliente (quien paga)", max_length=150, required=False)
    documento = forms.CharField(label="DNI / RUC", max_length=12, required=False)
    telefono = forms.CharField(label="Celular / WhatsApp", max_length=20, required=False)
    alumno = forms.CharField(label="Alumno o socio", max_length=120, required=False,
                             help_text="Solo si no es el mismo que paga (ej.: el hijo).")
    plan = forms.ModelChoiceField(label="Plan", queryset=Plan.objects.filter(activo=True), empty_label=None)
    inicio = forms.DateField(label="Empieza el", widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"))
    precio = forms.DecimalField(label="Precio de cada cuota", min_value=0, decimal_places=2, required=False,
                                widget=forms.NumberInput(attrs={"step": "0.10", "inputmode": "decimal"}),
                                help_text="Vacío = el del plan. Menos si tiene descuento o beca.")
    dia_pago = forms.IntegerField(label="Día de pago", min_value=1, max_value=31, required=False,
                                  help_text="Planes mensuales: día del mes en que vence. Vacío = el mismo día en que empieza.")
    cobrar_matricula = forms.BooleanField(label="Cobrar matrícula", required=False, initial=True)
    nota = forms.CharField(label="Nota", max_length=200, required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["inicio"].initial = timezone.localdate()


class EditarInscripcionForm(forms.ModelForm):
    class Meta:
        model = Inscripcion
        fields = ["alumno", "precio", "dia_pago", "nota"]


class ClaseForm(forms.ModelForm):
    dias = forms.TypedMultipleChoiceField(label="Días", coerce=int, widget=forms.CheckboxSelectMultiple)

    class Meta:
        model = Clase
        fields = ["nombre", "dias", "hora", "duracion", "cupo", "instructor", "activa"]
        widgets = {"hora": forms.TimeInput(attrs={"type": "time"}, format="%H:%M")}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        from personal.models import Persona

        from .models import DIAS_SEMANA

        self.fields["dias"].choices = DIAS_SEMANA
        self.fields["nombre"].help_text = ""
        self.fields["instructor"].queryset = Persona.objects.filter(activo=True)
        self.fields["activa"].help_text = ""

    def clean_dias(self):
        return sorted(set(self.cleaned_data["dias"]))
