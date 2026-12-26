"""Vistas de configuración: datos del negocio, usuarios, roles y módulos."""

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.db import models, transaction
from django.db.models import Count
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from .forms import UsuarioForm
from .permisos import CODIGOS, MODULOS, NOMBRE_MODULO, PERMISO_FUNCION, PERMISOS, acceso_total, acceso_total_requerido, permiso_requerido
from .roles import roles_disponibles

User = get_user_model()


def _form(request, form, titulo, cancelar, breadcrumb=None, subtitulo=""):
    return render(
        request,
        "core/form.html",
        {"form": form, "titulo": titulo, "subtitulo": subtitulo, "cancelar": cancelar, "breadcrumb": breadcrumb or []},
    )


# --- Usuarios ---------------------------------------------------------------

@permiso_requerido("config.usuarios")
def usuario_lista(request):
    from django.db.models import Exists, OuterRef

    from .models import SegundoFactor

    usuarios = (User.objects.prefetch_related("groups").order_by("-is_active", "first_name", "last_name")
                .annotate(con_codigo=Exists(SegundoFactor.objects.filter(usuario=OuterRef("pk"), activo=True))))
    if not request.user.is_superuser:  # la cuenta del soporte del sistema no se muestra al negocio
        usuarios = usuarios.filter(is_superuser=False)
    rol = request.GET.get("rol", "")
    roles = roles_disponibles()
    if rol in roles:
        usuarios = usuarios.filter(groups__name=rol)
    from .forms import esta_bloqueado

    usuarios = list(usuarios)
    for u in usuarios:
        u.bloqueado = esta_bloqueado(u.username)
    return render(request, "core/config/usuario_lista.html", {"usuarios": usuarios, "roles": roles, "rol": rol})


@permiso_requerido("config.usuarios")
@require_POST
def usuario_desbloquear(request, pk):
    """Quien se bloqueó por intentos fallidos (5 claves malas) vuelve a poder entrar sin esperar los 15 minutos."""
    from .bitacora import anotar
    from .forms import desbloquear

    u = get_object_or_404(User, pk=pk, **({} if request.user.is_superuser else {"is_superuser": False}))
    desbloquear(u.username)
    anotar("ingreso.desbloqueado", f"Se desbloqueó el ingreso de {u.get_full_name() or u.username}", objeto=u)
    messages.success(request, f"{u.get_full_name() or u.username} ya puede volver a entrar.")
    return redirect("core:usuario_lista")


@permiso_requerido("config.usuarios")
def usuario_form(request, pk=None):
    usuario = get_object_or_404(User, pk=pk) if pk else None
    if usuario and usuario.is_superuser and not request.user.is_superuser:  # cuenta del soporte: ni se ve ni se edita
        raise Http404
    form = UsuarioForm(request.POST or None, instance=usuario)
    form.puede_dar_direccion = acceso_total(request.user)
    if request.method == "POST" and form.is_valid():
        if usuario == request.user and not form.cleaned_data["is_active"]:
            form.add_error("is_active", "No puedes desactivar tu propio usuario.")
        else:
            from .bitacora import anotar, cambios_form

            cambio = cambios_form(form, ocultos=("password1", "password2", "password"))
            roles_antes = sorted(usuario.groups.values_list("name", flat=True)) if usuario else []
            u = form.save()
            roles = sorted(u.groups.values_list("name", flat=True))
            if roles != roles_antes:
                cambio["roles"] = [roles_antes, roles]
            if usuario is None:
                anotar("usuario.creado", f"Usuario «{u.username}» creado con rol {', '.join(roles) or 'sin rol'}", objeto=u,
                       despues={"roles": roles})
            elif cambio:
                anotar("usuario.modificado", f"Usuario «{u.username}»: {', '.join(cambio)}", objeto=u,
                       antes={k: v[0] for k, v in cambio.items()}, despues={k: v[1] for k, v in cambio.items()})
            messages.success(request, f"Usuario «{u.username}» guardado.")
            return redirect("core:usuario_lista")
    return _form(
        request,
        form,
        f"Editar usuario {usuario.username}" if usuario else "Nuevo usuario",
        reverse("core:usuario_lista"),
        [("Usuarios", reverse("core:usuario_lista"))],
    )


# --- Roles, permisos y módulos ----------------------------------------------

def _grupos_roles():
    from django.contrib.auth.models import Group

    from .permisos import ROLES_BASE

    from .roles import roles_ocultos

    grupos = list(Group.objects.filter(permisos_sis__isnull=False).exclude(name__in=roles_ocultos()).select_related("permisos_sis")
                  .annotate(n_usuarios=Count("user", filter=models.Q(user__is_active=True))))
    grupos.sort(key=lambda g: (ROLES_BASE.index(g.name) if g.name in ROLES_BASE else 99, g.name.lower()))
    for g in grupos:
        g.base = g.name in ROLES_BASE
        g.total = g.name == ROLES_BASE[0]
        g.marcados = set(CODIGOS) if g.total else set(g.permisos_sis.permisos or [])
    return grupos


@acceso_total_requerido
def roles(request):
    from .models import Ajustes

    grupos = _grupos_roles()
    ajustes = Ajustes.cargar()
    from .permisos import modulos_activos

    activos = modulos_activos(ajustes)
    mods = ["ventas", "productos", *[m[0] for m in MODULOS], "config"]
    visibles = {p[0] for p in PERMISOS if p[1] in activos and p[1] in mods
                and (p[0] not in PERMISO_FUNCION or ajustes.usa(PERMISO_FUNCION[p[0]]))}
    if request.method == "POST":
        accion = request.POST.get("accion")
        if accion == "permisos":
            from .bitacora import anotar

            for g in grupos:
                if g.total:
                    continue
                antes = set(g.permisos_sis.permisos or [])
                # lo que no se ve (módulos o funciones apagados) se conserva para cuando se vuelvan a encender
                marcados = [c for c in request.POST.getlist(f"p_{g.pk}") if c in visibles] + [c for c in antes if c not in visibles]
                g.permisos_sis.permisos = [c for c in CODIGOS if c in marcados]
                g.permisos_sis.save()
                dados, quitados = sorted(set(marcados) - antes), sorted(antes - set(marcados))
                if dados or quitados:
                    anotar("rol.permisos", f"Rol {g.name}: " + "; ".join(x for x in (
                        f"se dio {', '.join(dados)}" if dados else "", f"se quitó {', '.join(quitados)}" if quitados else "") if x),
                        despues={"rol": g.name, "dados": dados, "quitados": quitados})
            messages.success(request, "Permisos guardados. Se aplican desde la siguiente pantalla que abra cada usuario.")
        return redirect("core:roles")

    inactivos = set(ajustes.modulos_inactivos)
    secciones = []
    for mod in ["ventas", "productos", *[m[0] for m in MODULOS], "config"]:
        if mod not in activos:
            continue  # los módulos que el administrador desactivó no se muestran
        secciones.append({
            "codigo": mod, "nombre": NOMBRE_MODULO[mod], "inactivo": False,
            "permisos": [{"codigo": p[0], "texto": p[2]} for p in PERMISOS
                         if p[1] == mod and (p[0] not in PERMISO_FUNCION or ajustes.usa(PERMISO_FUNCION[p[0]]))],
        })
    return render(request, "core/config/roles.html", {
        "grupos": grupos, "secciones": secciones,
        "modulos": [{"codigo": m[0], "nombre": m[1], "icono": m[2], "texto": m[3], "activo": m[0] not in inactivos} for m in MODULOS],
    })


@acceso_total_requerido
def rol_form(request, pk=None):
    from django import forms as f
    from django.contrib.auth.models import Group

    from .models import PermisosRol
    from .permisos import ROLES_BASE

    grupo = get_object_or_404(Group, pk=pk, permisos_sis__isnull=False) if pk else None
    if grupo and grupo.name == ROLES_BASE[0]:
        messages.info(request, "Administración siempre tiene acceso total; no se puede modificar.")
        return redirect("core:roles")

    class RolForm(f.Form):
        nombre = f.CharField(label="Nombre del rol", max_length=60, help_text="Por ejemplo: Mozo, Almacén, Estilista, Supervisor.")
        descripcion = f.CharField(label="Descripción", max_length=150, required=False)
        copiar = f.ChoiceField(label="Empezar con los permisos de", required=False, choices=[("", "Ninguno (marcarlos después)")] + [
            (g.pk, g.name) for g in Group.objects.filter(permisos_sis__isnull=False, name__in=roles_disponibles()).order_by("name")])

        def clean_nombre(self):
            n = " ".join(self.cleaned_data["nombre"].split())
            if Group.objects.filter(name__iexact=n).exclude(pk=getattr(grupo, "pk", None)).exists():
                raise f.ValidationError("Ya existe un rol con ese nombre.")
            if grupo and grupo.name in ROLES_BASE and n != grupo.name:
                raise f.ValidationError("Los roles que vienen con el sistema no se pueden renombrar.")
            return n

    inicial = {"nombre": grupo.name, "descripcion": grupo.permisos_sis.descripcion} if grupo else {}
    form = RolForm(request.POST or None, initial=inicial)
    if grupo:
        del form.fields["copiar"]
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        with transaction.atomic():
            if grupo:
                grupo.name = d["nombre"]
                grupo.save()
                grupo.permisos_sis.descripcion = d["descripcion"]
                grupo.permisos_sis.save()
            else:
                grupo = Group.objects.create(name=d["nombre"])
                base = PermisosRol.objects.filter(grupo_id=d.get("copiar") or 0).first()
                permisos = list(CODIGOS) if base and base.grupo.name == ROLES_BASE[0] else (base.permisos if base else [])
                PermisosRol.objects.create(grupo=grupo, descripcion=d["descripcion"], permisos=list(permisos))
        from .bitacora import anotar

        anotar("rol.guardado", f"Rol «{grupo.name}» guardado", despues={"rol": grupo.name})
        messages.success(request, f"Rol «{grupo.name}» guardado. Marca sus permisos en la tabla.")
        return redirect(reverse("core:roles") + f"#rol-{grupo.pk}")
    return _form(request, form, f"Editar rol {grupo.name}" if grupo else "Nuevo rol", reverse("core:roles"),
                 [("Roles y permisos", reverse("core:roles"))])


@acceso_total_requerido
@require_POST
def rol_eliminar(request, pk):
    from django.contrib.auth.models import Group

    from .permisos import ROLES_BASE

    grupo = get_object_or_404(Group, pk=pk, permisos_sis__isnull=False)
    if grupo.name in ROLES_BASE:
        messages.error(request, "Los roles que vienen con el sistema no se pueden eliminar.")
    else:
        n = grupo.user_set.count()
        nombre = grupo.name
        grupo.delete()
        messages.success(request, f"Rol «{nombre}» eliminado." + (f" {n} usuario(s) lo tenían: revisa que tengan otro rol." if n else ""))
    return redirect("core:roles")


# --- Datos del negocio ----------------------------------------------------------

@permiso_requerido("config.negocio")
def datos_negocio(request):
    from .forms import DatosNegocioForm
    from .models import Ajustes

    ajustes = Ajustes.cargar()
    logo_antes = ajustes.logo.name if ajustes.logo else ""
    rubro_antes = ajustes.rubro
    from .permisos import acceso_total

    form = DatosNegocioForm(request.POST or None, request.FILES or None, instance=ajustes, puede_seguridad=acceso_total(request.user),
                            es_superusuario=request.user.is_superuser)
    if request.method == "POST" and form.is_valid():
        from .bitacora import anotar, cambios_form

        cambio = cambios_form(form)
        a = form.save()
        if cambio:
            anotar("config.negocio", f"Datos del negocio: {', '.join(form.fields[c].label or c for c in cambio)}",
                   antes={k: v[0] for k, v in cambio.items()}, despues={k: v[1] for k, v in cambio.items()})
        if a.logo and a.logo.name != logo_antes:
            try:
                a.generar_iconos()
            except Exception:  # imagen dañada o formato raro
                a.logo = logo_antes or None
                a.save()
                messages.error(request, "No se pudo procesar el logo. Prueba con otra imagen PNG o JPG.")
                return redirect("core:datos_negocio")
            a.save(update_fields=["version_logo"])
        if not a.logo and a.version_logo:
            a.version_logo = 0
            a.save(update_fields=["version_logo"])
        if a.rubro != rubro_antes and a.plan:  # con plan: módulos y funciones del mismo plan para el nuevo tipo de negocio
            from .planes import aplicar_plan

            encendidas, apagadas = aplicar_plan(a, a.plan)
            if encendidas or apagadas:
                messages.info(request, f"Plan {a.get_plan_display()} para {a.get_rubro_display().lower()}:"
                              + (f" se activó {', '.join(encendidas)}." if encendidas else "")
                              + (f" Se apagó {', '.join(apagadas)} (sus datos se conservan)." if apagadas else ""))
        elif a.rubro != rubro_antes:  # otro tipo de negocio: se ajustan las funciones (lo que ya se usa no se apaga)
            from .rubros import aplicar

            encendidas, apagadas = aplicar(a)
            if encendidas or apagadas:
                messages.info(request, f"Ajustado para {a.get_rubro_display().lower()}:"
                              + (f" se activó {', '.join(encendidas)}." if encendidas else "")
                              + (f" Se ocultó {', '.join(apagadas)} (no se estaba usando)." if apagadas else ""))
        if a.rubro != rubro_antes and not a.plan:
            # Los módulos no cambian solos: los decide el administrador principal (pueden ser parte del plan contratado).
            from .permisos import NOMBRE_MODULO
            from .rubros import perfil

            faltan = [NOMBRE_MODULO[m] for m in perfil(a.rubro)["encendido"] if m in (a.modulos_inactivos or []) and m in NOMBRE_MODULO]
            if faltan:
                messages.info(request, f"Para {a.get_rubro_display().lower()} se recomienda: {', '.join(faltan)}. "
                              + ("Actívalos en Configuración → Módulos." if request.user.is_superuser
                                 else "Pídele al administrador principal que los active."))
        messages.success(request, "Datos del negocio guardados. Si instalaste la app en el celular, el ícono nuevo puede tardar en aparecer (o reinstálala).")
        return redirect("core:datos_negocio")
    return render(request, "core/config/negocio.html", {"form": form, "c": ajustes})


# --- Módulos del sistema (solo el administrador principal) ----------------------

def _solo_administrador(vista):
    from functools import wraps

    from django.contrib.auth.views import redirect_to_login
    from django.core.exceptions import PermissionDenied

    @wraps(vista)
    def envoltura(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        if not request.user.is_superuser:
            raise PermissionDenied
        return vista(request, *args, **kwargs)

    return envoltura


@_solo_administrador
def modulos(request):
    """El administrador principal (superusuario) decide qué módulos usa el negocio.
    Administración no puede cambiarlo: solo reparte permisos dentro de los módulos activos."""
    from .models import Ajustes

    ajustes = Ajustes.cargar()
    if request.method == "POST" and request.POST.get("accion") == "plan":
        from .bitacora import anotar
        from .planes import aplicar_plan
        from .utils import entero

        plan = request.POST.get("plan", "")
        if plan not in Ajustes.Plan.values:
            messages.error(request, "Elige un plan.")
            return redirect("core:modulos")
        antes = (ajustes.get_plan_display(), ajustes.usuarios_max)
        ajustes.usuarios_max = max(0, min(entero(request.POST.get("usuarios_max")) or 0, 999))
        ajustes.save(update_fields=["usuarios_max"])
        restablecer = request.POST.get("restablecer") == "1"
        encendidos, apagados = aplicar_plan(ajustes, plan, restablecer=restablecer)
        if antes != (ajustes.get_plan_display(), ajustes.usuarios_max) or encendidos or apagados:
            anotar("config.modulos", f"Plan {ajustes.get_plan_display()}"
                   + (f", hasta {ajustes.usuarios_max} usuarios" if ajustes.usuarios_max else "")
                   + (f"; se activó {', '.join(encendidos)}" if encendidos else "") + (f"; se apagó {', '.join(apagados)}" if apagados else ""),
                   antes={"plan": antes[0], "usuarios": antes[1]}, despues={"plan": ajustes.get_plan_display(), "usuarios": ajustes.usuarios_max})
        messages.success(request, f"Plan guardado: {ajustes.get_plan_display()}."
                         + (f" Se activó: {', '.join(encendidos)}." if encendidos else "")
                         + (f" Se apagó: {', '.join(apagados)} (sus datos se conservan)." if apagados else ""))
        return redirect("core:modulos")
    if request.method == "POST" and request.POST.get("accion") == "recomendado":
        from .bitacora import anotar
        from .rubros import aplicar

        encendidos, apagados = aplicar(ajustes, modulos=True)
        if encendidos or apagados:
            anotar("config.modulos", "Módulos según el rubro: " + "; ".join(x for x in (
                f"se activó {', '.join(encendidos)}" if encendidos else "", f"se apagó {', '.join(apagados)}" if apagados else "") if x))
        messages.success(request, f"Listo para {ajustes.get_rubro_display().lower()}."
                         + (f" Se activó: {', '.join(encendidos)}." if encendidos else "")
                         + (f" Se apagó: {', '.join(apagados)} (no tenía datos)." if apagados else "")
                         + ("" if encendidos or apagados else " Ya estaba así."))
        return redirect("core:modulos")
    if request.method == "POST":
        from .bitacora import anotar

        activos = set(request.POST.getlist("modulo"))
        antes = set(ajustes.modulos_inactivos or [])
        ajustes.modulos_inactivos = [m[0] for m in MODULOS if m[0] not in activos]
        ajustes.save(update_fields=["modulos_inactivos"])
        nombres = {m[0]: m[1] for m in MODULOS}
        encendidos = [nombres[m] for m in antes - set(ajustes.modulos_inactivos) if m in nombres]
        apagados = [nombres[m] for m in set(ajustes.modulos_inactivos) - antes if m in nombres]
        if encendidos or apagados:
            anotar("config.modulos", "; ".join(x for x in (f"Se activó {', '.join(sorted(encendidos))}" if encendidos else "",
                                                          f"se apagó {', '.join(sorted(apagados))}" if apagados else "") if x))
        apagados = [m[1] for m in MODULOS if m[0] in ajustes.modulos_inactivos]
        messages.success(request, "Módulos guardados." + (f" Desactivados: {', '.join(apagados)}." if apagados else " Todos activos."))
        return redirect("core:modulos")
    inactivos = set(ajustes.modulos_inactivos)
    from .rubros import perfil

    p = perfil(ajustes.rubro)
    from .planes import resumen, texto_cambios, usuarios_activos

    return render(request, "core/config/modulos.html", {
        "rubro": ajustes.get_rubro_display(), "ajustes": ajustes, "planes": resumen(ajustes.rubro), "opciones_plan": Ajustes.Plan.choices,
        "usuarios_activos": usuarios_activos(), "cambios_a_mano": texto_cambios(ajustes),
        "recomendado": [NOMBRE_MODULO[m[0]] for m in MODULOS if m[0] in p["encendido"]],
        "opcional": [NOMBRE_MODULO[m[0]] for m in MODULOS if m[0] in p["opcional"]],
        "difiere": any((m[0] in p["encendido"]) == (m[0] in inactivos) for m in MODULOS if m[0] in p["encendido"]),
        "modulos": [{"codigo": m[0], "nombre": m[1], "icono": m[2], "texto": m[3], "activo": m[0] not in inactivos,
                     "necesita": m[4], "necesita_nombre": NOMBRE_MODULO.get(m[4], "")} for m in MODULOS],
    })


# --- Bitácora (solo quien tiene acceso total) ---------------------------------------------

@acceso_total_requerido
def bitacora(request):
    from django.core.paginator import Paginator
    from django.db.models import Q
    from django.http import HttpResponse
    from django.utils.http import content_disposition_header

    from reportes.servicios import ATAJOS, periodo

    from .bitacora import ACCIONES, GRUPOS, texto_accion, verificar
    from .models import Bitacora
    from .utils import dias, entero

    desde, hasta, atajo = periodo(request, defecto="mes")
    qs = Bitacora.objects.filter(**dias("fecha", desde, hasta))
    grupo = request.GET.get("grupo", "")
    if grupo in GRUPOS:
        qs = qs.filter(accion__in=[c for c, (_, g) in ACCIONES.items() if g == grupo])
    usuario = entero(request.GET.get("usuario"))
    if usuario:
        qs = qs.filter(usuario_id=usuario)
    q = " ".join(request.GET.get("q", "").split())
    if q:
        qs = qs.filter(Q(descripcion__icontains=q) | Q(usuario_nombre__icontains=q))
    if request.GET.get("tipo") and request.GET.get("id"):
        qs = qs.filter(objeto_tipo=request.GET["tipo"], objeto_id=request.GET["id"])
    if request.GET.get("excel"):
        from openpyxl import Workbook

        from .excel import a_bytes

        wb = Workbook()
        ws = wb.active
        ws.title = "Bitácora"
        ws.append(["N°", "Fecha", "Usuario", "IP", "Acción", "Detalle", "Antes", "Después"])
        for b in qs.order_by("n"):
            ws.append([b.n, timezone.localtime(b.fecha).strftime("%d/%m/%Y %H:%M:%S"), b.usuario_nombre, b.ip, texto_accion(b.accion),
                       b.descripcion, str(b.antes or ""), str(b.despues or "")])
        resp = HttpResponse(a_bytes(wb), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        resp["Content-Disposition"] = content_disposition_header(True, f"bitacora_{desde:%Y%m%d}_{hasta:%Y%m%d}.xlsx")
        return resp
    query = request.GET.copy()
    query.pop("page", None)
    pagina = Paginator(qs, 50).get_page(request.GET.get("page"))
    for b in pagina.object_list:
        b.texto = texto_accion(b.accion)
    return render(request, "core/config/bitacora.html", {
        "pagina": pagina, "query": query, "desde": desde, "hasta": hasta, "atajo": atajo, "atajos": ATAJOS, "grupos": GRUPOS,
        "grupo": grupo, "q": q, "usuario": usuario, "verificacion": verificar(),
        "usuarios": User.objects.filter(pk__in=Bitacora.objects.values("usuario_id")).order_by("first_name", "username"),
    })
