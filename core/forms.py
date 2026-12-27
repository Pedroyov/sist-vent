from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.forms import AuthenticationForm
from django.contrib.auth.models import Group
from django.contrib.auth.password_validation import validate_password

from .roles import ADMINISTRACION, VENDEDOR, roles_disponibles

User = get_user_model()

FECHA = forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")


class SinPisar:
    """Para fichas que pueden editar dos personas a la vez (productos, clientes, proveedores): si otra guardó cambios mientras
    esta tenía la ficha abierta, al guardar avisa qué cambió en vez de pisarlo. Un segundo «Guardar» confirma.
    Se pone antes de forms.ModelForm: `class ProductoForm(SinPisar, forms.ModelForm)`. El campo oculto `huella_ficha` va
    en la plantilla si los campos se dibujan uno por uno. Sin el campo (pruebas, formularios viejos) no se revisa nada."""

    CAMPO = "huella_ficha"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields[self.CAMPO] = forms.CharField(required=False, widget=forms.HiddenInput)
        if self.instance.pk:
            self.fields[self.CAMPO].initial = lambda: self._huella(self._foto())  # al dibujar, con los campos que quedaron

    def _comparables(self):
        return [n for n in self.fields if n != self.CAMPO and n in {f.name for f in self.instance._meta.get_fields()}]

    def _foto(self):
        """{campo: valor en texto} tal como está guardado ahora."""
        foto = {}
        for n in self._comparables():
            campo = self.instance._meta.get_field(n)
            if campo.many_to_many:
                foto[n] = ",".join(str(pk) for pk in sorted(getattr(self.instance, n).values_list("pk", flat=True)))
            else:
                v = getattr(self.instance, campo.attname, None)
                foto[n] = "" if v is None else str(getattr(v, "name", v))
        return foto

    @staticmethod
    def _huella(foto):
        import base64
        import json

        return base64.urlsafe_b64encode(json.dumps(foto, ensure_ascii=False, sort_keys=True).encode()).decode()

    @staticmethod
    def _leer(huella):
        import base64
        import binascii
        import json

        try:
            dato = json.loads(base64.urlsafe_b64decode(huella.encode()).decode())
            return dato if isinstance(dato, dict) else None
        except (ValueError, binascii.Error, UnicodeDecodeError):
            return None

    def clean(self):
        datos = super().clean()
        enviada = self.data.get(self.add_prefix(self.CAMPO)) if self.is_bound else None
        antes = self._leer(enviada) if enviada and self.instance.pk else None
        if antes is not None:
            ahora = self._foto()
            cambiaron = [n for n in ahora if n in antes and antes[n] != ahora[n]]
            if cambiaron:
                nombres = ", ".join(str(self.fields[n].label or n).lower() for n in cambiaron)
                copia = self.data.copy()
                copia[self.add_prefix(self.CAMPO)] = self._huella(ahora)  # el siguiente «Guardar» confirma
                self.data = copia
                raise forms.ValidationError(
                    f"Mientras editabas, otra persona guardó cambios en esta ficha ({nombres}). Revisa los datos y, si igual "
                    "quieres dejar los tuyos, pulsa Guardar otra vez.", code="cambiada")
        return datos


class UsuarioChoiceField(forms.ModelChoiceField):
    def label_from_instance(self, u):
        return u.get_full_name() or u.username


class LoginForm(AuthenticationForm):
    username = forms.CharField(
        label="Usuario",
        widget=forms.TextInput(attrs={"autofocus": True, "autocomplete": "username", "class": "form-control"}),
    )
    password = forms.CharField(
        label="Contraseña",
        strip=False,
        widget=forms.PasswordInput(attrs={"autocomplete": "current-password", "class": "form-control"}),
    )

    # Contra adivinar contraseñas: tras 5 intentos fallidos con un usuario (o 40 desde una misma conexión, que en un
    # local es la de todos los celulares del Wi-Fi) hay que esperar 15 minutos, o que Administración lo desbloquee.
    # Quien se equivoca y luego entra bien deja de contar para su conexión.
    MAX_USUARIO, MAX_IP, ESPERA = 5, 40, 15 * 60

    def _claves(self):
        return claves_ingreso(self.request, self.data.get("username"))

    def clean(self):
        cache = cache_seguridad()
        k_usuario, k_ip = self._claves()
        if bloqueado(self.request, self.data.get("username")):
            if not cache.get(k_usuario + ":anotado"):  # una vez por bloqueo, no en cada intento
                from .bitacora import anotar

                cache.set(k_usuario + ":anotado", 1, self.ESPERA)
                anotar("ingreso.bloqueado", f"Ingreso bloqueado para «{(self.data.get('username') or '').strip()[:40]}» por intentos fallidos")
            raise forms.ValidationError(
                "Demasiados intentos fallidos. Por seguridad, espera 15 minutos o pide a Administración que te desbloquee (Usuarios).",
                code="bloqueado")
        try:
            datos = super().clean()
        except forms.ValidationError:
            contar_fallo(self.request, self.data.get("username"))
            raise
        limpiar_fallos(self.request, self.data.get("username"))
        return datos


def cache_seguridad():
    """Intentos fallidos de ingreso: en la base de datos, para que los vean todos los procesos y servidores."""
    from django.core.cache import caches

    return caches["seguridad"]


def claves_ingreso(request, usuario):
    from hashlib import sha256

    from .utils import ip_cliente

    usuario = (usuario or "").strip().lower()
    return ("login:u:" + sha256(usuario.encode()).hexdigest()[:32], "login:ip:" + (ip_cliente(request) if request is not None else ""))


def contar_fallo(request, usuario):
    """Un intento fallido (contraseña o código del celular) cuenta para el bloqueo de ese usuario y de esa conexión."""
    cache = cache_seguridad()
    k_usuario, k_ip = claves_ingreso(request, usuario)
    for k in (k_usuario, k_ip):
        try:
            cache.incr(k)
        except ValueError:
            cache.set(k, 1, LoginForm.ESPERA)
    cache.set(k_usuario + ":ip", k_ip, LoginForm.ESPERA)  # para desbloquear también su conexión


def limpiar_fallos(request, usuario):
    """Entró bien: sus intentos fallidos dejan de contar, también los que sumaban a su conexión."""
    cache = cache_seguridad()
    k_usuario, k_ip = claves_ingreso(request, usuario)
    n = cache.get(k_usuario, 0)
    if n and cache.get(k_ip, 0):
        try:
            cache.decr(k_ip, min(n, cache.get(k_ip, 0)))
        except ValueError:
            pass
    cache.delete_many([k_usuario, k_usuario + ":ip"])


def esta_bloqueado(username):
    """¿Este usuario está bloqueado por intentos fallidos? (para la lista de Usuarios)."""
    k_usuario = claves_ingreso(None, username)[0]
    return cache_seguridad().get(k_usuario, 0) >= LoginForm.MAX_USUARIO


def desbloquear(username):
    """Administración o soporte: borra los intentos fallidos del usuario y de la conexión desde donde se equivocó."""
    cache = cache_seguridad()
    k_usuario = claves_ingreso(None, username)[0]
    k_ip = cache.get(k_usuario + ":ip")
    cache.delete_many([k for k in (k_usuario, k_usuario + ":ip", k_usuario + ":anotado", k_ip) if k])


def bloqueado(request, usuario):
    cache = cache_seguridad()
    k_usuario, k_ip = claves_ingreso(request, usuario)
    return cache.get(k_usuario, 0) >= LoginForm.MAX_USUARIO or cache.get(k_ip, 0) >= LoginForm.MAX_IP


# --- Usuarios ---------------------------------------------------------------

class UsuarioForm(forms.ModelForm):
    rol = forms.MultipleChoiceField(
        label="Rol", widget=forms.CheckboxSelectMultiple, initial=[VENDEDOR],
        help_text="Puedes marcar más de uno (por ejemplo, un vendedor que también cobra). Lo que puede hacer cada rol se define en Roles y permisos.",
    )
    password1 = forms.CharField(label="Contraseña", widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}), required=False)
    password2 = forms.CharField(label="Repetir contraseña", widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}), required=False)

    class Meta:
        model = User
        fields = ["username", "first_name", "last_name", "email", "is_active"]
        labels = {"username": "Usuario", "first_name": "Nombres", "last_name": "Apellidos", "email": "Correo", "is_active": "Activo"}
        help_texts = {"username": "Con este nombre ingresará al sistema. Sin espacios.", "is_active": "Desmarca para bloquear el acceso sin borrar al usuario."}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.es_nuevo = self.instance.pk is None
        tiene = list(self.instance.groups.values_list("name", flat=True)) if self.instance.pk else []
        self.fields["rol"].choices = [(r, r) for r in roles_disponibles(incluir=tiene)]
        self.puede_dar_direccion = True
        self.fields["first_name"].required = True
        self.fields["last_name"].required = True
        if self.es_nuevo:
            self.fields["password1"].required = True
            self.fields["password2"].required = True
        else:
            self.fields["password1"].help_text = "Déjalo en blanco para mantener la contraseña actual."
            roles = list(self.instance.groups.filter(permisos_sis__isnull=False).values_list("name", flat=True))
            if roles:
                self.initial["rol"] = roles

    def clean(self):
        datos = super().clean()
        if not self.puede_dar_direccion:
            tenia = not self.es_nuevo and self.instance.groups.filter(name=ADMINISTRACION).exists()
            pide = ADMINISTRACION in (datos.get("rol") or [])
            if pide != tenia:
                self.add_error("rol", "Solo Administración puede dar o quitar el rol Administración.")
            if not self.es_nuevo and tenia:
                self.add_error(None, "Solo Administración puede editar a un usuario de Administración.")
        activa = datos.get("is_active") and not self.instance.is_superuser and (self.es_nuevo or not self.instance.is_active)
        if activa:
            from .models import Ajustes
            from .planes import puede_agregar_usuario

            a = Ajustes.cargar()
            if not puede_agregar_usuario(a):
                self.add_error("is_active" if not self.es_nuevo else None,
                               f"Tu plan incluye {a.usuarios_max} usuarios activos y ya están todos. Desactiva uno que ya no use el "
                               "sistema o pide ampliar el plan.")
        p1, p2 = datos.get("password1"), datos.get("password2")
        sera_admin = ADMINISTRACION in (datos.get("rol") or [])
        era_admin = not self.es_nuevo and self.instance.groups.filter(name=ADMINISTRACION).exists()
        from .validadores import MINIMO_ADMINISTRACION

        if p1 or p2:
            if p1 != p2:
                self.add_error("password2", "Las contraseñas no coinciden.")
            else:
                try:
                    validate_password(p1, self.instance)
                except forms.ValidationError as e:
                    self.add_error("password1", e)
                if sera_admin and len(p1) < MINIMO_ADMINISTRACION:  # el validador mira los roles guardados: aquí, los elegidos
                    self.add_error("password1", f"Las cuentas de Administración necesitan una contraseña de al menos "
                                                f"{MINIMO_ADMINISTRACION} caracteres.")
        elif sera_admin and not era_admin and not self.es_nuevo:
            self.add_error("password1", f"Para darle el rol Administración, ponle una contraseña nueva de al menos {MINIMO_ADMINISTRACION} "
                                        "caracteres.")
        if sera_admin and not (datos.get("email") or "").strip():
            from .models import Ajustes

            if Ajustes.cargar().codigo_ingreso == Ajustes.SegundoPaso.CORREO:
                self.add_error("email", "Con «Código por correo», los usuarios de Administración necesitan correo para recibirlo.")
        return datos

    def save(self, commit=True):
        user = super().save(commit=False)
        if self.cleaned_data.get("password1"):
            user.set_password(self.cleaned_data["password1"])
        if commit:
            user.save()
            otros = user.groups.filter(permisos_sis__isnull=False)
            user.groups.remove(*otros)
            user.groups.add(*Group.objects.filter(name__in=self.cleaned_data["rol"]))
        return user


# --- Datos del negocio ---------------------------------------------------------

class DatosNegocioForm(forms.ModelForm):
    funciones = forms.MultipleChoiceField(label="Funciones que usa el negocio", required=False, widget=forms.CheckboxSelectMultiple(attrs={"class": "form-check-input"}),
                                          help_text="Lo que no marques no aparece en las pantallas. No se borra nada: lo puedes volver a marcar.")
    metodos = forms.MultipleChoiceField(label="Métodos de pago que acepta", required=False, widget=forms.CheckboxSelectMultiple(attrs={"class": "btn-check"}),
                                        help_text="Solo los marcados aparecen al cobrar. El efectivo siempre está.")

    class Meta:
        from .models import Ajustes

        model = Ajustes
        fields = ["rubro", "nombre", "nombre_corto", "lema", "logo", "razon_social", "ruc",
                  "direccion", "distrito", "telefono", "whatsapp", "email", "web", "nota_ticket", "ticket_pyrsoft", "color", "icono",
                  "vender_sin_caja", "cierre_ciego", "codigo_ingreso", "propina_activa", "exigir_operacion", "dias_devolucion", "dias_fiado", "limite_fiado", "monedero_porcentaje", "monedero_dias", "balanza_prefijo", "balanza_digitos", "balanza_trae", "descuentos_activos", "cortesias_activas",
                  "ticket_ancho", "imprimir_auto", "nivel_pedido", "delivery_costo", "carta", "carta_archivo", "carta_estilo", "carta_portada"]
        widgets = {
            "nivel_pedido": forms.RadioSelect,
            "logo": forms.ClearableFileInput(attrs={"accept": "image/png,image/jpeg,image/webp"}),
            "carta_archivo": forms.ClearableFileInput(attrs={"accept": "application/pdf,image/png,image/jpeg"}),
            "carta_portada": forms.ClearableFileInput(attrs={"accept": "image/png,image/jpeg,image/webp"}),
            "color": forms.TextInput(attrs={"type": "color", "class": "form-control form-control-color"}),
            "ruc": forms.TextInput(attrs={"inputmode": "numeric", "maxlength": 11}),
            "telefono": forms.TextInput(attrs={"inputmode": "tel"}),
            "whatsapp": forms.TextInput(attrs={"inputmode": "tel", "placeholder": "987654321"}),
        }

    def __init__(self, *args, puede_seguridad=True, es_superusuario=True, **kwargs):
        super().__init__(*args, **kwargs)
        if not puede_seguridad:  # el segundo paso de Administración solo lo cambia Administración
            self.fields["codigo_ingreso"].disabled = True
        self.fields["carta_estilo"].required = False  # vacío = se queda como estaba
        from ventas.models import MetodoPago

        from .iconos import ICONOS, color_de, por_defecto
        from .rubros import CODIGOS_FUNCIONES, FUNCIONES

        if not es_superusuario:  # las funciones y el ícono los maneja solo el proveedor del sistema (el superusuario)
            del self.fields["funciones"]
            del self.fields["icono"]
            del self.fields["ticket_pyrsoft"]
        else:
            self.fields["funciones"].choices = [(c, n) for c, n, _ in FUNCIONES]
            self.fields["funciones"].initial = [c for c in CODIGOS_FUNCIONES if self.instance.usa(c)]
            del_rubro = por_defecto(self.instance)
            self.fields["icono"].widget = forms.RadioSelect(choices=[("", "Según el tipo de negocio")] + ICONOS)
            # cada opción se dibuja con el color del negocio: [(código, nombre, símbolo que se ve)]
            self.opciones_icono = [("", "Según el tipo de negocio", del_rubro)] + [(c, n, c) for c, n in ICONOS]
            self.color_icono = color_de(self.instance)[1:].lower()
        self.explicacion_funciones = {c: t for c, _, t in FUNCIONES}
        from .planes import bloqueadas

        # Con plan, lo que el plan no incluye se ve pero no se marca (solo el superusuario lo cambia)
        self.bloqueadas = {} if es_superusuario else bloqueadas(self.instance)
        if self.instance.plan and not es_superusuario:
            self.fields["rubro"].disabled = True  # el plan es por tipo de negocio: cambiarlo lo decide el proveedor
        self.fields["dias_devolucion"].required = False  # vacío = se queda como estaba
        self.fields["dias_fiado"].required = False
        self.fields["limite_fiado"].required = False
        self.fields["monedero_porcentaje"].required = False
        self.fields["monedero_dias"].required = False
        for c in ("balanza_prefijo", "balanza_digitos", "balanza_trae"):  # vacío = se queda como estaba
            self.fields[c].required = False
            self.fields[c].help_text = ""
        self.fields["balanza_prefijo"].label = "Prefijo de la etiqueta"
        self.fields["balanza_trae"].label = "La etiqueta indica"
        self.fields["balanza_trae"].choices = [("P", "Peso"), ("I", "Precio")]
        from ventas.conciliacion import COBRAN_COMISION

        for m in COBRAN_COMISION:  # el % que se queda el banco o el POS (se resta como gasto variable)
            nombre = f"comision_{m}"
            self.fields[nombre] = forms.DecimalField(label=MetodoPago(m).label, required=False, min_value=0, max_value=20, decimal_places=2,
                                                     initial=self.instance.comision(m) or None,
                                                     widget=forms.NumberInput(attrs={"step": "0.01", "inputmode": "decimal", "placeholder": "0", "class": "form-control"}))
        self.fields["metodos"].choices = [(k, v) for k, v in MetodoPago.choices if k not in (MetodoPago.EFECTIVO, MetodoPago.SALDO, MetodoPago.ADELANTO)]
        self.fields["metodos"].initial = [m for m in self.instance.metodos_aceptados if m != MetodoPago.EFECTIVO]
        if not self.instance.tiene_modulo("mesas"):
            del self.fields["cortesias_activas"]  # no se muestra: que no se apague sin querer
            if not self.instance.tiene_modulo("delivery") and self.instance.nivel_pedido == 1:
                del self.fields["nivel_pedido"]  # sin mesas ni delivery los pedidos son simples

    # Al dibujar (no en __init__: armar las casillas antes de tiempo valida el formulario a medias)
    @property
    def comisiones(self):
        from ventas.conciliacion import COBRAN_COMISION

        return [self[f"comision_{m}"] for m in COBRAN_COMISION]

    @property
    def grupos_funciones(self):
        """Las funciones agrupadas para que se encuentren rápido."""
        from .rubros import GRUPOS_FUNCIONES

        casillas = {w.data["value"]: w for w in self["funciones"]}
        return [(t, [casillas[c] for c in cods if c in casillas]) for t, cods in GRUPOS_FUNCIONES]

    def save(self, commit=True):
        from ventas.models import MetodoPago

        from .rubros import CODIGOS_FUNCIONES

        self.instance.metodos_pago = [MetodoPago.EFECTIVO] + list(self.cleaned_data.get("metodos") or [])
        from ventas.conciliacion import COBRAN_COMISION

        self.instance.comisiones_cobro = {m: str(self.cleaned_data[f"comision_{m}"]) for m in COBRAN_COMISION
                                          if f"comision_{m}" in self.cleaned_data and self.cleaned_data[f"comision_{m}"]}
        if "funciones" in self.fields:
            elegidas = set(self.cleaned_data.get("funciones") or [])
            for c in self.bloqueadas:  # lo que el plan no incluye se queda como estaba
                elegidas.discard(c)
                if self.instance.usa(c):
                    elegidas.add(c)
            self.instance.funciones_inactivas = [c for c in CODIGOS_FUNCIONES if c not in elegidas]
        return super().save(commit)

    def clean_carta_archivo(self):
        f = self.cleaned_data.get("carta_archivo")
        if f and hasattr(f, "name") and not f.name.lower().endswith((".pdf", ".jpg", ".jpeg", ".png")):
            raise forms.ValidationError("Sube la carta en PDF, JPG o PNG.")
        return f

    def clean_carta_estilo(self):
        return self.cleaned_data.get("carta_estilo") or self.instance.carta_estilo or "CLA"

    def clean_carta(self):
        modo = self.cleaned_data.get("carta") or ""
        if modo == "ARC" and not (self.files.get("carta_archivo") or self.instance.carta_archivo):
            raise forms.ValidationError("Sube el archivo de tu carta (abajo) o elige la carta automática.")
        return modo

    def clean_dias_devolucion(self):
        valor = self.cleaned_data.get("dias_devolucion")
        return self.instance.dias_devolucion if valor is None else valor

    def clean_monedero_porcentaje(self):
        valor = self.cleaned_data.get("monedero_porcentaje")
        if valor is not None and not 0 <= valor <= 50:
            raise forms.ValidationError("Entre 0 y 50 %.")
        return self.instance.monedero_porcentaje if valor is None else valor

    def clean_balanza_prefijo(self):
        valor = (self.cleaned_data.get("balanza_prefijo") or "").strip()
        if not valor:
            return self.instance.balanza_prefijo
        if not (valor.isdigit() and "21" <= valor <= "29" and len(valor) == 2):
            raise forms.ValidationError("Un número del 21 al 29 (el 20 es de los códigos internos).")
        return valor

    def clean_balanza_digitos(self):
        return self.cleaned_data.get("balanza_digitos") or self.instance.balanza_digitos

    def clean_balanza_trae(self):
        return self.cleaned_data.get("balanza_trae") or self.instance.balanza_trae

    def clean_monedero_dias(self):
        valor = self.cleaned_data.get("monedero_dias")
        return self.instance.monedero_dias if not valor else valor

    def clean_limite_fiado(self):
        valor = self.cleaned_data.get("limite_fiado")
        return self.instance.limite_fiado if valor is None else valor

    def clean_dias_fiado(self):
        valor = self.cleaned_data.get("dias_fiado")
        return self.instance.dias_fiado if valor is None else valor

    def clean_ruc(self):
        from clientes.documentos import ruc_valido

        ruc = self.cleaned_data["ruc"].strip()
        if ruc and (not ruc.isdigit() or len(ruc) != 11 or not ruc_valido(ruc)):
            raise forms.ValidationError("El RUC no es válido: revisa los 11 dígitos.")
        return ruc

    def clean_codigo_ingreso(self):
        valor = self.cleaned_data.get("codigo_ingreso") or ""
        if valor == self.instance.SegundoPaso.CORREO and valor != self.instance.codigo_ingreso:
            sin = list(User.objects.filter(is_active=True, is_superuser=False, groups__name=ADMINISTRACION, email="")
                       .values_list("username", flat=True))
            if sin:
                raise forms.ValidationError(f"Primero ponles correo en Usuarios: {', '.join(sin)}. Sin correo no podrían recibir el código.")
        return valor

    def clean_color(self):
        import re

        c = (self.cleaned_data.get("color") or "#0d6efd").strip()
        if not re.fullmatch(r"#[0-9a-fA-F]{6}", c):
            raise forms.ValidationError("Color no válido.")
        return c

    def clean_nombre_corto(self):
        return self.cleaned_data["nombre_corto"].strip()
