from django.shortcuts import render, redirect, get_object_or_404
from django.urls import reverse
from django.contrib.auth import login, authenticate, logout
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.contrib import messages
from django.contrib.auth import update_session_auth_hash
from django.utils.html import escape
from django.utils.http import url_has_allowed_host_and_scheme
from django.db import IntegrityError, transaction
from django.db.models import Sum, Case, When, DecimalField, F, Q, Count, Prefetch, Value, OuterRef, Subquery
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.db.models.functions import TruncDay, Concat
from datetime import datetime, timedelta
from bisect import bisect_right
from bisect import bisect_right
from decimal import Decimal
from urllib.parse import urlencode
import json, re
import random
import secrets
from io import BytesIO
from django.core.files.base import ContentFile
from django.http import FileResponse, HttpResponse, JsonResponse
from django.views.decorators.http import require_POST
from django.core.mail import EmailMultiAlternatives, send_mail
from django.conf import settings
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, PageBreak
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.enums import TA_CENTER, TA_LEFT
from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
import openpyxl
from reportlab.lib.units import inch
from .forms import RegistroForm, LoginForm, ProyectoForm, ArchivoProyectoForm, DocumentoForm, DocumentoLoteForm, CarpetaForm, SalidaTerrenoForm, EmergenciaForm, PerfilForm, PasswordChangeForm, CapacitacionForm, ReunionForm, MantenimientoForm, ArchivoMantenimientoForm, InventarioForm, DevolucionInventarioForm, CajaChicaForm, AdminUserCreationForm, AdminUserChangeForm, RolForm, CompaniaForm, InventarioEditForm, InventarioGroupEditForm, AvisoForm, ReporteErrorForm, PasswordResetRequestForm, PasswordResetVerifyForm, PasswordResetNewPasswordForm, VehiculoForm, VehiculoHojaVidaForm, VehiculoDocumentacionForm, RondaVehiculoForm, LicenciaMedicaForm, LicenciaVoluntarioForm, EstadoVoluntarioForm, CargoVoluntarioForm
from .models import CatalogoAdministrable, CatalogoAuditoria, EspecialidadVoluntario, FacilitadorCapacitacion, EstadoVoluntario, CargoVoluntario, Rol, Compania, Proyecto, ArchivoProyecto, Documento, Carpeta, SalidaTerreno, SalidaTerrenoUnidad, Emergencia, EmergenciaUnidad, RegistroOperativo, Usuario, Capacitacion, CursoMalla, Mantenimiento, ArchivoMantenimiento, Inventario, DevolucionInventario, DevolucionInventarioFoto, CajaChica, CuotaVoluntario, Notificacion, Aviso, AvisoDestinatario, ReporteError, PasswordResetCode, RegistroPendiente, Vehiculo, RondaVehiculo, LicenciaMedica
from .decorators import admin_required, permiso_requerido, pertenencia_compania
from .inventory_permissions import (
    puede_acceder_inventario_compania,
    puede_editar_inventario,
    puede_gestionar_inventario_global,
)
from .chatbot import responder as responder_chatbot
import logging

logger = logging.getLogger('usuarios')


def _ordenar_voluntarios(voluntarios):
    return sorted(
        voluntarios,
        key=lambda usuario: (
            (usuario.apellido or '').casefold(),
            (usuario.nombre or '').casefold(),
            (usuario.clave_radial or '').casefold(),
        ),
    )


def _catalogo_abonable(categoria, codigo, default=True):
    if not codigo:
        return default
    elemento = CatalogoAdministrable.objects.filter(categoria=categoria, codigo=codigo).values_list('abonable', flat=True).first()
    return default if elemento is None else elemento


def _convocados_de_companias(compania_ids, asistentes=()):
    ids = set(Usuario.objects.filter(is_active=True, compania_id__in=set(compania_ids)).values_list('pk', flat=True)) if compania_ids else set()
    ids.update(int(pk) for pk in asistentes if pk)
    return ids


def _registrar_convocados_emergencia(emergencia, reemplazar=False):
    unidades = list(emergencia.unidades_asistencia.select_related('unidad').all())
    compania_ids = {detalle.unidad.compania_id for detalle in unidades if detalle.unidad.compania_id}
    asistentes = set(emergencia.asistentes.values_list('pk', flat=True))
    for detalle in unidades:
        asistentes.update(detalle.asistentes.values_list('pk', flat=True))
    compania_ids.update(Usuario.objects.filter(pk__in=asistentes).exclude(compania_id__isnull=True).values_list('compania_id', flat=True))
    ids = _convocados_de_companias(compania_ids, asistentes)
    ya_tiene_convocados = emergencia.convocados.exists()
    if reemplazar or not ya_tiene_convocados:
        emergencia.convocados.set(ids)
    else:
        # La nómina convocada es una foto del día del registro. Al editar una
        # emergencia no se debe sumar toda la dotación actual de la compañía.
        emergencia.convocados.add(*asistentes)


def _registrar_convocados_salida(salida, reemplazar=False):
    compania_ids = set(salida.unidades.exclude(compania_id__isnull=True).values_list('compania_id', flat=True))
    asistentes = set(SalidaTerrenoUnidad.objects.filter(salida=salida).values_list('asistentes__pk', flat=True))
    asistentes.discard(None)
    if salida.personal_a_cargo_id:
        asistentes.add(salida.personal_a_cargo_id)
    compania_ids.update(Usuario.objects.filter(pk__in=asistentes).exclude(compania_id__isnull=True).values_list('compania_id', flat=True))
    ids = _convocados_de_companias(compania_ids, asistentes)
    ya_tiene_convocados = salida.convocados.exists()
    if reemplazar or not ya_tiene_convocados:
        salida.convocados.set(ids)
    else:
        salida.convocados.add(*asistentes)


def _categoria_abono(codigo='', tipo='', curso_malla=False, malla=''):
    clave = (codigo or '').strip().casefold()
    if curso_malla or (tipo or '').strip().casefold() in {'curso', 'cursos'} and malla and malla != 'Otros':
        return 'cursos_malla'
    familia = re.search(r'\b10-(\d+)\b', clave)
    if familia:
        numero = int(familia.group(1))
        if 0 <= numero <= 14:
            return 'emergencias'
        if numero in {20, 21, 26, 28, 29, 30}:
            return 'citaciones'
    mapa_claves = {
        22: 'reuniones', 23: 'ejercicios', 24: 'academias',
        25: 'campanas', 27: 'servicios_especiales',
    }
    if familia and numero in mapa_claves:
        return mapa_claves[numero]
    if clave in {'10-20', '10-21', '10-26', '10-28', '10-29', '10-30'}:
        return 'citaciones'
    if clave in {'10-22', '10-23', '10-24', '10-25', '10-27'}:
        return {'10-22': 'reuniones', '10-23': 'ejercicios', '10-24': 'academias', '10-25': 'campanas', '10-27': 'servicios_especiales'}[clave]
    tipo_normalizado = (tipo or '').strip().casefold()
    if tipo_normalizado in {'reunión', 'reunion', 'reuniones'}:
        return 'reuniones'
    if tipo_normalizado in {'ejercicio de compañía', 'ejercicio de compania', 'ejercicio', 'ejercicios'}:
        return 'ejercicios'
    if tipo_normalizado in {'academia', 'academias'}:
        return 'academias'
    if tipo_normalizado in {'campaña económica', 'campana economica', 'campaña', 'campana', 'campañas', 'campanas'}:
        return 'campanas'
    if tipo_normalizado in {'servicio_especial', 'servicio especial'}:
        return 'servicios_especiales'
    if tipo_normalizado in {'combustible_6_14', 'se_dirige_6_13', 'rodaje', 'rodaje_6_13', 'salida', 'salida_terreno', 'salida a terreno'}:
        return 'salidas_terreno'
    if tipo_normalizado in {'charla', 'charlas'}:
        return 'charlas'
    if tipo_normalizado in {'curso', 'cursos'} and (curso_malla or malla):
        return 'cursos_malla'
    return 'otros'


def _fecha_local_abono(valor):
    if not valor:
        return None
    return timezone.localtime(valor).date() if timezone.is_aware(valor) else valor.date()


def _limite_datetime_abono(valor, incluir_dia_siguiente=False):
    fecha = parse_date(valor) if isinstance(valor, str) else valor
    if not fecha:
        return None
    if incluir_dia_siguiente:
        fecha += timedelta(days=1)
    momento = datetime.combine(fecha, datetime.min.time())
    return timezone.make_aware(momento, timezone.get_current_timezone())


def _construir_eventos_abono(fecha_inicio=None, fecha_fin=None):
    eventos = []
    inicio_dt = _limite_datetime_abono(fecha_inicio)
    fin_exclusivo_dt = _limite_datetime_abono(fecha_fin, incluir_dia_siguiente=True)
    usuarios_por_compania = {}
    compania_por_usuario = {}
    for usuario_id, compania_id in Usuario.objects.filter(is_active=True, compania__isnull=False).values_list('pk', 'compania_id'):
        usuarios_por_compania.setdefault(compania_id, set()).add(usuario_id)
        compania_por_usuario[usuario_id] = compania_id

    def convocados_de_companias(compania_ids, asistentes):
        resultado = set(asistentes)
        for compania_id in compania_ids:
            resultado.update(usuarios_por_compania.get(compania_id, set()))
        return resultado

    actividades = Capacitacion.objects.select_related('curso_malla').prefetch_related(
        'asistentes', 'companias_invitadas', 'convocados',
    )
    if inicio_dt:
        actividades = actividades.filter(fecha_inicio__gte=inicio_dt)
    if fin_exclusivo_dt:
        actividades = actividades.filter(fecha_inicio__lt=fin_exclusivo_dt)
    for actividad in actividades:
        fecha = _fecha_local_abono(actividad.fecha_inicio)
        if not fecha:
            continue
        asistentes = set(actividad.asistentes.values_list('pk', flat=True))
        convocados = set(actividad.convocados.values_list('pk', flat=True))
        companias = set(actividad.companias_invitadas.values_list('pk', flat=True))
        if not convocados:
            convocados = convocados_de_companias(companias, asistentes)
        else:
            convocados.update(asistentes)
        categoria = _categoria_abono(
            codigo=actividad.clave_citacion_curso,
            tipo=actividad.tipo_actividad,
            curso_malla=bool(actividad.curso_malla_id),
            malla=actividad.malla,
        )
        eventos.append({
            'id': f'actividad:{actividad.pk}', 'fecha': fecha,
            'nombre': actividad.nombre, 'codigo': actividad.clave_citacion_curso or '',
            'categoria': categoria, 'convocados': convocados, 'asistentes': asistentes,
            'abonable': bool(actividad.abonable_al_registrar), 'tipo': actividad.get_tipo_actividad_display(),
        })

    emergencias = Emergencia.objects.prefetch_related(
        'asistentes', 'convocados', 'unidades_asistencia__asistentes', 'unidades_asistencia__unidad',
    )
    if inicio_dt:
        emergencias = emergencias.filter(fecha_hora_alarma__gte=inicio_dt)
    if fin_exclusivo_dt:
        emergencias = emergencias.filter(fecha_hora_alarma__lt=fin_exclusivo_dt)
    for emergencia in emergencias:
        fecha = _fecha_local_abono(emergencia.fecha_hora_alarma)
        if not fecha:
            continue
        asistentes = set(emergencia.asistentes.values_list('pk', flat=True))
        companias = set()
        for detalle in emergencia.unidades_asistencia.all():
            if detalle.unidad.compania_id:
                companias.add(detalle.unidad.compania_id)
            asistentes.update(detalle.asistentes.values_list('pk', flat=True))
        convocados = set(emergencia.convocados.values_list('pk', flat=True))
        if not convocados:
            companias.update(compania_por_usuario[usuario_id] for usuario_id in asistentes if usuario_id in compania_por_usuario)
            convocados = convocados_de_companias(companias, asistentes)
        else:
            convocados.update(asistentes)
        categoria_emergencia = _categoria_abono(codigo=emergencia.tipo)
        eventos.append({
            'id': f'emergencia:{emergencia.pk}', 'fecha': fecha,
            'nombre': emergencia.get_tipo_display() or emergencia.tipo,
            'codigo': emergencia.tipo or '', 'categoria': categoria_emergencia,
            'convocados': convocados, 'asistentes': asistentes, 'abonable': True,
            'tipo': 'Emergencia', 'es_emergencia': True,
        })

    salidas = SalidaTerreno.objects.prefetch_related(
        'unidades__compania', 'asistencias_unidades__asistentes', 'convocados',
    )
    if inicio_dt:
        salidas = salidas.filter(fecha_hora_salida__gte=inicio_dt)
    if fin_exclusivo_dt:
        salidas = salidas.filter(fecha_hora_salida__lt=fin_exclusivo_dt)
    salidas = list(salidas)
    registros_por_salida = {}
    salida_ids = [salida.pk for salida in salidas]
    for registro in RegistroOperativo.objects.filter(salida_terreno_id__in=salida_ids).prefetch_related('asistentes').order_by('-creado_en', '-pk'):
        registros_por_salida.setdefault(registro.salida_terreno_id, registro)
    for salida in salidas:
        fecha = _fecha_local_abono(salida.fecha_hora_salida)
        if not fecha:
            continue
        registro = registros_por_salida.get(salida.pk)
        asistentes = set()
        companias = set()
        for detalle in salida.asistencias_unidades.all():
            asistentes.update(detalle.asistentes.values_list('pk', flat=True))
        for unidad in salida.unidades.all():
            if unidad.compania_id:
                companias.add(unidad.compania_id)
        if salida.personal_a_cargo_id:
            asistentes.add(salida.personal_a_cargo_id)
        if registro and registro.maquinista_id:
            asistentes.add(registro.maquinista_id)
        if registro:
            asistentes.update(registro.asistentes.values_list('pk', flat=True))
        categoria = _categoria_abono(
            codigo=registro.codigo if registro else '',
            tipo=registro.tipo if registro else 'salida_terreno',
        )
        convocados = set(salida.convocados.values_list('pk', flat=True))
        if not convocados:
            companias.update(compania_por_usuario[usuario_id] for usuario_id in asistentes if usuario_id in compania_por_usuario)
            convocados = convocados_de_companias(companias, asistentes)
        else:
            convocados.update(asistentes)
        eventos.append({
            'id': f'salida:{salida.pk}', 'fecha': fecha,
            'nombre': salida.motivo or 'Salida a terreno',
            'codigo': (registro.codigo or '') if registro else '',
            'categoria': categoria, 'convocados': convocados, 'asistentes': asistentes,
            'abonable': bool(registro.abonable_al_registrar if registro else salida.abonable_al_registrar),
            'tipo': registro.get_tipo_display() if registro else 'Salida a terreno',
        })
    eventos.sort(key=lambda evento: (evento['fecha'], evento['id']), reverse=True)
    return eventos


def _rut_abono_parcial(rut):
    texto = (rut or '').strip()
    if not texto:
        return 'Sin RUT'
    rut_normalizado = ''.join(caracter for caracter in texto.upper() if caracter.isdigit() or caracter == 'K')
    if len(rut_normalizado) < 2:
        return '•' * len(rut_normalizado)
    cuerpo, verificador = rut_normalizado[:-1], rut_normalizado[-1]
    inicio = cuerpo[:2] if len(cuerpo) >= 8 else cuerpo[:1]
    return f'{inicio}.***.***-{verificador}'


def redirect_to_previous_page(request, fallback):
    """Return to the same local screen after a form action, or use its module fallback."""
    previous_page = request.META.get('HTTP_REFERER', '')
    if previous_page and url_has_allowed_host_and_scheme(
        previous_page,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return redirect(previous_page)
    return redirect(fallback)

def _enviar_codigo_registro(registro):
    nombre = escape(registro.nombre)
    html_message = f'''\
    <!DOCTYPE html>
    <html>
    <head><meta charset="UTF-8"></head>
    <body style="margin:0; padding:0; background-color:#f4f4f7; font-family:'Segoe UI', Tahoma, Geneva, Verdana, sans-serif;">
        <table width="100%" cellpadding="0" cellspacing="0" style="background-color:#f4f4f7; padding:40px 0;">
            <tr><td align="center">
                <table width="500" cellpadding="0" cellspacing="0" style="background:#ffffff; border-radius:12px; overflow:hidden; box-shadow:0 4px 20px rgba(0,0,0,0.08);">
                    <tr><td style="background:linear-gradient(135deg,#dc3545,#c82333); padding:30px 40px; text-align:center;">
                        <img src="https://www.sigbomberosmulchen.cl/media/logos_companias/Compania_general.png" alt="Logo Bomberos" style="max-width:100px; border-radius:8px; margin-bottom:10px;">
                        <h2 style="color:#ffffff; margin:10px 0 0; font-size:20px; font-weight:600;">Cuerpo de Bomberos de Mulchén</h2>
                    </td></tr>
                    <tr><td style="padding:40px;">
                        <h1 style="color:#212529; font-size:24px; text-align:center; margin:0 0 10px;">Código de Verificación</h1>
                        <p style="color:#6c757d; font-size:14px; text-align:center; margin:0 0 30px; line-height:1.6;">
                            Hola <strong>{nombre}</strong>, ingresa este código para verificar tu correo y completar la creación de tu cuenta.
                        </p>
                        <table width="100%" cellpadding="0" cellspacing="0"><tr><td align="center">
                            <div style="background:#f8f9fa; border:2px dashed #dc3545; border-radius:12px; padding:20px 30px; display:inline-block;">
                                <span style="font-size:36px; font-weight:700; letter-spacing:12px; color:#dc3545; font-family:monospace;">{registro.codigo}</span>
                            </div>
                        </td></tr></table>
                        <p style="color:#6c757d; font-size:13px; text-align:center; margin:25px 0 0; line-height:1.6;">
                            Este código es válido por <strong>15 minutos</strong> y permite hasta 5 intentos.<br>
                            Si no solicitaste esta cuenta, puedes ignorar este correo con total seguridad.
                        </p>
                    </td></tr>
                    <tr><td style="background:#f8f9fa; padding:20px 40px; text-align:center; border-top:1px solid #e9ecef;">
                        <p style="color:#adb5bd; font-size:12px; margin:0;">Sistema de Gestión de Bomberos &copy; 2026<br>Este es un correo automático, por favor no responder.</p>
                    </td></tr>
                </table>
            </td></tr>
        </table>
    </body>
    </html>
    '''
    enviados = send_mail(
        'Código de Verificación - Sistema Bomberos',
        (
            f"Hola {registro.nombre},\n\n"
            f"Tu código para verificar el correo y crear tu cuenta es: {registro.codigo}\n\n"
            "El código es válido por 15 minutos y permite hasta 5 intentos.\n"
            "Si no solicitaste esta cuenta, puedes ignorar este mensaje."
        ),
        settings.DEFAULT_FROM_EMAIL,
        [registro.email],
        fail_silently=False,
        html_message=html_message,
    )
    if enviados != 1:
        raise RuntimeError('El servidor de correo no confirmó el envío del código.')


def _limpiar_registros_pendientes_expirados():
    limite = timezone.now() - timedelta(minutes=15)
    for registro in RegistroPendiente.objects.filter(creado_en__lt=limite).iterator():
        if registro.foto_perfil:
            registro.foto_perfil.delete(save=False)
        registro.delete()


def registro_view(request):
    _limpiar_registros_pendientes_expirados()
    if request.method == 'POST':
        form = RegistroForm(request.POST, request.FILES)
        if form.is_valid():
            user = form.save(commit=False)
            email = form.cleaned_data['email'].strip()
            anterior = RegistroPendiente.objects.filter(email__iexact=email).first()
            if anterior:
                if anterior.foto_perfil:
                    anterior.foto_perfil.delete(save=False)
                anterior.delete()

            registro = RegistroPendiente(
                email=email,
                nombre=user.nombre,
                apellido=user.apellido,
                rut=user.rut,
                clave_radial=user.clave_radial,
                compania=user.compania,
                password=user.password,
                codigo=f"{secrets.randbelow(900000) + 100000}",
                foto_perfil=form.cleaned_data.get('foto_perfil'),
            )
            registro.save()
            try:
                _enviar_codigo_registro(registro)
            except Exception:
                logger.exception('No se pudo enviar el código de verificación de registro a %s', email)
                if registro.foto_perfil:
                    registro.foto_perfil.delete(save=False)
                registro.delete()
                messages.error(request, 'No se pudo enviar el correo de verificación. Revisa tu dirección e inténtalo nuevamente.')
            else:
                request.session['registro_pendiente_email'] = email
                request.session.set_expiry(30 * 60)
                messages.success(request, 'Te enviamos un código de verificación. Ingrésalo para completar tu registro.')
                return redirect('registro_verificar')
        else:
            messages.error(request, 'Por favor, corrige los errores en el formulario.')
    else:
        form = RegistroForm()
    
    return render(request, 'usuarios/registro.html', {'form': form})


def registro_verificar_view(request):
    email = request.session.get('registro_pendiente_email')
    if not email:
        return redirect('registro')

    registro = RegistroPendiente.objects.filter(email=email).first()
    if not registro:
        request.session.pop('registro_pendiente_email', None)
        messages.error(request, 'La solicitud de registro ya no está disponible. Completa el formulario nuevamente.')
        return redirect('registro')

    codigo_ingresado = ''
    error = None
    if request.method == 'POST':
        if request.POST.get('accion') == 'reenviar':
            registro.codigo = f"{secrets.randbelow(900000) + 100000}"
            registro.creado_en = timezone.now()
            registro.intentos = 0
            registro.save(update_fields=['codigo', 'creado_en', 'intentos'])
            try:
                _enviar_codigo_registro(registro)
            except Exception:
                logger.exception('No se pudo reenviar el código de verificación de registro a %s', email)
                messages.error(request, 'No se pudo reenviar el código. Inténtalo nuevamente.')
            else:
                messages.success(request, 'Enviamos un nuevo código a tu correo. El código anterior dejó de ser válido.')
            return redirect('registro_verificar')

        codigo_ingresado = request.POST.get('codigo', '').strip()
        if not re.fullmatch(r'\d{6}', codigo_ingresado):
            error = 'Ingresa el código de 6 dígitos que enviamos a tu correo.'
        elif not registro.is_valid() or registro.intentos >= 5:
            error = 'El código venció o superaste los intentos permitidos. Puedes solicitar uno nuevo.'
        else:
            registro.intentos += 1
            registro.save(update_fields=['intentos'])
            if registro.codigo != codigo_ingresado:
                error = f'El código no es correcto. Intento {registro.intentos} de 5.'
            else:
                identificador_ya_usado = Usuario.objects.filter(
                    Q(email__iexact=registro.email) | Q(rut=registro.rut)
                ).exists()
                if identificador_ya_usado:
                    if registro.foto_perfil:
                        registro.foto_perfil.delete(save=False)
                    registro.delete()
                    request.session.pop('registro_pendiente_email', None)
                    messages.success(request, 'Correo verificado. Si la solicitud procede, quedará pendiente de aprobación administrativa.')
                    return redirect('login')
                try:
                    with transaction.atomic():
                        registro = RegistroPendiente.objects.select_for_update().get(pk=registro.pk)
                        if not registro.is_valid() or registro.codigo != codigo_ingresado:
                            raise ValueError('El código venció o ya no es válido.')
                        user = Usuario(
                            email=registro.email,
                            nombre=registro.nombre,
                            apellido=registro.apellido,
                            rut=registro.rut,
                            clave_radial=registro.clave_radial,
                            compania=registro.compania,
                            password=registro.password,
                            is_active=False,
                        )
                        user.rol, _ = Rol.objects.get_or_create(
                            nombre='Usuario',
                            defaults={'descripcion': 'Usuario estándar del sistema'}
                        )
                        user.save()

                        if registro.foto_perfil:
                            registro.foto_perfil.open('rb')
                            foto = ContentFile(registro.foto_perfil.read())
                            registro.foto_perfil.close()
                            nombre_archivo = registro.foto_perfil.name.rsplit('/', 1)[-1]
                            user.foto_perfil.save(nombre_archivo, foto, save=True)
                            registro.foto_perfil.delete(save=False)

                        admins = Usuario.objects.filter(is_superuser=True)
                        Notificacion.objects.bulk_create([
                            Notificacion(
                                usuario=admin,
                                mensaje=f"Nueva solicitud de registro: {user.get_full_name()}",
                                link="/administracion/?tab=requests"
                            ) for admin in admins
                        ])
                        registro.delete()
                except ValueError as exc:
                    error = str(exc)
                except IntegrityError:
                    logger.exception('No se pudo crear la cuenta verificada para %s', email)
                    registro_error = RegistroPendiente.objects.filter(email=email).first()
                    if registro_error:
                        if registro_error.foto_perfil:
                            registro_error.foto_perfil.delete(save=False)
                        registro_error.delete()
                    messages.success(request, 'Correo verificado. Si la solicitud procede, quedará pendiente de aprobación administrativa.')
                    request.session.pop('registro_pendiente_email', None)
                    return redirect('login')
                else:
                    request.session.pop('registro_pendiente_email', None)
                    messages.success(request, 'Correo verificado. Si la solicitud procede, quedará pendiente de aprobación administrativa.')
                    return redirect('login')

    return render(request, 'usuarios/registro_verificar.html', {
        'correo_destino': email,
        'codigo': codigo_ingresado,
        'error_verificacion': error,
        'codigo_expirado': not registro.is_valid() or registro.intentos >= 5,
    })

def login_view(request):
    if request.method == 'POST':
        form = LoginForm(request, data=request.POST)
        if form.is_valid():
            email = form.cleaned_data.get('username')
            password = form.cleaned_data.get('password')
            user = authenticate(request, email=email, password=password)
            
            if user is not None:
                login(request, user)
                messages.success(request, f'¡Bienvenido {user.get_full_name()}!')
                return redirect('dashboard')
            else:
                messages.error(request, 'Credenciales inválidas')
        else:
            messages.error(request, 'Por favor corrige los errores')
    else:
        form = LoginForm()
    
    return render(request, 'usuarios/login.html', {'form': form})

def logout_view(request):
    logout(request)
    messages.info(request, 'Has cerrado sesión exitosamente.')
    return redirect('login')

def verificar_recordatorios_mantenimiento():
    from django.core.cache import cache
    from django.utils import timezone
    from django.urls import reverse
    from .models import Mantenimiento, Notificacion, Usuario
    
    today_date = timezone.now().date()
    last_run = cache.get('maintenance_reminders_last_run')
    
    if last_run == today_date:
        return
        
    pendientes = Mantenimiento.objects.exclude(estado='Finalizado')
    administradores = Usuario.objects.filter(is_superuser=True)
    
    for mant in pendientes:
        dias_restantes = (mant.fecha - today_date).days
        
        if dias_restantes in [7, 4, 2, 0]:
            if dias_restantes == 0:
                mensaje = f"Recordatorio: Mantenimiento para '{mant.vehiculo}' es HOY."
            else:
                mensaje = f"Recordatorio: Faltan {dias_restantes} días para el mantenimiento de '{mant.vehiculo}'."
                
            try:
                link_url = reverse('mantenimiento')
            except:
                link_url = ''
                
            for admin in administradores:
                already_notified = Notificacion.objects.filter(
                    usuario=admin, 
                    mensaje=mensaje, 
                    fecha_creacion__date=today_date
                ).exists()
                
                if not already_notified:
                    Notificacion.objects.create(
                        usuario=admin,
                        mensaje=mensaje,
                        link=link_url
                    )
                    
    cache.set('maintenance_reminders_last_run', today_date, 60*60*12)


def verificar_recordatorios_documentacion_vehiculos():
    from django.core.cache import cache
    from django.urls import reverse

    hoy = timezone.localdate()
    cache_key = 'vehicle_document_reminders_last_run'
    if cache.get(cache_key) == hoy:
        return

    documentos = [
        ('revision_tecnica_vencimiento', 'Revisión técnica'),
        ('permiso_circulacion_vencimiento', 'Permiso de circulación'),
        ('soap_vencimiento', 'SOAP'),
        ('seguro_vencimiento', 'Seguro'),
    ]
    hitos = (7, 14, 21, 30)
    vehiculos = Vehiculo.objects.filter(
        responsable_documentacion__isnull=False
    ).select_related('responsable_documentacion')

    for vehiculo in vehiculos:
        responsable = vehiculo.responsable_documentacion
        for campo_fecha, nombre_documento in documentos:
            vencimiento = getattr(vehiculo, campo_fecha)
            if not vencimiento:
                continue
            dias_restantes = (vencimiento - hoy).days
            if dias_restantes < 0:
                mensaje = f'{vehiculo.nombre} ({vehiculo.patente}): {nombre_documento} está vencido desde el {vencimiento:%d/%m/%Y}.'
            elif dias_restantes == 0:
                mensaje = f'{vehiculo.nombre} ({vehiculo.patente}): {nombre_documento} vence hoy ({vencimiento:%d/%m/%Y}).'
            else:
                hito = next((dias for dias in hitos if dias_restantes <= dias), None)
                if hito is None:
                    continue
                mensaje = f'{vehiculo.nombre} ({vehiculo.patente}): aviso de {hito} días para {nombre_documento}; vence el {vencimiento:%d/%m/%Y}.'

            if Notificacion.objects.filter(usuario=responsable, mensaje=mensaje).exists():
                continue
            Notificacion.objects.create(
                usuario=responsable,
                mensaje=mensaje[:255],
                link=reverse('vehiculo_hoja_vida', kwargs={'vehiculo_id': vehiculo.pk}) + '?tab=documentacion',
            )

    cache.set(cache_key, hoy, 60 * 60 * 24)

@login_required
def dashboard_view(request):
    # Ejecutar la verificación de recordatorios (silencioso y cacheados)
    verificar_recordatorios_mantenimiento()
    verificar_recordatorios_documentacion_vehiculos()
    
    modules = [
        {'id': 'dashboard_summary', 'url_name': 'dashboard_summary', 'icon': 'bi-bar-chart-line-fill', 'title': 'Ver Resumen General', 'desc': 'Visualiza KPIs, gráficos y actividad reciente del sistema.'},
        {'id': 'novedades', 'url_name': 'novedades', 'icon': 'bi-megaphone-fill', 'title': 'Novedades', 'desc': 'Tablón de comunicados y avisos del Cuerpo.'},
        {'id': 'documentos', 'url_name': 'documentos', 'icon': 'bi-file-earmark-text-fill', 'title': 'Documentos', 'desc': 'Gestión de documentos e informes'},
        {'id': 'inventario', 'url_name': 'inventario', 'icon': 'bi-box-seam-fill', 'title': 'Inventario', 'desc': 'Control de equipos y herramientas'},
        {'id': 'emergencias', 'url_name': 'emergencias', 'icon': 'bi-exclamation-octagon-fill', 'title': 'Emergencias', 'desc': 'Gestión de emergencias y salidas a terreno'},
        {'id': 'capacitaciones', 'url_name': 'capacitaciones', 'icon': 'bi-mortarboard-fill', 'title': 'Cursos y Capacitaciones', 'desc': 'Programación y seguimiento de cursos y entrenamientos'},
        {'id': 'mantenimiento', 'url_name': 'mantenimiento', 'icon': 'bi-wrench-adjustable-circle-fill', 'title': 'Mantenimiento', 'desc': 'Gestión de la flota vehicular'},
        {'id': 'caja_chica', 'url_name': 'caja_chica', 'icon': 'bi-wallet-fill', 'title': 'Caja', 'desc': 'Control de gastos menores'},
        {'id': 'proyectos', 'url_name': 'proyectos', 'icon': 'bi-graph-up-arrow', 'title': 'Proyectos', 'desc': 'Seguimiento de proyectos y mejoras'},
        {'id': 'scan_qr', 'url_name': 'scan_qr_page', 'icon': 'bi-qr-code-scan', 'title': 'Escanear QR', 'desc': 'Identifica un ítem de inventario usando su código QR.'},
        {'id': 'inspectores', 'url_name': 'inspectores', 'icon': 'bi-search', 'title': 'Inspectores', 'desc': 'Documentos y archivos exclusivos de inspectores'},
        {'id': 'administracion', 'url_name': 'administracion', 'icon': 'bi-gear-fill', 'title': 'Administración', 'desc': 'Configuración y gestión de usuarios'},
    ]

    # Filtrar módulos basados en los permisos del usuario
    if request.user.is_superuser:
        filtered_modules = list(modules)
        if not request.user.es_inspector:
            filtered_modules = [m for m in filtered_modules if m['id'] != 'inspectores']
    else:
        filtered_modules = []
        rol = request.user.rol
        for m in modules:
            # Modulos estrictamente para superusuario
            if m['id'] in ['administracion']:
                nombre_rol = (getattr(rol, 'nombre', '') or '').strip().casefold()
                if request.user.is_staff or (rol and nombre_rol in {'admin', 'administrador'}):
                    filtered_modules.append(m)
                continue
            
            if m['id'] == 'inspectores':
                if request.user.es_inspector:
                    filtered_modules.append(m)
                continue
            
            # Módulos controlados mediante los permisos configurados en el Rol
            if rol:
                if m['id'] == 'dashboard_summary' and rol.ver_resumen_general: filtered_modules.append(m)
                elif m['id'] == 'novedades' and (rol.ver_novedades or rol.ver_avisos or rol.editar_avisos): filtered_modules.append(m)
                elif m['id'] == 'documentos' and rol.ver_documentacion: filtered_modules.append(m)
                elif m['id'] == 'inventario' and rol.ver_inventario: filtered_modules.append(m)
                elif m['id'] == 'emergencias' and (rol.ver_emergencias or rol.ver_salidas_terreno): filtered_modules.append(m)
                elif m['id'] == 'capacitaciones' and rol.ver_capacitaciones: filtered_modules.append(m)
                elif m['id'] == 'mantenimiento' and rol.ver_mantenimientos: filtered_modules.append(m)
                elif m['id'] == 'caja_chica' and rol.ver_caja_chica: filtered_modules.append(m)
                elif m['id'] == 'scan_qr' and rol.ver_escanear_qr: filtered_modules.append(m)
                elif m['id'] == 'proyectos' and rol.ver_proyectos: filtered_modules.append(m)

    if request.user.es_programador:
        filtered_modules.append({
            'id': 'reportes_errores',
            'url_name': 'reportes_errores',
            'icon': 'bi-bug-fill',
            'title': 'Seguimiento de errores',
            'desc': 'Revisa y actualiza los reportes de errores del sistema.',
        })

    rol = getattr(request.user, 'rol', None)
    if request.user.is_superuser or bool(rol and rol.ver_estadisticas_operativas):
        filtered_modules.append({
            'id': 'estadisticas_operativas',
            'url_name': 'estadisticas_operativas',
            'icon': 'bi-activity',
            'title': 'Estadísticas Operativas',
            'desc': 'Analiza emergencias, unidades, asistencia y rondas.',
        })

    # Obtener los avisos para el usuario actual
    avisos_usuario = AvisoDestinatario.objects.filter(
        usuario=request.user
    ).select_related('aviso', 'aviso__creado_por').order_by('-aviso__fecha_creacion')[:10]

    context = {
        'modules': filtered_modules,
        'avisos_usuario': avisos_usuario,
    }
    return render(request, 'usuarios/inicio.html', context)


@login_required
def novedades_view(request):
    rol = getattr(request.user, 'rol', None)
    puede_gestionar = request.user.is_superuser or bool(rol and (rol.ver_avisos or rol.editar_avisos))
    puede_publicar = request.user.is_superuser or bool(rol and rol.editar_avisos)
    puede_ver = request.user.is_superuser or bool(rol and (rol.ver_novedades or rol.ver_avisos or rol.editar_avisos))
    if not puede_ver:
        messages.error(request, 'No tienes permiso para acceder a Novedades.')
        return redirect('dashboard')

    avisos = AvisoDestinatario.objects.filter(usuario=request.user).select_related('aviso', 'aviso__creado_por').order_by('-aviso__fecha_creacion')
    categoria = request.GET.get('categoria', '')
    if categoria in dict(Aviso.CATEGORIA_CHOICES):
        avisos = avisos.filter(aviso__categoria=categoria)
    avisos_administrados = (
        Aviso.objects.all().prefetch_related('destinatarios', 'destinatarios__usuario')
        if puede_gestionar else Aviso.objects.none()
    )
    aviso_form = AvisoForm() if puede_publicar else None
    usuarios_aviso = aviso_form.fields['usuarios'].queryset if aviso_form else Usuario.objects.none()
    return render(request, 'usuarios/novedades.html', {
        'avisos': avisos,
        'avisos_administrados': avisos_administrados,
        'categorias': Aviso.CATEGORIA_CHOICES,
        'categoria_seleccionada': categoria,
        'puede_gestionar_avisos': puede_gestionar,
        'puede_publicar_avisos': puede_publicar,
        'aviso_form': aviso_form,
        'usuarios_aviso': usuarios_aviso,
        'companias_aviso': Compania.objects.order_by('nombre') if puede_publicar else Compania.objects.none(),
    })


def _puede_ver_licencias_voluntario(usuario, compania_id):
    if usuario.is_superuser:
        return True
    rol = getattr(usuario, 'rol', None)
    if not rol or not rol.ver_licencias_voluntarios:
        return False
    nombre = (rol.nombre or '').strip().casefold()
    nombre = nombre.translate(str.maketrans('áéíóú', 'aeiou'))
    es_comandancia = any(nombre.startswith(prefijo) for prefijo in (
        'comandante', 'superintendente', 'vice superintendente',
        'vicesuperintendente', 'segundo comandante', '2do comandante',
    ))
    es_directivo_compania = any(nombre.startswith(prefijo) for prefijo in (
        'director', 'capitan', 'secretario de compania', 'secretaria de compania',
    )) or nombre in {'secretario', 'secretaria'}
    return es_comandancia or (es_directivo_compania and usuario.compania_id == compania_id)


@login_required
def licencia_medica_archivo_view(request, licencia_id):
    rol = getattr(request.user, 'rol', None)
    if not (request.user.is_superuser or bool(rol and rol.ver_licencias_voluntarios)):
        messages.error(request, 'No tienes permiso para acceder a este archivo.')
        return redirect('dashboard')
    licencia = get_object_or_404(LicenciaMedica.objects.select_related('integrante'), pk=licencia_id)
    if not _puede_ver_licencias_voluntario(request.user, licencia.compania_id):
        messages.error(request, 'No tienes permiso para acceder a este archivo de otra compañía.')
        return redirect('dashboard')
    if not licencia.archivo or not licencia.archivo.storage.exists(licencia.archivo.name):
        messages.error(request, 'El archivo adjunto no está disponible.')
        return redirect('voluntario_detalle', user_id=licencia.integrante_id)

    nombre_archivo = licencia.archivo.name.rsplit('/', 1)[-1]
    return FileResponse(licencia.archivo.open('rb'), as_attachment=True, filename=nombre_archivo)

@login_required
def dashboard_summary_view(request):
    if not request.user.is_superuser and not (request.user.rol and request.user.rol.ver_resumen_general):
        messages.error(request, 'No tienes permiso para acceder al Resumen General.')
        return redirect('dashboard')

    # --- KPIs / Tarjetas de Resumen ---
    total_users = Usuario.objects.count()
    total_budget = Proyecto.objects.aggregate(total=Sum('presupuesto'))['total'] or 0
    now = timezone.now()
    start_of_month = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    emergencies_this_month = Emergencia.objects.filter(fecha_hora_alarma__gte=start_of_month).count()

    # --- Lógica de Filtro para Caja ---
    caja_chica_qs = CajaChica.objects.all()
    nombre_caja = "Global" # Título por defecto
    filtro_compania_caja = 'todas'

    if request.user.is_superuser:
        filtro_compania_caja = request.GET.get('compania_caja', 'todas')
        if filtro_compania_caja == 'general':
            caja_chica_qs = caja_chica_qs.filter(compania__isnull=True)
            nombre_caja = "Caja General"
        elif filtro_compania_caja != 'todas' and filtro_compania_caja.isdigit():
            caja_chica_qs = caja_chica_qs.filter(compania_id=filtro_compania_caja)
            try:
                nombre_caja = Compania.objects.get(id=filtro_compania_caja).nombre
            except Compania.DoesNotExist:
                nombre_caja = "Desconocida"
        else:
            nombre_caja = "Todas las Cajas"
    else: # Usuario no-admin
        filtro_compania_caja = None
        if request.user.compania:
            caja_chica_qs = caja_chica_qs.filter(compania=request.user.compania)
            nombre_caja = request.user.compania.nombre
        else:
            caja_chica_qs = CajaChica.objects.none()
            nombre_caja = "Sin Compañía"

    saldo_caja_chica = caja_chica_qs.aggregate(
        saldo=Sum(Case(When(tipo='Ingreso', then=F('monto')), When(tipo='Egreso', then=-F('monto')), output_field=DecimalField()))
    )['saldo'] or 0.00
    # --- Datos para Gráfico de Emergencias (Dona) ---
    emergencias_por_tipo = Emergencia.objects.values('tipo').annotate(count=Count('id')).order_by('-count')
    emergencia_labels = [item['tipo'] for item in emergencias_por_tipo]
    emergencia_data = [item['count'] for item in emergencias_por_tipo]

    # --- Datos para Gráfico de Caja (Líneas) ---
    today = timezone.now()
    start_date = (today - timedelta(days=29)).replace(hour=0, minute=0, second=0, microsecond=0)
    
    # Generar todas las fechas de los últimos 30 días
    date_range = [start_date + timedelta(days=x) for x in range(30)]
    caja_chica_labels = [d.strftime('%d/%m') for d in date_range]

    # Obtener datos de ingresos y egresos (agrupados en memoria para evitar errores de CONVERT_TZ en MySQL)
    ingresos_qs = caja_chica_qs.filter(tipo='Ingreso', fecha__gte=start_date)
    egresos_qs = caja_chica_qs.filter(tipo='Egreso', fecha__gte=start_date)

    ingresos_map = {}
    for item in ingresos_qs:
        day_val = item.fecha.date() if hasattr(item.fecha, 'date') else item.fecha
        ingresos_map[day_val] = float(ingresos_map.get(day_val, 0)) + float(item.monto)

    egresos_map = {}
    for item in egresos_qs:
        day_val = item.fecha.date() if hasattr(item.fecha, 'date') else item.fecha
        egresos_map[day_val] = float(egresos_map.get(day_val, 0)) + float(item.monto)

    caja_chica_ingresos = [float(ingresos_map.get(d.date(), 0)) for d in date_range]
    caja_chica_egresos = [float(egresos_map.get(d.date(), 0)) for d in date_range]

    # --- Actividad Reciente ---
    latest_emergencies = Emergencia.objects.all().order_by('-fecha_hora_alarma')[:5]
    latest_maintenances = Mantenimiento.objects.all().order_by('-fecha')[:5]
    latest_salidas = SalidaTerreno.objects.all().order_by('-fecha_hora_salida')[:5]
    
    # Combinar y ordenar actividades
    recent_activity = []
    for item in latest_emergencies:
        recent_activity.append({'type': 'Emergencia', 'obj': item, 'date': item.fecha_hora_alarma})
    for item in latest_maintenances:
        # Convertimos la fecha (date) a datetime para poder comparar
        if item.fecha:
            naive_datetime = datetime.combine(item.fecha, datetime.min.time()) # type: ignore
            date_as_datetime = timezone.make_aware(naive_datetime, timezone.get_default_timezone()) # type: ignore
            recent_activity.append({'type': 'Mantenimiento', 'obj': item, 'date': date_as_datetime})
    for item in latest_salidas:
        recent_activity.append({'type': 'Salida a Terreno', 'obj': item, 'date': item.fecha_hora_salida})

    # Ordenar por fecha (más reciente primero) y tomar los últimos 5
    recent_activity = sorted(recent_activity, key=lambda x: x['date'], reverse=True)[:5]

    # --- Datos para Gráfico de Proyectos ---
    proyectos_por_tipo = Proyecto.objects.values('tipo').annotate(count=Count('id')).order_by('-count')
    proyecto_labels = [item['tipo'] for item in proyectos_por_tipo]
    proyecto_data = [item['count'] for item in proyectos_por_tipo]

    # --- Datos para Gráfico de Inventario ---
    inventario_qs_agrupado = Inventario.objects.all()
    if not request.user.is_superuser and request.user.compania:
        inventario_qs_agrupado = inventario_qs_agrupado.filter(Q(compania=request.user.compania) | Q(compania__isnull=True))
    
    inventario_por_estado = inventario_qs_agrupado.values('estado').annotate(count=Count('id')).order_by('-count')
    inventario_labels = [item['estado'] for item in inventario_por_estado]
    inventario_data = [item['count'] for item in inventario_por_estado]

    # --- Próximos Cursos ---
    upcoming_courses = Capacitacion.objects.filter(fecha_inicio__gte=timezone.now()).order_by('fecha_inicio')[:5]
    avisos_recientes = AvisoDestinatario.objects.filter(
        usuario=request.user
    ).select_related('aviso', 'aviso__creado_por').order_by('-aviso__fecha_creacion')[:5]

    # Compañías para el filtro (solo para superuser)
    companias_para_filtro = Compania.objects.all() if request.user.is_superuser else None

    if request.headers.get('x-requested-with') == 'XMLHttpRequest':
        return JsonResponse({
            'saldo_caja_chica': float(saldo_caja_chica),
            'nombre_caja': nombre_caja,
            'caja_chica_labels': caja_chica_labels,
            'caja_chica_ingresos': caja_chica_ingresos,
            'caja_chica_egresos': caja_chica_egresos,
        })

    context = {
        'total_users': total_users,
        'total_budget': total_budget,
        'emergencies_this_month': emergencies_this_month,
        'saldo_caja_chica': saldo_caja_chica,
        'emergencia_labels': json.dumps(emergencia_labels),
        'emergencia_data': json.dumps(emergencia_data),
        'caja_chica_labels': json.dumps(caja_chica_labels),
        'caja_chica_ingresos': json.dumps(caja_chica_ingresos),
        'caja_chica_egresos': json.dumps(caja_chica_egresos),
        'proyecto_labels': json.dumps(proyecto_labels),
        'proyecto_data': json.dumps(proyecto_data),
        'inventario_labels': json.dumps(inventario_labels),
        'inventario_data': json.dumps(inventario_data),
        'recent_activity': recent_activity,
        'upcoming_courses': upcoming_courses,
        'avisos_recientes': avisos_recientes,
        'puede_ver_novedades': request.user.is_superuser or bool(request.user.rol and (request.user.rol.ver_novedades or request.user.rol.ver_avisos or request.user.rol.editar_avisos)),
        'companias_para_filtro': companias_para_filtro,
        'filtro_compania_caja': filtro_compania_caja,
        'nombre_caja': nombre_caja,
    }
    return render(request, 'usuarios/dashboard_summary.html', context)


@login_required
def estadisticas_operativas_view(request):
    """Estadísticas operativas con alcance global para superusuarios y por compañía para roles operativos."""
    rol = getattr(request.user, 'rol', None)
    puede_ver_resumen = request.user.is_superuser or bool(rol and rol.ver_resumen_general)
    puede_ver_emergencias = puede_ver_resumen or bool(rol and rol.ver_emergencias)
    puede_ver_salidas = puede_ver_resumen or bool(rol and rol.ver_salidas_terreno)
    puede_ver_rondas = puede_ver_resumen or bool(rol and (rol.ver_mantenimientos or rol.ver_inventario))
    puede_ver_mantenimientos = puede_ver_resumen or bool(rol and rol.ver_mantenimientos)
    puede_ver_inventario = puede_ver_resumen or bool(rol and rol.ver_inventario)
    puede_ver_combustible = puede_ver_resumen or request.user.is_superuser or bool(rol and rol.ver_caja_chica)
    puede_ver = request.user.is_superuser or bool(rol and rol.ver_estadisticas_operativas)
    if not puede_ver:
        messages.error(request, 'No tienes permiso para acceder a las Estadísticas Operativas.')
        return redirect('dashboard')

    ahora = timezone.localtime()
    try:
        anio = int(request.GET.get('anio', ahora.year))
        if anio < 2000 or anio > ahora.year + 1:
            raise ValueError
    except (TypeError, ValueError):
        anio = ahora.year

    companias = Compania.objects.order_by('nombre') if request.user.is_superuser else Compania.objects.none()
    compania_id = None
    if request.user.is_superuser:
        valor_compania = request.GET.get('compania', 'todas')
        compania_id = int(valor_compania) if valor_compania.isdigit() else None
        if compania_id and not companias.filter(pk=compania_id).exists():
            compania_id = None
    else:
        compania_id = request.user.compania_id

    vehiculos_estado = Vehiculo.objects.select_related('compania').order_by('compania__nombre', 'nombre')
    if compania_id:
        vehiculos_estado = vehiculos_estado.filter(compania_id=compania_id)
    elif not request.user.is_superuser:
        vehiculos_estado = vehiculos_estado.none()

    inicio = timezone.make_aware(datetime(anio, 1, 1, 0, 0, 0))
    fin = timezone.make_aware(datetime(anio + 1, 1, 1, 0, 0, 0))
    emergencias = Emergencia.objects.filter(fecha_hora_alarma__gte=inicio, fecha_hora_alarma__lt=fin) if puede_ver_emergencias else Emergencia.objects.none()
    salidas = SalidaTerreno.objects.filter(fecha_hora_salida__gte=inicio, fecha_hora_salida__lt=fin) if puede_ver_salidas else SalidaTerreno.objects.none()
    rondas = RondaVehiculo.objects.filter(fecha__gte=inicio, fecha__lt=fin) if puede_ver_rondas else RondaVehiculo.objects.none()
    mantenimientos = Mantenimiento.objects.filter(fecha__gte=inicio.date(), fecha__lt=fin.date()) if puede_ver_mantenimientos else Mantenimiento.objects.none()
    if compania_id:
        emergencias = emergencias.filter(
            Q(unidades_asistencia__unidad__compania_id=compania_id) |
            Q(unidades_asistencia__asistentes__compania_id=compania_id) |
            Q(asistentes__compania_id=compania_id) |
            Q(oficial_a_cargo__compania_id=compania_id)
        ).distinct()
        salidas = salidas.filter(
            Q(unidades__compania_id=compania_id) |
            Q(asistencias_unidades__asistentes__compania_id=compania_id) |
            Q(personal_a_cargo__compania_id=compania_id)
        ).distinct()
        rondas = rondas.filter(vehiculo__compania_id=compania_id)
        mantenimientos = mantenimientos.filter(
            Q(compania_caja_id=compania_id) | Q(responsable__compania_id=compania_id)
        ).distinct()
    elif not request.user.is_superuser:
        # Sin compañía asignada no se deben exponer datos operativos globales.
        emergencias = Emergencia.objects.none()
        salidas = SalidaTerreno.objects.none()
        rondas = RondaVehiculo.objects.none()
        mantenimientos = Mantenimiento.objects.none()

    cantidad_emergencias = emergencias.count()
    despachos = EmergenciaUnidad.objects.filter(emergencia__in=emergencias)
    if compania_id:
        despachos = despachos.filter(unidad__compania_id=compania_id)
    cantidad_despachos = despachos.count()
    tipos_emergencia = dict(Emergencia.TIPO_EMERGENCIA_CHOICES)
    tipos_emergencia.update(CatalogoAdministrable.objects.filter(categoria='tipo_emergencia').values_list('codigo', 'nombre'))
    emergencias_por_tipo = [
        {'label': tipos_emergencia.get(fila['tipo'], fila['tipo'] or 'Sin tipo'), 'value': fila['total']}
        for fila in emergencias.values('tipo').annotate(total=Count('id')).order_by('-total')
    ]

    meses = ['Ene', 'Feb', 'Mar', 'Abr', 'May', 'Jun', 'Jul', 'Ago', 'Sep', 'Oct', 'Nov', 'Dic']
    emergencias_por_mes = [0] * 12
    emergencias_por_dia_hora = [[0 for _ in range(24)] for _ in range(7)]
    from .models import RegistroOperativo

    # El heatmap representa el despacho: usa la hora registrada en la actividad
    # operativa vinculada y conserva la hora de alarma como respaldo para los
    # registros históricos que todavía no tienen una actividad asociada.
    despachos_por_emergencia = {}
    for emergencia_id, fecha, hora in RegistroOperativo.objects.filter(
        emergencia__in=emergencias,
        tipo__in=['emergencia', 'emergencia_vehicular'],
        hora_despacho__isnull=False,
    ).exclude(fecha_inicio__isnull=True).values_list(
        'emergencia_id', 'fecha_inicio', 'hora_despacho'
    ).iterator():
        if emergencia_id not in despachos_por_emergencia:
            momento = datetime.combine(fecha, hora)
            despachos_por_emergencia[emergencia_id] = timezone.make_aware(
                momento, timezone.get_current_timezone()
            )

    for emergencia_id, alarma in emergencias.values_list('id', 'fecha_hora_alarma').iterator():
        if alarma:
            fecha_alarma_local = timezone.localtime(alarma)
            emergencias_por_mes[fecha_alarma_local.month - 1] += 1
        fecha = despachos_por_emergencia.get(emergencia_id) or alarma
        if fecha:
            fecha_local = timezone.localtime(fecha)
            emergencias_por_dia_hora[fecha_local.weekday()][fecha_local.hour] += 1
    total_emergencias_heatmap = sum(sum(fila) for fila in emergencias_por_dia_hora)
    maximo_emergencias_heatmap = max(
        (max(fila) for fila in emergencias_por_dia_hora), default=0
    )

    despachos_por_carro = list(
        despachos.values('unidad__nombre', 'unidad__compania__nombre')
        .annotate(total=Count('emergencia_id', distinct=True))
        .order_by('-total', 'unidad__nombre')[:12]
    )
    salidas_detalle = SalidaTerrenoUnidad.objects.filter(salida__in=salidas)
    if compania_id:
        salidas_detalle = salidas_detalle.filter(unidad__compania_id=compania_id)
    salidas_por_carro = list(
        salidas_detalle
        .values('unidad__nombre', 'unidad__compania__nombre')
        .annotate(total=Count('salida_id', distinct=True))
        .order_by('-total', 'unidad__nombre')[:12]
    )
    km_terreno = 0
    for km_salida, km_regreso in salidas.filter(kilometraje_regreso__isnull=False).values_list('kilometraje_salida', 'kilometraje_regreso'):
        if km_regreso is not None and km_regreso >= km_salida:
            km_terreno += km_regreso - km_salida

    rondas_por_carro = list(
        rondas.values('vehiculo__nombre', 'vehiculo__compania__nombre')
        .annotate(total=Count('id'), hallazgos=Count('id', filter=~Q(tipo_hallazgo='Sin novedad')))
        .order_by('-total')[:12]
    )
    hallazgos_por_tipo = list(
        rondas.exclude(tipo_hallazgo='Sin novedad')
        .values('tipo_hallazgo').annotate(total=Count('id'))
        .order_by('-total')
    )
    mantenciones_por_vehiculo = list(
        mantenimientos.values('vehiculo').annotate(total=Count('id'), costo=Sum('costo'))
        .order_by('-costo')[:12]
    )

    # La asistencia por carro y la lista general pueden contener a la misma persona.
    # Se unen por emergencia/persona para no contarla dos veces en los KPI.
    por_carro = set()
    por_cuartel = set()
    por_compania = {}
    asistencias_por_voluntario = {}
    asistencias_en_carro = despachos.filter(asistentes__isnull=False)
    asistencias_generales = emergencias.filter(asistentes__isnull=False)
    if compania_id:
        asistencias_en_carro = asistencias_en_carro.filter(asistentes__compania_id=compania_id)
        asistencias_generales = asistencias_generales.filter(asistentes__compania_id=compania_id)
    for emergencia_id, usuario_id in asistencias_en_carro.values_list(
        'emergencia_id', 'asistentes__id'
    ).iterator():
        clave = (emergencia_id, usuario_id)
        por_carro.add(clave)
    for emergencia_id, usuario_id in asistencias_generales.values_list(
        'id', 'asistentes__id'
    ).iterator():
        por_cuartel.add((emergencia_id, usuario_id))

    asistencia_por_modalidad = [
        {'label': 'Carro', 'value': len(por_carro - por_cuartel)},
        {'label': 'Cuartel', 'value': len(por_cuartel - por_carro)},
        {'label': 'Carro y cuartel', 'value': len(por_carro & por_cuartel)},
    ]
    ids_voluntarios = {usuario_id for _, usuario_id in por_carro | por_cuartel}
    voluntarios = Usuario.objects.select_related('compania').in_bulk(ids_voluntarios)
    for _, usuario_id in por_carro | por_cuartel:
        usuario = voluntarios.get(usuario_id)
        if not usuario:
            continue
        asistencias_por_voluntario[usuario_id] = asistencias_por_voluntario.get(usuario_id, 0) + 1
    for _, usuario_id in por_carro | por_cuartel:
        usuario = voluntarios.get(usuario_id)
        nombre_compania = usuario.compania.nombre if usuario and usuario.compania_id else 'Sin compañía'
        por_compania[nombre_compania] = por_compania.get(nombre_compania, 0) + 1
    company_bars = [
        {'label': nombre, 'value': total}
        for nombre, total in sorted(por_compania.items(), key=lambda item: (-item[1], item[0]))[:12]
    ]
    top_voluntarios = [
        {'label': f"{voluntarios[pk].get_full_name()} ({voluntarios[pk].clave_radial or 'Sin clave'})", 'value': total}
        for pk, total in sorted(asistencias_por_voluntario.items(), key=lambda item: (-item[1], item[0]))[:15]
        if pk in voluntarios
    ]

    combustible_qs = CajaChica.objects.filter(
        Q(descripcion__icontains='combustible') |
        Q(descripcion__icontains='bencina') |
        Q(descripcion__icontains='diésel') |
        Q(descripcion__icontains='diesel') |
        Q(descripcion__icontains='gasolina'),
        fecha__gte=inicio,
        fecha__lt=fin,
        tipo='Egreso',
    )
    if not puede_ver_combustible:
        combustible_qs = CajaChica.objects.none()
    if compania_id:
        combustible_qs = combustible_qs.filter(compania_id=compania_id)
    gasto_combustible = combustible_qs.aggregate(total=Sum('monto'))['total'] or Decimal('0')

    # Indicadores operativos adicionales, calculados desde registros estructurados.
    from collections import Counter, defaultdict
    from statistics import median
    from .operaciones import RONDAS_CHECKLIST
    registros_ops = RegistroOperativo.objects.filter(fecha_inicio__gte=inicio.date(), fecha_inicio__lt=fin.date())
    if compania_id:
        registros_ops = registros_ops.filter(
            Q(vehiculo__compania_id=compania_id) | Q(unidades__compania_id=compania_id) |
            Q(asistentes__compania_id=compania_id) | Q(maquinista__compania_id=compania_id) |
            Q(aspirante_voluntario__compania_id=compania_id)
        ).distinct()
    elif not request.user.is_superuser:
        registros_ops = RegistroOperativo.objects.none()

    por_codigo = defaultdict(list)
    for registro in registros_ops.filter(tipo__in=['emergencia', 'emergencia_vehicular']).exclude(hora_despacho__isnull=True).exclude(hora_llegada__isnull=True).only('codigo', 'hora_despacho', 'hora_llegada'):
        inicio_min = registro.hora_despacho.hour * 60 + registro.hora_despacho.minute
        fin_min = registro.hora_llegada.hour * 60 + registro.hora_llegada.minute
        if fin_min < inicio_min:
            fin_min += 24 * 60
        por_codigo[registro.codigo or 'Sin código'].append((fin_min - inicio_min) / 60)
    codigos_label = dict(tipos_emergencia)
    duracion_mediana_familia = [
        {'label': codigos_label.get(codigo, codigo), 'value': round(float(median(horas)), 1)}
        for codigo, horas in sorted(por_codigo.items(), key=lambda pair: (-median(pair[1]), pair[0]))
    ]

    etiqueta_apoyo = dict(RegistroOperativo.APOYO_CHOICES)
    conteo_apoyos = Counter()
    for apoyos in registros_ops.values_list('instituciones_apoyo', flat=True).iterator():
        if isinstance(apoyos, list):
            for codigo in apoyos:
                conteo_apoyos[etiqueta_apoyo.get(str(codigo), str(codigo))] += 1
    apoyo_instituciones = [{'label': nombre, 'value': total} for nombre, total in conteo_apoyos.most_common()]

    conteo_salidas_tipos = Counter(registros_ops.filter(tipo__in=['servicio_especial', 'se_dirige_6_13', 'rodaje_6_13']).values_list('tipo', flat=True))
    etiquetas_tipo_op = dict(RegistroOperativo.TIPO_CHOICES)
    servicios_y_613 = [{'label': etiquetas_tipo_op.get(tipo, tipo), 'value': total} for tipo, total in conteo_salidas_tipos.most_common()]

    registros_novedad = registros_ops.exclude(novedades_unidad='').exclude(novedades_unidad__isnull=True).exclude(novedades_unidad__iregex=r'^\s*sin novedad\s*\.?\s*$')
    novedades_carro_counter = Counter()
    novedades_tipo_counter = Counter()
    grupos_novedad = {
        'ERA / cilindros': ('era', 'cilindro', 'respiración', 'respiracion'),
        'Combustible': ('combustible', 'bencina', 'diésel', 'diesel', 'estanque'),
        'Mangueras / material': ('manguera', 'pitón', 'piton', 'material'),
        'Mecánica / carrocería': ('mecán', 'mecan', 'carrocer', 'motor', 'freno'),
        'Luces / balizas': ('luz', 'luces', 'baliza', 'foco'),
        'Equipo sonoro / sirena': ('sirena', 'bocina', 'sonoro'),
        'Radio / comunicaciones': ('radio', 'comunicación', 'comunicacion'),
    }
    for registro in registros_novedad.prefetch_related('unidades').only('id', 'vehiculo_id', 'novedades_unidad'):
        texto_novedad = (registro.novedades_unidad or '').casefold()
        categorias_encontradas = [
            categoria for categoria, palabras in grupos_novedad.items()
            if any(palabra in texto_novedad for palabra in palabras)
        ] or ['Otras']
        for categoria in categorias_encontradas:
            novedades_tipo_counter[categoria] += 1
        unidades_reg = list(registro.unidades.all())
        if not unidades_reg and registro.vehiculo_id:
            unidades_reg = [registro.vehiculo]
        for unidad in unidades_reg:
            novedades_carro_counter[unidad.nombre] += 1
    novedades_por_carro = [{'label': nombre, 'value': total} for nombre, total in novedades_carro_counter.most_common()]
    novedades_por_tipo = [{'label': nombre, 'value': total} for nombre, total in novedades_tipo_counter.most_common()]

    maquinistas_mas_salidas = list(
        registros_ops.filter(tipo__in=['emergencia', 'emergencia_vehicular'], maquinista__isnull=False)
        .values('maquinista__nombre', 'maquinista__apellido', 'maquinista__clave_radial')
        .annotate(total=Count('id')).order_by('-total', 'maquinista__apellido')[:10]
    )
    top_maquinistas = [
        {'label': f"{item['maquinista__nombre']} {item['maquinista__apellido']} ({item['maquinista__clave_radial'] or 'Sin clave'})", 'value': item['total']}
        for item in maquinistas_mas_salidas
    ]
    km_se_dirige_613 = sum(
        max(0, km_vuelta - km_salida)
        for km_salida, km_vuelta in registros_ops.filter(tipo__in=['se_dirige_6_13', 'rodaje_6_13'], kilometraje_llegada__isnull=False)
        .values_list('kilometraje_despacho', 'kilometraje_llegada') if km_salida is not None
    )
    km_emergencias_por_carro_counter = Counter()
    km_emergencias_total = 0
    for nombre_carro, km_sale, km_llega in registros_ops.filter(
        tipo__in=['emergencia', 'emergencia_vehicular'], vehiculo__isnull=False,
        kilometraje_despacho__isnull=False, kilometraje_llegada__isnull=False,
    ).values_list('vehiculo__nombre', 'kilometraje_despacho', 'kilometraje_llegada'):
        if km_llega >= km_sale:
            diferencia_km = km_llega - km_sale
            km_emergencias_total += diferencia_km
            km_emergencias_por_carro_counter[nombre_carro] += diferencia_km
    km_emergencias_por_carro = [{'label': carro, 'value': total} for carro, total in km_emergencias_por_carro_counter.most_common()]

    practicas_por_aspirante = defaultdict(float)
    for registro in registros_ops.filter(tipo='practica_maquinista').select_related('aspirante_voluntario'):
        horas = registro.horas_practica
        if horas is not None:
            nombre = registro.aspirante_voluntario.nombre_operativo if registro.aspirante_voluntario_id else (registro.aspirante_nombre or 'Sin aspirante')
            practicas_por_aspirante[nombre] += horas
    horas_practica_aspirantes = [
        {'label': nombre, 'value': round(horas, 1)}
        for nombre, horas in sorted(practicas_por_aspirante.items(), key=lambda pair: (-pair[1], pair[0]))[:15]
    ]

    combustible_ops = registros_ops.filter(tipo='combustible_6_14', monto_combustible__isnull=False)
    combustible_por_carro = list(combustible_ops.values('vehiculo__nombre').annotate(total=Sum('monto_combustible')).order_by('-total'))
    combustible_por_mes_ops = [0] * 12
    combustible_mes_carro = defaultdict(Decimal)
    for fecha, monto, nombre_carro in combustible_ops.values_list('fecha_inicio', 'monto_combustible', 'vehiculo__nombre'):
        combustible_por_mes_ops[fecha.month - 1] += float(monto or 0)
        combustible_mes_carro[fecha.month - 1] += monto or Decimal('0')

    checklist_labels = {item_id: label for item_id, label, _opciones in RONDAS_CHECKLIST}
    fallas_checklist = Counter()
    for checklist in registros_ops.filter(tipo='ronda_maquinistas').values_list('checklist', flat=True).iterator():
        if not isinstance(checklist, list):
            continue
        for item in checklist:
            if not isinstance(item, dict):
                continue
            respuesta = str(item.get('respuesta') or item.get('estado') or '').strip().casefold()
            detalle = str(item.get('observacion') or '').strip()
            if respuesta in {'no', 'en mal estado', 'bajo aceite motor', 'bajo refrigerante'} or detalle:
                etiqueta = checklist_labels.get(item.get('id'), item.get('id') or 'Otro')
                fallas_checklist[etiqueta] += 1
    fallas_por_item = [{'label': label, 'value': total} for label, total in fallas_checklist.most_common()]

    def agregar_porcentaje(items):
        maximo = max((item['value'] for item in items), default=0)
        return [
            {**item, 'porcentaje': round(item['value'] * 100 / maximo, 1) if maximo else 0}
            for item in items
        ]

    def normalizar_barras(items, etiqueta, valor):
        base = [
            {'label': f"{item.get(etiqueta) or 'Sin dato'}" + (f" · {item['unidad__compania__nombre']}" if item.get('unidad__compania__nombre') else ''), 'value': item.get(valor) or 0}
            for item in items
        ]
        return agregar_porcentaje(base)

    anios = range(max(2000, ahora.year - 9), ahora.year + 2)
    if compania_id:
        nombre_compania_metricas = Compania.objects.filter(pk=compania_id).values_list('nombre', flat=True).first() or 'Compañía'
    else:
        nombre_compania_metricas = 'Todas las compañías' if request.user.is_superuser else 'Sin compañía'
    contexto = {
        'anio': anio,
        'vehiculos_estado': vehiculos_estado,
        'anios': anios,
        'companias': companias,
        'compania_id': compania_id,
        'es_admin_metricas': request.user.is_superuser,
        'puede_ver_emergencias': puede_ver_emergencias,
        'puede_ver_salidas': puede_ver_salidas,
        'puede_ver_estado_carros': puede_ver,
        'puede_ver_rondas': puede_ver_rondas,
        'puede_ver_inventario': puede_ver_inventario,
        'puede_ver_mantenimientos': puede_ver_mantenimientos,
        'puede_ver_combustible': puede_ver_combustible,
        'nombre_compania_metricas': nombre_compania_metricas,
        'cantidad_emergencias': cantidad_emergencias,
        'cantidad_despachos': cantidad_despachos,
        'voluntarios_distintos': len(asistencias_por_voluntario),
        'total_salidas': salidas.count(),
        'km_terreno': km_terreno,
        'gasto_combustible': gasto_combustible,
        'meses': meses,
        'emergencias_por_mes': agregar_porcentaje([{'label': label, 'value': value} for label, value in zip(meses, emergencias_por_mes)]),
        'emergencias_por_dia_hora': [
            {'label': dia, 'horas': [
                {
                    'hora': hora,
                    'value': total,
                    'nivel': min(5, (total * 5 + maximo_emergencias_heatmap - 1) // maximo_emergencias_heatmap)
                    if total and maximo_emergencias_heatmap else 0,
                }
                for hora, total in enumerate(fila)
            ]}
            for dia, fila in zip(['Lun', 'Mar', 'Mié', 'Jue', 'Vie', 'Sáb', 'Dom'], emergencias_por_dia_hora)
        ],
        'total_emergencias_heatmap': total_emergencias_heatmap,
        'emergencias_por_tipo': agregar_porcentaje(emergencias_por_tipo),
        'despachos_por_carro': normalizar_barras(despachos_por_carro, 'unidad__nombre', 'total'),
        'salidas_por_carro': normalizar_barras(salidas_por_carro, 'unidad__nombre', 'total'),
        'rondas_por_carro': agregar_porcentaje([
            {'label': f"{item['vehiculo__nombre']} · {item['vehiculo__compania__nombre']}", 'value': item['total'], 'hallazgos': item['hallazgos']}
            for item in rondas_por_carro
        ]),
        'hallazgos_por_tipo': agregar_porcentaje([
            {'label': item['tipo_hallazgo'], 'value': item['total']} for item in hallazgos_por_tipo
        ]),
        'asistencia_por_compania': agregar_porcentaje([{'label': item['label'], 'value': item['value']} for item in company_bars]),
        'asistencia_por_modalidad': agregar_porcentaje(asistencia_por_modalidad),
        'top_voluntarios': agregar_porcentaje(top_voluntarios),
        'mantenciones_por_vehiculo': agregar_porcentaje([
            {'label': item['vehiculo'], 'value': float(item['costo'] or 0)} for item in mantenciones_por_vehiculo
        ]),
        'hay_datos_combustible': combustible_qs.exists(),
        'duracion_mediana_familia': agregar_porcentaje(duracion_mediana_familia),
        'apoyo_instituciones': agregar_porcentaje(apoyo_instituciones),
        'servicios_y_613': agregar_porcentaje(servicios_y_613),
        'novedades_por_carro': agregar_porcentaje(novedades_por_carro),
        'novedades_por_tipo': agregar_porcentaje(novedades_por_tipo),
        'top_maquinistas': agregar_porcentaje(top_maquinistas),
        'km_se_dirige_613': km_se_dirige_613,
        'km_emergencias_total': km_emergencias_total,
        'km_emergencias_por_carro': agregar_porcentaje(km_emergencias_por_carro),
        'horas_practica_aspirantes': agregar_porcentaje(horas_practica_aspirantes),
        'combustible_por_carro': agregar_porcentaje([{'label': fila['vehiculo__nombre'] or 'Sin carro', 'value': float(fila['total'] or 0)} for fila in combustible_por_carro]),
        'combustible_por_mes_operativo': agregar_porcentaje([{'label': mes, 'value': total} for mes, total in zip(meses, combustible_por_mes_ops)]),
        'fallas_por_item': agregar_porcentaje(fallas_por_item),
        'registros_ops_count': registros_ops.count(),
    }
    return render(request, 'usuarios/estadisticas_operativas.html', contexto)

@login_required
def exportar_estadisticas_operativas_excel(request):
    from collections import Counter, defaultdict
    from statistics import median
    from .models import RegistroOperativo
    rol = getattr(request.user, 'rol', None)
    if not (request.user.is_superuser or bool(rol and rol.ver_estadisticas_operativas)):
        messages.error(request, 'No tienes permiso para exportar estas estadísticas.')
        return redirect('dashboard')

    ahora = timezone.localtime()
    try:
        anio = int(request.GET.get('anio', ahora.year))
        if anio < 2000 or anio > ahora.year + 1:
            raise ValueError
    except (TypeError, ValueError):
        anio = ahora.year
    compania_id = None
    if request.user.is_superuser:
        raw_compania = request.GET.get('compania', '')
        compania_id = int(raw_compania) if raw_compania.isdigit() else None
        if compania_id and not Compania.objects.filter(pk=compania_id).exists():
            compania_id = None
    else:
        compania_id = request.user.compania_id

    puede_resumen = request.user.is_superuser or bool(rol and rol.ver_resumen_general)
    puede_emergencias = puede_resumen or bool(rol and rol.ver_emergencias)
    puede_salidas = puede_resumen or bool(rol and rol.ver_salidas_terreno)
    puede_rondas = puede_resumen or bool(rol and (rol.ver_mantenimientos or rol.ver_inventario))
    puede_mantenciones = puede_resumen or bool(rol and rol.ver_mantenimientos)
    puede_combustible = puede_resumen or request.user.is_superuser or bool(rol and rol.ver_caja_chica)
    desde = datetime(anio, 1, 1)
    hasta = datetime(anio + 1, 1, 1)
    tz = timezone.get_current_timezone()
    desde_dt = timezone.make_aware(desde, tz)
    hasta_dt = timezone.make_aware(hasta, tz)
    emergencias = Emergencia.objects.filter(fecha_hora_alarma__gte=desde_dt, fecha_hora_alarma__lt=hasta_dt) if puede_emergencias else Emergencia.objects.none()
    salidas = SalidaTerreno.objects.filter(fecha_hora_salida__gte=desde_dt, fecha_hora_salida__lt=hasta_dt) if puede_salidas else SalidaTerreno.objects.none()
    rondas = RondaVehiculo.objects.filter(fecha__gte=desde_dt, fecha__lt=hasta_dt) if puede_rondas else RondaVehiculo.objects.none()
    mantenimientos = Mantenimiento.objects.filter(fecha__gte=desde.date(), fecha__lt=hasta.date()) if puede_mantenciones else Mantenimiento.objects.none()
    if compania_id:
        emergencias = emergencias.filter(Q(unidades_asistencia__unidad__compania_id=compania_id) | Q(unidades_asistencia__asistentes__compania_id=compania_id) | Q(asistentes__compania_id=compania_id) | Q(oficial_a_cargo__compania_id=compania_id)).distinct()
        salidas = salidas.filter(Q(unidades__compania_id=compania_id) | Q(asistencias_unidades__asistentes__compania_id=compania_id) | Q(personal_a_cargo__compania_id=compania_id)).distinct()
        rondas = rondas.filter(vehiculo__compania_id=compania_id)
        mantenimientos = mantenimientos.filter(Q(compania_caja_id=compania_id) | Q(responsable__compania_id=compania_id)).distinct()
    elif not request.user.is_superuser:
        emergencias, salidas, rondas, mantenimientos = Emergencia.objects.none(), SalidaTerreno.objects.none(), RondaVehiculo.objects.none(), Mantenimiento.objects.none()

    wb = openpyxl.Workbook()
    resumen = wb.active
    resumen.title = 'Resumen anual'
    resumen.append(['Indicador', 'Resultado'])
    resumen.append(['Año', anio])
    compania_nombre = Compania.objects.filter(pk=compania_id).values_list('nombre', flat=True).first() if compania_id else 'Todas las compañías'
    resumen.append(['Compañía', compania_nombre])
    resumen.append(['Generado', timezone.localtime().strftime('%d/%m/%Y %H:%M')])
    dispatches = EmergenciaUnidad.objects.filter(emergencia__in=emergencias)
    if compania_id:
        dispatches = dispatches.filter(unidad__compania_id=compania_id)
    participantes = set()
    asistentes_resumen = emergencias
    asistentes_despachos = dispatches
    if compania_id:
        asistentes_resumen = asistentes_resumen.filter(asistentes__compania_id=compania_id)
        asistentes_despachos = asistentes_despachos.filter(asistentes__compania_id=compania_id)
    for pk in asistentes_resumen.values_list('asistentes__id', flat=True).distinct():
        if pk:
            participantes.add(pk)
    for pk in asistentes_despachos.values_list('asistentes__id', flat=True).distinct():
        if pk:
            participantes.add(pk)
    resumen.append(['Emergencias', emergencias.count()])
    resumen.append(['Despachos de carros', dispatches.count()])
    resumen.append(['Voluntarios distintos participantes', len(participantes)])
    resumen.append(['Salidas a terreno', salidas.count()])
    km_salidas = sum(max(0, regreso - salida) for salida, regreso in salidas.filter(kilometraje_regreso__isnull=False).values_list('kilometraje_salida', 'kilometraje_regreso'))
    resumen.append(['Kilómetros en salidas a terreno', km_salidas])
    resumen.append(['Rondas de vehículos', rondas.count()])
    resumen.append(['Mantenimientos', mantenimientos.count()])
    resumen.append(['Costo de mantenimientos', float(mantenimientos.aggregate(total=Sum('costo'))['total'] or 0)])
    if puede_combustible:
        caja_combustible = CajaChica.objects.filter(
            Q(descripcion__icontains='combustible') | Q(descripcion__icontains='bencina') |
            Q(descripcion__icontains='diésel') | Q(descripcion__icontains='diesel') |
            Q(descripcion__icontains='gasolina'), fecha__gte=desde_dt, fecha__lt=hasta_dt, tipo='Egreso',
        )
        if compania_id:
            caja_combustible = caja_combustible.filter(compania_id=compania_id)
        resumen.append(['Egresos de combustible en Caja (estimado)', float(caja_combustible.aggregate(total=Sum('monto'))['total'] or 0)])

    def crear_hoja(titulo, encabezados, filas):
        hoja = wb.create_sheet(titulo[:31])
        hoja.append(encabezados)
        for fila in filas:
            hoja.append(list(fila))
        hoja.freeze_panes = 'A2'
        hoja.sheet_view.showGridLines = False
        if hoja.max_row > 1:
            hoja.auto_filter.ref = hoja.dimensions
        for columna in hoja.columns:
            ancho = min(48, max(12, max(len(str(celda.value or '')) for celda in list(columna)[:250]) + 2))
            hoja.column_dimensions[columna[0].column_letter].width = ancho
        hoja.row_dimensions[1].height = 30
        for celda in hoja[1]:
            celda.font = openpyxl.styles.Font(bold=True, color='FFFFFF')
            celda.fill = openpyxl.styles.PatternFill('solid', fgColor='DC3545')
            celda.alignment = openpyxl.styles.Alignment(vertical='center', wrap_text=True)
        for fila in hoja.iter_rows(min_row=2):
            for celda in fila:
                celda.alignment = openpyxl.styles.Alignment(vertical='top', wrap_text=True)
                if isinstance(celda.value, (int, float)):
                    celda.number_format = '#,##0.##;[Red]-#,##0.##;–'
        for indice in range(3, hoja.max_row + 1, 2):
            for celda in hoja[indice]:
                celda.fill = openpyxl.styles.PatternFill('solid', fgColor='F4F6F8')
        hoja.sheet_properties.pageSetUpPr.fitToPage = True
        hoja.page_setup.fitToWidth = 1
        hoja.page_setup.fitToHeight = 0
        hoja.page_setup.orientation = 'landscape'
        return hoja

    totales_emergencias_mes = {
        fila['fecha_hora_alarma__month']: fila['total']
        for fila in emergencias.exclude(fecha_hora_alarma__isnull=True)
        .values('fecha_hora_alarma__month').annotate(total=Count('pk'))
    }
    crear_hoja('Emergencias por mes', ['Mes', 'Emergencias'], [
        (['Ene','Feb','Mar','Abr','May','Jun','Jul','Ago','Sep','Oct','Nov','Dic'][mes - 1], totales_emergencias_mes.get(mes, 0)) for mes in range(1, 13)
    ])
    nombres_tipos_emergencia = dict(Emergencia.TIPO_EMERGENCIA_CHOICES)
    nombres_tipos_emergencia.update(CatalogoAdministrable.objects.filter(categoria='tipo_emergencia').values_list('codigo', 'nombre'))
    crear_hoja('Emergencias por tipo', ['Tipo / clave', 'Cantidad'], [(nombres_tipos_emergencia.get(tipo, tipo), total) for tipo, total in emergencias.values('tipo').annotate(total=Count('pk')).order_by('-total').values_list('tipo', 'total')])
    crear_hoja('Despachos por carro', ['Carro', 'Compañía', 'Emergencias despachadas'], dispatches.values('unidad__nombre', 'unidad__compania__nombre').annotate(total=Count('emergencia_id', distinct=True)).order_by('-total').values_list('unidad__nombre', 'unidad__compania__nombre', 'total'))
    if puede_salidas:
        crear_hoja('Salidas por carro', ['Carro', 'Compañía', 'Salidas'], SalidaTerrenoUnidad.objects.filter(salida__in=salidas).values('unidad__nombre', 'unidad__compania__nombre').annotate(total=Count('salida_id', distinct=True)).order_by('-total').values_list('unidad__nombre', 'unidad__compania__nombre', 'total'))
    if puede_rondas:
        crear_hoja('Rondas por carro', ['Carro', 'Rondas', 'Con hallazgos'], rondas.values('vehiculo__nombre').annotate(total=Count('id'), hallazgos=Count('id', filter=~Q(tipo_hallazgo='Sin novedad'))).order_by('-total').values_list('vehiculo__nombre', 'total', 'hallazgos'))
        crear_hoja('Hallazgos de rondas', ['Tipo de hallazgo', 'Cantidad'], rondas.exclude(tipo_hallazgo='Sin novedad').values('tipo_hallazgo').annotate(total=Count('id')).order_by('-total').values_list('tipo_hallazgo', 'total'))
    if puede_mantenciones:
        crear_hoja('Mantenimiento por vehículo', ['Vehículo', 'Mantenciones', 'Costo'], mantenimientos.values('vehiculo').annotate(total=Count('id'), costo=Sum('costo')).order_by('-costo').values_list('vehiculo', 'total', 'costo'))

    if puede_emergencias:
        dias = ['Lunes', 'Martes', 'Miércoles', 'Jueves', 'Viernes', 'Sábado', 'Domingo']
        # Match the dashboard: prefer the linked operational dispatch time;
        # historical emergencies without one fall back to their alarm time.
        despachos_registrados = {}
        for emergencia_id, fecha, hora in RegistroOperativo.objects.filter(
            emergencia__in=emergencias,
            tipo__in=['emergencia', 'emergencia_vehicular'],
            hora_despacho__isnull=False,
        ).exclude(fecha_inicio__isnull=True).values_list('emergencia_id', 'fecha_inicio', 'hora_despacho').iterator():
            if emergencia_id not in despachos_registrados:
                despachos_registrados[emergencia_id] = timezone.make_aware(
                    datetime.combine(fecha, hora), timezone.get_current_timezone()
                )
        hora_semana = [[0 for _ in range(24)] for _ in range(7)]
        for emergencia_id, alarma in emergencias.values_list('id', 'fecha_hora_alarma').iterator():
            fecha_despacho = despachos_registrados.get(emergencia_id) or alarma
            if fecha_despacho:
                fecha_local = timezone.localtime(fecha_despacho)
                hora_semana[fecha_local.weekday()][fecha_local.hour] += 1
        hoja_horas = crear_hoja('Día y hora de despacho', ['Día'] + [f'{h:02d}:00' for h in range(24)], [(dias[dia], *hora_semana[dia]) for dia in range(7)])
        from openpyxl.formatting.rule import ColorScaleRule
        hoja_horas.conditional_formatting.add(
            f'B2:Y{hoja_horas.max_row}',
            ColorScaleRule(start_type='min', start_color='FFF2F2', mid_type='percentile', mid_value=50, mid_color='F4A6AE', end_type='max', end_color='DC3545')
        )

        asistencia_carro = set()
        asistencia_cuartel = set()
        consulta_carro = dispatches.filter(asistentes__isnull=False)
        consulta_cuartel = emergencias.filter(asistentes__isnull=False)
        if compania_id:
            consulta_carro = consulta_carro.filter(asistentes__compania_id=compania_id)
            consulta_cuartel = consulta_cuartel.filter(asistentes__compania_id=compania_id)
        asistencia_carro.update(consulta_carro.values_list('emergencia_id', 'asistentes__id').distinct())
        asistencia_cuartel.update(consulta_cuartel.values_list('id', 'asistentes__id').distinct())
        conteo_modalidad = [
            ('Carro', len(asistencia_carro - asistencia_cuartel)),
            ('Cuartel', len(asistencia_cuartel - asistencia_carro)),
            ('Carro y cuartel', len(asistencia_carro & asistencia_cuartel)),
        ]
        crear_hoja('Asistencia por modalidad', ['Modalidad', 'Participaciones'], conteo_modalidad)
        asistencias_voluntario = Counter(usuario_id for _, usuario_id in asistencia_carro | asistencia_cuartel if usuario_id)
        usuarios_asistencias = Usuario.objects.in_bulk(asistencias_voluntario)
        crear_hoja('Top voluntarios', ['Voluntario', 'Participaciones'], [
            (f"{usuarios_asistencias[pk].nombre_operativo} ({usuarios_asistencias[pk].clave_radial or 'Sin clave'})", total)
            for pk, total in asistencias_voluntario.most_common(15) if pk in usuarios_asistencias
        ])
        por_compania_asistencia = Counter()
        for usuario_id in asistencias_voluntario:
            voluntario = usuarios_asistencias.get(usuario_id)
            if voluntario:
                if compania_id and voluntario.compania_id != compania_id:
                    continue
                por_compania_asistencia[voluntario.compania.nombre if voluntario.compania_id else 'Sin compañía'] += asistencias_voluntario[usuario_id]
        crear_hoja('Asistencia por compañía', ['Compañía actual', 'Participaciones'], por_compania_asistencia.most_common())

    operaciones = RegistroOperativo.objects.filter(fecha_inicio__gte=desde.date(), fecha_inicio__lt=hasta.date())
    if compania_id:
        operaciones = operaciones.filter(Q(vehiculo__compania_id=compania_id) | Q(unidades__compania_id=compania_id) | Q(asistentes__compania_id=compania_id) | Q(maquinista__compania_id=compania_id) | Q(aspirante_voluntario__compania_id=compania_id)).distinct()
    elif not request.user.is_superuser:
        operaciones = RegistroOperativo.objects.none()

    if puede_emergencias:
        by_code_hours = defaultdict(list)
        for registro in operaciones.filter(tipo__in=['emergencia','emergencia_vehicular']).exclude(hora_despacho__isnull=True).exclude(hora_llegada__isnull=True).only('codigo','hora_despacho','hora_llegada'):
            salida_min = registro.hora_despacho.hour * 60 + registro.hora_despacho.minute
            llegada_min = registro.hora_llegada.hour * 60 + registro.hora_llegada.minute
            if llegada_min < salida_min:
                llegada_min += 24 * 60
            by_code_hours[registro.codigo or 'Sin código'].append((llegada_min-salida_min)/60)
        crear_hoja('Duración mediana por clave', ['Clave', 'Mediana (horas)'], [(codigo, round(float(median(valores)),1)) for codigo, valores in sorted(by_code_hours.items())])
        km_unidad = Counter()
        km_emergencia = 0
        for carro, km_sale, km_vuelve in operaciones.filter(tipo__in=['emergencia','emergencia_vehicular'], vehiculo__isnull=False, kilometraje_despacho__isnull=False, kilometraje_llegada__isnull=False).values_list('vehiculo__nombre','kilometraje_despacho','kilometraje_llegada'):
            if km_vuelve >= km_sale:
                km = km_vuelve - km_sale
                km_emergencia += km
                km_unidad[carro] += km
        crear_hoja('Km emergencia por carro', ['Carro principal', 'Km registrados'], km_unidad.most_common())
        resumen.append(['Km en emergencias con odómetros completos', km_emergencia])

    if puede_emergencias or puede_salidas:
        conteo_apoyo = Counter()
        for values in operaciones.values_list('instituciones_apoyo', flat=True).iterator():
            if isinstance(values, list):
                conteo_apoyo.update(str(value) for value in values)
        etiquetas_apoyo = dict(RegistroOperativo.APOYO_CHOICES)
        crear_hoja('Apoyo institucional', ['Institución', 'Registros'], [(etiquetas_apoyo.get(codigo, codigo), total) for codigo, total in conteo_apoyo.most_common()])
        etiquetas_operativas = dict(RegistroOperativo.TIPO_CHOICES)
        crear_hoja('Servicios y 6-13', ['Tipo de registro', 'Cantidad'], [(etiquetas_operativas.get(tipo, tipo), total) for tipo, total in operaciones.filter(tipo__in=['servicio_especial','se_dirige_6_13','rodaje_6_13']).values('tipo').annotate(total=Count('id')).order_by('-total').values_list('tipo','total')])
        novedad_por_unidad = Counter()
        registros_con_novedad = operaciones.exclude(novedades_unidad='').exclude(novedades_unidad__isnull=True).exclude(novedades_unidad__iregex=r'^\s*sin novedad\s*\.?\s*$').prefetch_related('unidades').select_related('vehiculo')
        for registro in registros_con_novedad:
            unidades_registro = list(registro.unidades.all()) or ([registro.vehiculo] if registro.vehiculo_id else [])
            for unidad in unidades_registro:
                novedad_por_unidad[unidad.nombre] += 1
        crear_hoja('Novedades por carro', ['Carro', 'Registros con novedad'], novedad_por_unidad.most_common())
        grupos = {
            'ERA / cilindros': ('era','cilindro','respiración','respiracion'), 'Combustible': ('combustible','bencina','diésel','diesel','estanque'),
            'Mangueras / material': ('manguera','pitón','piton','material'), 'Mecánica / carrocería': ('mecán','mecan','carrocer','motor','freno'),
            'Luces / balizas': ('luz','luces','baliza','foco'), 'Equipo sonoro / sirena': ('sirena','bocina','sonoro'), 'Radio / comunicaciones': ('radio','comunicación','comunicacion'),
        }
        novedad_tipos = Counter()
        for texto in operaciones.exclude(novedades_unidad='').exclude(novedades_unidad__isnull=True).exclude(novedades_unidad__iregex=r'^\s*sin novedad\s*\.?\s*$').values_list('novedades_unidad', flat=True):
            lower = texto.casefold()
            encontrados = [label for label, palabras in grupos.items() if any(palabra in lower for palabra in palabras)] or ['Otras']
            novedad_tipos.update(encontrados)
        crear_hoja('Novedades por tipo', ['Tipo (clasificación por texto)', 'Registros'], novedad_tipos.most_common())
        by_driver = operaciones.filter(tipo__in=['emergencia','emergencia_vehicular'], maquinista__isnull=False).values('maquinista__nombre','maquinista__apellido','maquinista__clave_radial').annotate(total=Count('id')).order_by('-total')[:10]
        crear_hoja('Maquinistas con más salidas', ['Maquinista', 'Salidas'], [(f"{v['maquinista__nombre']} {v['maquinista__apellido']} ({v['maquinista__clave_radial'] or 'Sin clave'})", v['total']) for v in by_driver])
        practicas = []
        for registro in operaciones.filter(tipo='practica_maquinista').select_related('aspirante_voluntario'):
            if registro.horas_practica is not None:
                practicas.append((registro.aspirante_voluntario.nombre_operativo if registro.aspirante_voluntario_id else registro.aspirante_nombre or 'Sin aspirante', round(registro.horas_practica,1), registro.fecha_inicio))
        crear_hoja('Prácticas maquinista', ['Aspirante', 'Horas', 'Fecha'], practicas)
        from .operaciones import RONDAS_CHECKLIST
        etiquetas = {item_id: label for item_id, label, _ in RONDAS_CHECKLIST}
        fallas_checklist = Counter()
        for checklist in operaciones.filter(tipo='ronda_maquinistas').values_list('checklist', flat=True).iterator():
            if isinstance(checklist, list):
                for item in checklist:
                    if isinstance(item, dict) and (str(item.get('respuesta') or '').strip().casefold() in {'no','en mal estado','bajo aceite motor','bajo refrigerante'} or item.get('observacion')):
                        fallas_checklist[etiquetas.get(item.get('id'), item.get('id') or 'Otro')] += 1
        crear_hoja('Ítems de ronda con falla', ['Ítem', 'Veces marcado'], fallas_checklist.most_common())
        resumen.append(['Kilómetros en movimientos 6-13', sum(max(0, back - out) for out, back in operaciones.filter(tipo__in=['se_dirige_6_13','rodaje_6_13'], kilometraje_llegada__isnull=False).values_list('kilometraje_despacho','kilometraje_llegada') if out is not None)])
    if puede_combustible:
        combustible_ops = operaciones.filter(tipo='combustible_6_14', monto_combustible__isnull=False)
        crear_hoja('Combustible por carro', ['Carro', 'Monto CLP'], combustible_ops.values('vehiculo__nombre').annotate(total=Sum('monto_combustible')).order_by('-total').values_list('vehiculo__nombre','total'))
        crear_hoja('Combustible por mes', ['Mes', 'Monto CLP'], [(mes, combustible_ops.filter(fecha_inicio__month=i).aggregate(total=Sum('monto_combustible'))['total'] or 0) for i, mes in enumerate(['Ene','Feb','Mar','Abr','May','Jun','Jul','Ago','Sep','Oct','Nov','Dic'],1)])

    for hoja in wb.worksheets:
        hoja.freeze_panes = 'A2'
        hoja.sheet_view.showGridLines = False
        if hoja.max_row > 1:
            hoja.auto_filter.ref = hoja.dimensions
        for celda in hoja[1]:
            celda.font = openpyxl.styles.Font(bold=True, color='FFFFFF')
            celda.fill = openpyxl.styles.PatternFill('solid', fgColor='DC3545')
            celda.alignment = openpyxl.styles.Alignment(vertical='center', wrap_text=True)
        hoja.row_dimensions[1].height = 30
        for fila in hoja.iter_rows(min_row=2):
            for celda in fila:
                celda.alignment = openpyxl.styles.Alignment(vertical='top', wrap_text=True)
                if isinstance(celda.value, (int, float)):
                    celda.number_format = '#,##0.##;[Red]-#,##0.##;–'
        for indice in range(3, hoja.max_row + 1, 2):
            for celda in hoja[indice]:
                celda.fill = openpyxl.styles.PatternFill('solid', fgColor='F4F6F8')
        hoja.sheet_properties.pageSetUpPr.fitToPage = True
        hoja.page_setup.fitToWidth = 1
        hoja.page_setup.fitToHeight = 0
        hoja.page_setup.orientation = 'landscape'
    from openpyxl.chart import BarChart, Reference
    from openpyxl.chart.label import DataLabelList
    configuracion_graficos = (
        ('Emergencias por mes', 'Emergencias por mes', 'A1', 'col', 12),
        ('Emergencias por tipo', 'Emergencias por tipo (Top 10)', 'A29', 'bar', 10),
        ('Despachos por carro', 'Emergencias despachadas por carro (Top 10)', 'A57', 'bar', 10),
        ('Top voluntarios', 'Participaciones por voluntario (Top 15)', 'A85', 'bar', 15),
    )
    graficos = []
    for nombre_hoja, titulo, celda, tipo, max_elementos in configuracion_graficos:
        if nombre_hoja not in wb.sheetnames:
            continue
        origen = wb[nombre_hoja]
        if origen.max_row < 2:
            continue
        grafico = BarChart()
        grafico.type = tipo
        grafico.style = 10
        grafico.title = titulo
        grafico.height = 13
        grafico.width = 22
        ultima_fila = min(origen.max_row, max_elementos + 1)
        serie = Reference(origen, min_col=origen.max_column, min_row=1, max_row=ultima_fila)
        categorias = Reference(origen, min_col=1, min_row=2, max_row=ultima_fila)
        grafico.add_data(serie, titles_from_data=True)
        grafico.set_categories(categorias)
        grafico.legend = None
        grafico.varyColors = False
        grafico.x_axis.tickLblPos = 'nextTo'
        grafico.y_axis.tickLblPos = 'nextTo'
        if tipo == 'bar':
            grafico.x_axis.title = 'Cantidad'
            grafico.y_axis.scaling.orientation = 'maxMin'
            grafico.x_axis.majorGridlines = None
        else:
            grafico.x_axis.title = 'Mes'
            grafico.y_axis.title = 'Emergencias'
            grafico.y_axis.majorGridlines = None
        grafico.dLbls = DataLabelList()
        grafico.dLbls.showVal = True
        grafico.dLbls.dLblPos = 'outEnd'
        for serie_grafico in grafico.series:
            serie_grafico.graphicalProperties.solidFill = 'DC3545'
            serie_grafico.graphicalProperties.line.solidFill = 'DC3545'
        graficos.append((celda, grafico))
    if graficos:
        hoja_graficos = wb.create_sheet('Gráficos')
        hoja_graficos.sheet_view.showGridLines = False
        hoja_graficos.sheet_view.zoomScale = 80
        for celda, grafico in graficos:
            hoja_graficos.add_chart(grafico, celda)
    resumen.sheet_view.showGridLines = False
    resumen.column_dimensions['A'].width = 42
    resumen.column_dimensions['B'].width = 34
    for celda in resumen[1]:
        celda.font = openpyxl.styles.Font(bold=True, color='FFFFFF')
        celda.fill = openpyxl.styles.PatternFill('solid', fgColor='DC3545')
        celda.alignment = openpyxl.styles.Alignment(vertical='center', wrap_text=True)
    resumen.freeze_panes = 'A2'
    salida = BytesIO()
    wb.save(salida)
    salida.seek(0)
    response = HttpResponse(salida.getvalue(), content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    response['Content-Disposition'] = f'attachment; filename="estadisticas_operativas_{anio}.xlsx"'
    return response


def _companias_y_consultas_reporte(request):
    compania_id = None
    compania = None
    raw_compania = (request.GET.get('compania') or '').strip()
    if raw_compania and raw_compania.lower() != 'todas':
        if not raw_compania.isdigit():
            raise Http404('La compañía seleccionada no es válida.')
        compania = get_object_or_404(Compania, pk=int(raw_compania))
        compania_id = compania.pk

    consultas = {
        'proyectos': Proyecto.objects.all(),
        'emergencias': Emergencia.objects.all(),
        'salidas': SalidaTerreno.objects.all(),
        'mantenimientos': Mantenimiento.objects.all(),
        'inventario': Inventario.objects.all(),
        'caja': CajaChica.objects.all(),
        'cursos': Capacitacion.objects.all(),
        'documentos': Documento.objects.filter(es_de_inspector=False),
    }
    if compania_id:
        consultas['proyectos'] = consultas['proyectos'].filter(
            Q(responsable__compania_id=compania_id) | Q(creado_por__compania_id=compania_id)
        ).distinct()
        consultas['emergencias'] = consultas['emergencias'].filter(
            Q(unidades_asistencia__unidad__compania_id=compania_id)
            | Q(unidades_asistencia__asistentes__compania_id=compania_id)
            | Q(asistentes__compania_id=compania_id)
            | Q(registros_operativos__vehiculo__compania_id=compania_id)
            | Q(registros_operativos__unidades__compania_id=compania_id)
            | Q(oficial_a_cargo__compania_id=compania_id)
        ).distinct()
        consultas['salidas'] = consultas['salidas'].filter(
            Q(unidades__compania_id=compania_id)
            | Q(asistencias_unidades__asistentes__compania_id=compania_id)
            | Q(personal_a_cargo__compania_id=compania_id)
        ).distinct()
        consultas['mantenimientos'] = consultas['mantenimientos'].filter(
            Q(compania_caja_id=compania_id) | Q(responsable__compania_id=compania_id)
        ).distinct()
        consultas['inventario'] = consultas['inventario'].filter(compania_id=compania_id)
        consultas['caja'] = consultas['caja'].filter(compania_id=compania_id)
        consultas['cursos'] = consultas['cursos'].filter(
            Q(companias_invitadas__id=compania_id) | Q(creado_por__compania_id=compania_id)
        ).distinct()
        consultas['documentos'] = consultas['documentos'].filter(compania_id=compania_id)
    return compania, consultas


def _fecha_hora_reporte(valor):
    if not valor:
        return 'Sin fecha'
    if timezone.is_aware(valor):
        valor = timezone.localtime(valor)
    return valor.strftime('%d/%m/%Y %H:%M')


@login_required
def generar_reporte_anual_pdf(request):
    if not request.user.is_superuser:
        messages.error(request, 'No tienes permiso para generar este tipo de reportes.')
        return redirect('dashboard_summary')

    modulos_disponibles = {'documentos', 'inventario', 'salidas', 'emergencias', 'cursos', 'mantenimientos', 'proyectos', 'caja_chica'}
    modulos = [m for m in request.GET.get('modulos', ','.join(sorted(modulos_disponibles))).split(',') if m in modulos_disponibles]
    compania, consultas = _companias_y_consultas_reporte(request)
    from reportlab.lib.pagesizes import landscape
    from django.utils.html import escape as html_escape

    response = HttpResponse(content_type='application/pdf')
    response['Content-Disposition'] = f'attachment; filename="reporte_personalizado_{timezone.localdate():%Y%m%d}.pdf"'
    doc = SimpleDocTemplate(response, pagesize=landscape(letter), leftMargin=0.42 * inch, rightMargin=0.42 * inch, topMargin=0.55 * inch, bottomMargin=0.55 * inch)
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle('ExportTitle', parent=styles['Title'], fontSize=20, leading=24, textColor=colors.HexColor('#212529'), spaceAfter=6)
    subtitle_style = ParagraphStyle('ExportSubtitle', parent=styles['Normal'], fontSize=9, leading=12, textColor=colors.HexColor('#68707a'), spaceAfter=4)
    section_style = ParagraphStyle('ExportSection', parent=styles['Heading2'], fontSize=13, leading=16, textColor=colors.HexColor('#c82333'), spaceBefore=14, spaceAfter=7, keepWithNext=True)
    cell_style = ParagraphStyle('ExportCell', parent=styles['BodyText'], fontName='Helvetica', fontSize=8, leading=10, wordWrap='CJK')
    header_style = ParagraphStyle('ExportHeader', parent=cell_style, fontName='Helvetica-Bold', textColor=colors.white)
    story = [
        Paragraph('Reporte personalizado del sistema', title_style),
        Paragraph(f"Compañía: {html_escape(compania.nombre if compania else 'Todas las compañías')}", subtitle_style),
        Paragraph(f"Generado: {timezone.localtime():%d/%m/%Y %H:%M} · Módulos: {len(modulos)}", subtitle_style),
        Spacer(1, 0.15 * inch),
    ]

    def create_table(data, proporciones):
        rows = []
        for index, row in enumerate(data):
            estilo = header_style if index == 0 else cell_style
            rows.append([Paragraph(html_escape(str(value if value is not None else '—')).replace('\n', '<br/>'), estilo) for value in row])
        total = sum(proporciones)
        widths = [doc.width * value / total for value in proporciones]
        table = Table(rows, colWidths=widths, repeatRows=1, hAlign='LEFT', splitByRow=1)
        reglas = [
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#dc3545')),
            ('VALIGN', (0, 0), (-1, -1), 'TOP'),
            ('ALIGN', (0, 0), (-1, 0), 'LEFT'),
            ('LEFTPADDING', (0, 0), (-1, -1), 6),
            ('RIGHTPADDING', (0, 0), (-1, -1), 6),
            ('TOPPADDING', (0, 0), (-1, -1), 5),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 5),
            ('GRID', (0, 0), (-1, -1), 0.35, colors.HexColor('#d5d9de')),
        ]
        if len(rows) > 1:
            reglas.append(('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#f4f5f7')]))
        table.setStyle(TableStyle(reglas))
        return table

    def agregar_seccion(titulo, filas, proporciones):
        story.append(Paragraph(titulo, section_style))
        story.append(create_table(filas, proporciones))

    if 'proyectos' in modulos:
        proyectos = consultas['proyectos'].select_related('responsable')
        filas = [['Proyecto', 'Tipo', 'Responsable', 'Presupuesto']]
        filas += [[p.nombre, p.tipo, p.responsable.get_full_name() if p.responsable else 'Sin responsable', f"${p.presupuesto or 0:,.0f}"] for p in proyectos]
        agregar_seccion('Proyectos', filas, [3, 1.5, 2.5, 1.3])

    if 'emergencias' in modulos:
        emergencias = consultas['emergencias'].select_related('oficial_a_cargo').prefetch_related('unidades_asistencia__unidad__compania')
        filas = [['Tipo / clave', 'Dirección', 'Fecha y hora de alarma', 'Estado']]
        filas += [[e.get_tipo_display(), e.direccion or 'Sin dirección', _fecha_hora_reporte(e.fecha_hora_alarma), e.estado] for e in emergencias]
        agregar_seccion('Emergencias', filas, [2.3, 5.4, 2, 1.2])

    if 'salidas' in modulos:
        salidas = consultas['salidas'].select_related('personal_a_cargo').prefetch_related('unidades__compania')
        filas = [['Motivo / dirección', 'Fecha de salida', 'Responsable', 'Kilómetros']]
        filas += [[s.motivo, _fecha_hora_reporte(s.fecha_hora_salida), s.personal_a_cargo.get_full_name() if s.personal_a_cargo else 'Sin responsable', f'{s.kilometros_recorridos if s.kilometros_recorridos is not None else 0} km'] for s in salidas]
        agregar_seccion('Salidas a terreno', filas, [3.3, 2, 2.8, 1.2])

    if 'mantenimientos' in modulos:
        mantenimientos = consultas['mantenimientos'].select_related('responsable')
        filas = [['Vehículo', 'Fecha', 'Tipo', 'Estado', 'Costo']]
        filas += [[m.vehiculo, m.fecha.strftime('%d/%m/%Y') if m.fecha else 'Sin fecha', m.tipo, m.estado, f'${m.costo or 0:,.0f}'] for m in mantenimientos]
        agregar_seccion('Mantenimientos', filas, [2.8, 1.3, 1.5, 1.5, 1.3])

    if 'inventario' in modulos:
        inventario_agrupado = consultas['inventario'].values('nombre', 'ubicacion', 'estado').annotate(cantidad=Count('id')).order_by('nombre', 'ubicacion', 'estado')
        filas = [['Material', 'Cantidad', 'Ubicación', 'Estado']]
        filas += [[Inventario.ITEM_CHOICES_DICT.get(i['nombre'], i['nombre']), i['cantidad'], i['ubicacion'], i['estado']] for i in inventario_agrupado]
        agregar_seccion('Inventario', filas, [3, 1, 3.5, 1.5])

    if 'caja_chica' in modulos:
        caja_chica = consultas['caja'].select_related('compania', 'responsable')
        filas = [['Fecha', 'Tipo', 'Cuenta', 'Descripción', 'Monto']]
        filas += [[timezone.localtime(c.fecha).strftime('%d/%m/%Y %H:%M') if timezone.is_aware(c.fecha) else c.fecha.strftime('%d/%m/%Y %H:%M'), c.tipo, c.get_tipo_cuenta_display() if c.tipo_cuenta else '—', c.descripcion, f"{'+' if c.tipo == 'Ingreso' else '−'}${c.monto:,.0f}"] for c in caja_chica]
        agregar_seccion('Caja', filas, [1.8, 1.1, 1.5, 4.5, 1.5])

    if 'cursos' in modulos:
        capacitaciones = consultas['cursos'].prefetch_related('asistentes')
        filas = [['Citación o curso', 'Actividad', 'Lugar', 'Fecha de inicio', 'Asistentes']]
        filas += [[c.nombre, c.get_tipo_actividad_display(), c.lugar, _fecha_hora_reporte(c.fecha_inicio), c.asistentes.count()] for c in capacitaciones]
        agregar_seccion('Cursos y actividades', filas, [2.8, 1.8, 2.5, 2.2, 1.1])

    if 'documentos' in modulos:
        documentos = consultas['documentos'].select_related('subido_por', 'compania')
        filas = [['Documento', 'Subido por', 'Fecha', 'Tamaño']]
        filas += [[d.nombre, d.subido_por.get_full_name() if d.subido_por else 'Sin usuario', _fecha_hora_reporte(d.subido_en), f'{d.tamano_seguro / 1024:.1f} KB'] for d in documentos]
        agregar_seccion('Documentos', filas, [3.5, 2.5, 2, 1.2])

    doc.build(story)
    return response

@login_required
def generar_reporte_anual_excel(request):
    if not request.user.is_superuser:
        messages.error(request, 'No tienes permiso para generar este tipo de reportes.')
        return redirect('dashboard_summary')

    modulos_disponibles = {'documentos', 'inventario', 'salidas', 'emergencias', 'cursos', 'mantenimientos', 'proyectos', 'caja_chica'}
    modulos = [m for m in request.GET.get('modulos', ','.join(sorted(modulos_disponibles))).split(',') if m in modulos_disponibles]
    compania, consultas = _companias_y_consultas_reporte(request)
    response = HttpResponse(content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    response['Content-Disposition'] = f'attachment; filename="reporte_personalizado_{timezone.localdate():%Y%m%d}.xlsx"'
    workbook = openpyxl.Workbook()
    resumen = workbook.active
    resumen.title = 'Resumen'
    resumen.append(['Campo', 'Detalle'])
    resumen.append(['Compañía', compania.nombre if compania else 'Todas las compañías'])
    resumen.append(['Generado', timezone.localtime().strftime('%d/%m/%Y %H:%M')])
    resumen.append(['Módulos incluidos', ', '.join(modulos) or 'Ninguno'])

    def add_sheet(title, headers, data_rows):
        sheet = workbook.create_sheet(title=title[:31])
        sheet.append(headers)
        for row in data_rows:
            sheet.append(row)
        return sheet

    if 'proyectos' in modulos:
        proyectos_data = [[p.nombre, p.tipo, p.responsable.get_full_name() if p.responsable else 'Sin responsable', float(p.presupuesto or 0)] for p in consultas['proyectos'].select_related('responsable')]
        add_sheet('Proyectos', ['Proyecto', 'Tipo', 'Responsable', 'Presupuesto'], proyectos_data)

    if 'emergencias' in modulos:
        emergencias_data = [[e.get_tipo_display(), e.direccion or 'Sin dirección', _fecha_hora_reporte(e.fecha_hora_alarma), e.estado] for e in consultas['emergencias']]
        add_sheet('Emergencias', ['Tipo / clave', 'Dirección', 'Fecha y hora de alarma', 'Estado'], emergencias_data)

    if 'salidas' in modulos:
        salidas_data = [[s.motivo, _fecha_hora_reporte(s.fecha_hora_salida), s.personal_a_cargo.get_full_name() if s.personal_a_cargo else 'Sin responsable', s.kilometros_recorridos or 0] for s in consultas['salidas'].select_related('personal_a_cargo')]
        add_sheet('Salidas a terreno', ['Motivo / dirección', 'Fecha de salida', 'Responsable', 'Kilómetros'], salidas_data)

    if 'mantenimientos' in modulos:
        mantenimientos_data = [[m.vehiculo, m.fecha.strftime('%d/%m/%Y') if m.fecha else 'Sin fecha', m.tipo, m.estado, float(m.costo or 0)] for m in consultas['mantenimientos']]
        add_sheet('Mantenimientos', ['Vehículo', 'Fecha', 'Tipo', 'Estado', 'Costo'], mantenimientos_data)

    if 'inventario' in modulos:
        inventario_agrupado = consultas['inventario'].values('nombre', 'ubicacion', 'estado').annotate(cantidad=Count('id')).order_by('nombre', 'ubicacion', 'estado')
        inventario_data = [[Inventario.ITEM_CHOICES_DICT.get(i['nombre'], i['nombre']), i['cantidad'], i['ubicacion'], i['estado']] for i in inventario_agrupado]
        add_sheet('Inventario', ['Material', 'Cantidad', 'Ubicación', 'Estado'], inventario_data)

    if 'caja_chica' in modulos:
        caja_chica_data = [[timezone.localtime(c.fecha).strftime('%d/%m/%Y %H:%M') if timezone.is_aware(c.fecha) else c.fecha.strftime('%d/%m/%Y %H:%M'), c.tipo, c.get_tipo_cuenta_display() if c.tipo_cuenta else '—', c.descripcion, float(c.monto if c.tipo == 'Ingreso' else -c.monto)] for c in consultas['caja'].select_related('compania')]
        add_sheet('Caja', ['Fecha', 'Tipo', 'Tipo de cuenta', 'Descripción', 'Monto'], caja_chica_data)

    if 'cursos' in modulos:
        cursos_data = [[c.nombre, c.get_tipo_actividad_display(), c.lugar, _fecha_hora_reporte(c.fecha_inicio), c.asistentes.count()] for c in consultas['cursos'].prefetch_related('asistentes')]
        add_sheet('Cursos y actividades', ['Citación o curso', 'Actividad', 'Lugar', 'Fecha de inicio', 'Asistentes'], cursos_data)

    if 'documentos' in modulos:
        doc_data = [[d.nombre, d.subido_por.get_full_name() if d.subido_por else 'Sin usuario', _fecha_hora_reporte(d.subido_en), round(d.tamano_seguro / 1024, 2)] for d in consultas['documentos'].select_related('subido_por', 'compania')]
        add_sheet('Documentos', ['Documento', 'Subido por', 'Fecha', 'Tamaño (KB)'], doc_data)

    for sheet in workbook.worksheets:
        sheet.freeze_panes = 'A2'
        if sheet.max_column and sheet.max_row > 1:
            sheet.auto_filter.ref = sheet.dimensions
        for cell in sheet[1]:
            cell.font = openpyxl.styles.Font(bold=True, color='FFFFFF')
            cell.fill = openpyxl.styles.PatternFill('solid', fgColor='DC3545')
            cell.alignment = openpyxl.styles.Alignment(horizontal='center', vertical='center', wrap_text=True)
        sheet.row_dimensions[1].height = 28
        for row in sheet.iter_rows(min_row=2):
            for cell in row:
                cell.alignment = openpyxl.styles.Alignment(vertical='top', wrap_text=True)
                if isinstance(cell.value, (int, float)):
                    cell.number_format = '#,##0.##'
        for column in sheet.columns:
            letter = column[0].column_letter
            max_length = max((len(str(cell.value or '')) for cell in column[:250]), default=10)
            sheet.column_dimensions[letter].width = min(max(max_length + 2, 12), 48)
        if sheet.max_row > 2:
            for row_index in range(3, sheet.max_row + 1, 2):
                for cell in sheet[row_index]:
                    cell.fill = openpyxl.styles.PatternFill('solid', fgColor='F4F5F7')

    workbook.save(response)
    return response

@login_required
def proyectos_view(request):
    if not request.user.is_superuser and not (request.user.rol and request.user.rol.ver_proyectos):
        messages.error(request, 'No tienes permiso para acceder a Proyectos.')
        return redirect('dashboard')

    if request.method == 'POST':
        if not request.user.is_superuser and not (request.user.rol and request.user.rol.editar_proyectos):
            if request.headers.get('x-requested-with') == 'XMLHttpRequest':
                return JsonResponse({'success': False, 'errors': {'__all__': ['No tienes permiso para crear proyectos.']}}, status=403)
            messages.error(request, 'No tienes permiso para crear proyectos.')
            return redirect_to_previous_page(request, reverse('proyectos'))
            
        proyecto_form = ProyectoForm(request.POST) 
        archivo_form = ArchivoProyectoForm(request.POST, request.FILES) # Este formulario no tiene validación crítica, pero lo mantenemos por consistencia
        if proyecto_form.is_valid():
            proyecto = proyecto_form.save(commit=False)
            proyecto.creado_por = request.user
            proyecto.save()
            
            # Correctamente obtenemos la lista de archivos del campo 'archivos'
            files = request.FILES.getlist('archivos') 
            for f in files:
                ArchivoProyecto.objects.create(proyecto=proyecto, archivo=f)
            
            # Si la solicitud es AJAX, devolvemos JSON
            if request.headers.get('x-requested-with') == 'XMLHttpRequest':
                return JsonResponse({
                    'success': True,
                    'proyecto': {
                        'id': proyecto.id,
                        'nombre': proyecto.nombre,
                        'descripcion': proyecto.descripcion,
                        'tipo': proyecto.tipo,
                        'fecha_inicio': proyecto.fecha_inicio.isoformat() if proyecto.fecha_inicio else None,
                        'fecha_fin': proyecto.fecha_fin.isoformat() if proyecto.fecha_fin else None,
                        'responsable_nombre': proyecto.responsable.get_full_name() if proyecto.responsable else "No asignado",
                        'responsable_id': proyecto.responsable.id if proyecto.responsable else None,
                        'presupuesto': f"{proyecto.presupuesto:,.0f}" if proyecto.presupuesto else None,
                        'presupuesto_raw': str(proyecto.presupuesto) if proyecto.presupuesto else '',
                        'prioridad': proyecto.prioridad,
                        'archivos': list(proyecto.archivos.all().values('archivo', 'subido_en')),
                    }
                })
            else: # Comportamiento normal
                messages.success(request, f'Proyecto "{proyecto.nombre}" creado exitosamente.')
                return redirect_to_previous_page(request, reverse('proyectos'))
        else:
            # Si la solicitud es AJAX y hay errores, devolvemos los errores en JSON
            if request.headers.get('x-requested-with') == 'XMLHttpRequest':
                return JsonResponse({'success': False, 'errors': proyecto_form.errors}, status=400)
            else: # Comportamiento normal
                messages.error(request, 'Hubo un error al crear el proyecto. Por favor, revisa el formulario.')

    else:
        proyecto_form = ProyectoForm()
        archivo_form = ArchivoProyectoForm()

    # Extraemos todos los proyectos para quienes tienen permiso de entrar a esta vista
    proyectos = Proyecto.objects.all().order_by('-creado_en')
    
    context = {
        'proyecto_form': proyecto_form, 
        'archivo_form': archivo_form, 
        'proyectos': proyectos,
        'today': timezone.now().date() # Pasamos la fecha de hoy al contexto
    }
    return render(request, 'usuarios/proyectos.html', context)

@login_required
def proyecto_edit_view(request, proyecto_id):
    proyecto = get_object_or_404(Proyecto, id=proyecto_id)
    # Permiso de edición
    if not request.user.is_superuser and not (request.user.rol and request.user.rol.editar_proyectos):
        messages.error(request, 'No tienes permiso para editar este proyecto.')
        return redirect_to_previous_page(request, reverse('proyectos'))

    if request.method == 'POST':
        form = ProyectoForm(request.POST, instance=proyecto)
        if form.is_valid():
            proyecto_actualizado = form.save()
            
            # Añadir nuevos archivos si se subieron
            files = request.FILES.getlist('archivos')
            for f in files:
                ArchivoProyecto.objects.create(proyecto=proyecto_actualizado, archivo=f)

            messages.success(request, f'Proyecto "{proyecto_actualizado.nombre}" actualizado exitosamente.')
        else:
            messages.error(request, 'Error al actualizar el proyecto. Revisa el formulario.')
    return redirect_to_previous_page(request, reverse('proyectos'))

@login_required
def proyecto_delete_view(request, proyecto_id):
    proyecto = get_object_or_404(Proyecto, id=proyecto_id)
    if not request.user.is_superuser and not (request.user.rol and request.user.rol.editar_proyectos):
        messages.error(request, 'No tienes permiso para eliminar este proyecto.')
        return redirect_to_previous_page(request, reverse('proyectos'))

    if request.method == 'POST':
        proyecto_nombre = proyecto.nombre
        proyecto.delete() # Los archivos se eliminan en cascada gracias a la señal
        messages.success(request, f'Proyecto "{proyecto_nombre}" y todos sus archivos han sido eliminados.')
    return redirect_to_previous_page(request, reverse('proyectos'))

@login_required
def documentos_view(request):
    if not request.user.is_superuser and not (request.user.rol and request.user.rol.ver_documentacion):
        messages.error(request, 'No tienes permiso para acceder a Documentos.')
        return redirect('dashboard')

    form = DocumentoLoteForm(user=request.user)
    carpetas_accesibles = Carpeta.objects.filter(es_de_inspector=False)
    if not request.user.is_superuser:
        if request.user.compania:
            carpetas_accesibles = carpetas_accesibles.filter(
                Q(compania=request.user.compania) | Q(compania__isnull=True)
            )
        else:
            carpetas_accesibles = carpetas_accesibles.filter(compania__isnull=True)
    carpetas_accesibles = carpetas_accesibles.filter(
        Q(es_privado=False) | Q(creado_por=request.user)
    ).distinct()
    documentos_accesibles = Documento.objects.filter(es_de_inspector=False)
    if not request.user.is_superuser:
        if request.user.compania:
            documentos_accesibles = documentos_accesibles.filter(
                Q(compania=request.user.compania) | Q(compania__isnull=True)
            )
        else:
            documentos_accesibles = documentos_accesibles.filter(compania__isnull=True)
    documentos_accesibles = documentos_accesibles.filter(
        Q(es_privado=False) | Q(subido_por=request.user)
    ).distinct()

    if request.method == 'POST':
        accion = request.POST.get('action')
        es_carga_ajax = (
            accion == 'subir_lote_documentos'
            and request.headers.get('X-Requested-With') == 'XMLHttpRequest'
        )
        if not request.user.is_superuser and not (request.user.rol and request.user.rol.editar_documentacion):
            if es_carga_ajax:
                return JsonResponse({'ok': False, 'error': 'No tienes permiso para modificar documentos.'}, status=403)
            messages.error(request, 'No tienes permiso para modificar documentos.')
            return redirect_to_previous_page(request, reverse('documentos'))
            
        if accion in ('cambiar_vigencia', 'mover_documento'):
            documento = get_object_or_404(documentos_accesibles, id=request.POST.get('documento_id'))
            if not pertenencia_compania(request.user, documento.compania):
                messages.error(request, 'No tienes acceso a este documento.')
                return redirect_to_previous_page(request, reverse('documentos'))
            if accion == 'cambiar_vigencia':
                documento.vigente = not documento.vigente
                documento.save(update_fields=['vigente'])
                estado = 'vigente' if documento.vigente else 'obsoleto'
                messages.success(request, f'“{documento.nombre}” quedó marcado como {estado}.')
                return redirect_to_previous_page(request, reverse('documentos'))

            destino_id = request.POST.get('destino')
            destino = None
            if destino_id:
                destino = get_object_or_404(carpetas_accesibles, id=destino_id)
                if destino.compania_id and destino.compania_id != documento.compania_id:
                    messages.error(request, 'El documento y la carpeta deben pertenecer a la misma compañía.')
                    return redirect_to_previous_page(request, reverse('documentos'))
            documento.carpeta = destino
            documento.save(update_fields=['carpeta'])
            messages.success(request, f'“{documento.nombre}” se movió correctamente.')
            return redirect_to_previous_page(request, reverse('documentos'))

        if accion == 'mover_carpeta':
            carpeta = get_object_or_404(
                carpetas_accesibles,
                id=request.POST.get('carpeta_id'),
            )
            if carpeta.padre_id:
                get_object_or_404(carpetas_accesibles, id=carpeta.padre_id)
            destino_id = request.POST.get('destino')
            destino = None
            if destino_id:
                destino = get_object_or_404(carpetas_accesibles, id=destino_id)
                if destino.pk == carpeta.pk:
                    messages.error(request, 'Una carpeta no puede moverse dentro de sí misma.')
                    return redirect_to_previous_page(request, reverse('documentos'))
                if destino.compania_id and destino.compania_id != carpeta.compania_id:
                    messages.error(request, 'La carpeta y su destino deben pertenecer a la misma compañía.')
                    return redirect_to_previous_page(request, reverse('documentos'))
                descendientes = set()
                pendientes = [carpeta.pk]
                while pendientes:
                    hijos = list(Carpeta.objects.filter(padre_id__in=pendientes).values_list('id', flat=True))
                    descendientes.update(hijos)
                    pendientes = hijos
                if destino.pk in descendientes:
                    messages.error(request, 'No puedes mover una carpeta dentro de una de sus subcarpetas.')
                    return redirect_to_previous_page(request, reverse('documentos'))
            carpeta.padre = destino
            carpeta.save(update_fields=['padre'])
            messages.success(request, f'La carpeta “{carpeta.nombre}” se movió correctamente.')
            return redirect_to_previous_page(request, reverse('documentos'))

        if accion == 'crear_texto':
            nombre = request.POST.get('nombre_texto')
            descripcion = request.POST.get('descripcion_texto', '')
            contenido = request.POST.get('contenido_texto', '')
            compania_id = request.POST.get('compania')
            tipo_texto = request.POST.get('tipo', 'General')
            carpeta_id = request.POST.get('carpeta')
            es_privado = request.POST.get('es_privado') == 'on'

            if not nombre or not contenido:
                messages.error(request, 'El título y el contenido son obligatorios.')
                return redirect_to_previous_page(request, reverse('documentos'))

            buffer = BytesIO()
            doc_pdf = SimpleDocTemplate(buffer, pagesize=letter)
            styles = getSampleStyleSheet()
            story = []
            
            story.append(Paragraph(nombre, styles['Title']))
            story.append(Spacer(1, 12))
            
            for line in contenido.split('\n'):
                if line.strip():
                    clean_line = line.strip().replace('<', '&lt;').replace('>', '&gt;')
                    story.append(Paragraph(clean_line, styles['Normal']))
                else:
                    story.append(Spacer(1, 12))
                    
            doc_pdf.build(story)
            pdf_bytes = buffer.getvalue()
            buffer.close()

            safe_filename = re.sub(r'[^a-zA-Z0-9_\-]', '_', nombre) + '.pdf'

            documento = Documento(
                nombre=nombre,
                descripcion=descripcion,
                tipo=tipo_texto,
                subido_por=request.user,
                es_privado=es_privado
            )
            
            if carpeta_id:
                try:
                    documento.carpeta = carpetas_accesibles.get(id=carpeta_id)
                except Carpeta.DoesNotExist:
                    messages.error(request, 'La carpeta seleccionada no está disponible.')
                    return redirect_to_previous_page(request, reverse('documentos'))
            
            if request.user.is_superuser and compania_id:
                try:
                    documento.compania = Compania.objects.get(id=compania_id)
                except Compania.DoesNotExist:
                    pass
            elif not request.user.is_superuser and request.user.compania:
                documento.compania = request.user.compania
                
            documento.archivo.save(safe_filename, ContentFile(pdf_bytes), save=False)
            documento.save()
            
            messages.success(request, f'Documento "{nombre}" redactado y guardado como PDF exitosamente.')
            return redirect_to_previous_page(request, reverse('documentos'))
        elif accion == 'crear_carpeta':
            carpeta_form = CarpetaForm(request.POST, user=request.user)
            carpeta_form.fields['padre'].queryset = carpetas_accesibles
            if carpeta_form.is_valid():
                carpeta = carpeta_form.save(commit=False)
                carpeta.creado_por = request.user
                if not request.user.is_superuser and request.user.compania:
                    carpeta.compania = request.user.compania
                if carpeta.padre_id:
                    if carpeta.padre.compania_id:
                        carpeta.compania = carpeta.padre.compania
                    elif request.user.is_superuser:
                        carpeta.compania = None
                carpeta.save()
                carpeta_form.save_m2m()
                messages.success(request, f'Carpeta "{carpeta.nombre}" creada exitosamente.')
                return redirect_to_previous_page(request, reverse('documentos'))
            else:
                messages.error(request, f'Error al crear la carpeta: {carpeta_form.errors.as_text()}')
        elif accion == 'subir_lote_documentos':
            form = DocumentoLoteForm(request.POST, request.FILES, user=request.user)
            if form.is_valid():
                compania = form.cleaned_data.get('compania')
                if not request.user.is_superuser:
                    compania = request.user.compania
                carpeta = form.cleaned_data.get('carpeta')
                if carpeta and carpeta.compania_id and carpeta.compania_id != getattr(compania, 'id', None):
                    if es_carga_ajax:
                        return JsonResponse({'ok': False, 'error': 'La carpeta y los documentos deben pertenecer a la misma compañía.'}, status=400)
                    messages.error(request, 'La carpeta y los documentos deben pertenecer a la misma compañía.')
                else:
                    archivos = form.cleaned_data['archivos']
                    try:
                        rutas_relativas = json.loads(request.POST.get('rutas_relativas', '[]'))
                        if not isinstance(rutas_relativas, list) or len(rutas_relativas) != len(archivos):
                            raise ValueError('No se pudo leer la estructura de archivos seleccionada. Vuelve a elegir los archivos o la carpeta.')

                        archivos_preparados = []
                        for archivo, ruta in zip(archivos, rutas_relativas):
                            if not isinstance(ruta, str):
                                raise ValueError('La ruta de una carpeta seleccionada no es válida.')
                            if ruta:
                                ruta = ruta.replace('\\', '/')
                                partes = ruta.split('/')
                                if ruta.startswith('/') or any(parte in ('', '.', '..') or ':' in parte or any(ord(caracter) < 32 for caracter in parte) for parte in partes):
                                    raise ValueError('La carpeta contiene una ruta no válida.')
                                carpetas_relativas, nombre_archivo = partes[:-1], partes[-1]
                                if any(len(nombre) > 100 for nombre in carpetas_relativas):
                                    raise ValueError('El nombre de una subcarpeta supera el máximo de 100 caracteres.')
                            else:
                                nombre_archivo = archivo.name.replace('\\', '/').rsplit('/', 1)[-1]
                                carpetas_relativas = []
                            if not nombre_archivo or len(nombre_archivo) > 200:
                                raise ValueError('El nombre de uno de los archivos está vacío o supera los 200 caracteres.')
                            archivos_preparados.append((archivo, carpetas_relativas, nombre_archivo))
                    except (json.JSONDecodeError, ValueError) as error:
                        form.add_error('archivos', str(error))

                    if form.errors:
                        if es_carga_ajax:
                            return JsonResponse({'ok': False, 'error': form.errors.as_text()}, status=400)
                        messages.error(request, f'No se pudieron subir los documentos: {form.errors.as_text()}')
                    else:
                        with transaction.atomic():
                            carpetas_creadas = {}
                            for archivo, carpetas_relativas, nombre_archivo in archivos_preparados:
                                carpeta_destino = carpeta
                                for nombre_carpeta in carpetas_relativas:
                                    cache_key = (carpeta_destino.pk if carpeta_destino else None, nombre_carpeta)
                                    if cache_key in carpetas_creadas:
                                        carpeta_destino = carpetas_creadas[cache_key]
                                        continue

                                    filtros_carpeta = {
                                        'nombre': nombre_carpeta,
                                        'padre': carpeta_destino,
                                        'compania': compania,
                                        'es_privado': form.cleaned_data['es_privado'],
                                        'es_de_inspector': False,
                                    }
                                    consulta_carpeta = Carpeta.objects.filter(**filtros_carpeta)
                                    if form.cleaned_data['es_privado']:
                                        consulta_carpeta = consulta_carpeta.filter(creado_por=request.user)
                                    carpeta_destino = consulta_carpeta.order_by('id').first()
                                    if carpeta_destino is None:
                                        carpeta_destino = Carpeta.objects.create(
                                            **filtros_carpeta,
                                            creado_por=request.user,
                                        )
                                    carpetas_creadas[cache_key] = carpeta_destino

                                Documento.objects.create(
                                    nombre=nombre_archivo,
                                    descripcion=form.cleaned_data['descripcion'],
                                    archivo=archivo,
                                    tipo=form.cleaned_data['tipo'],
                                    carpeta=carpeta_destino,
                                    compania=compania,
                                    subido_por=request.user,
                                    es_privado=form.cleaned_data['es_privado'],
                                )
                        if es_carga_ajax:
                            return JsonResponse({'ok': True, 'count': len(archivos)})
                        messages.success(request, f'Se subieron {len(archivos)} documentos correctamente, conservando las carpetas seleccionadas.')
                        return redirect_to_previous_page(request, reverse('documentos'))
            else:
                if es_carga_ajax:
                    return JsonResponse({'ok': False, 'error': form.errors.as_text()}, status=400)
                messages.error(request, f'No se pudieron subir los documentos: {form.errors.as_text()}')
        else:
            form = DocumentoLoteForm(user=request.user)
    else:
        form = DocumentoLoteForm(user=request.user)
    
    carpeta_form = CarpetaForm(user=request.user)
    carpeta_form.fields['padre'].queryset = carpetas_accesibles
    
    # --- Lógica de Búsqueda y Filtros ---
    query = request.GET.get('q')
    tipo_archivo = request.GET.get('tipo_archivo')
    tipo_documento = request.GET.get('tipo_documento')
    usuario_id = request.GET.get('usuario')
    ordenar_por = request.GET.get('ordenar_por', '-subido_en') # Por defecto, los más nuevos primero
    carpeta_id = request.GET.get('carpeta')

    documentos = Documento.objects.select_related('subido_por', 'compania', 'carpeta').filter(es_de_inspector=False)
    carpetas = Carpeta.objects.select_related('compania', 'creado_por', 'padre').filter(es_de_inspector=False)

    if not request.user.is_superuser:
        if request.user.compania:
            documentos = documentos.filter(Q(compania=request.user.compania) | Q(compania__isnull=True))
            carpetas = carpetas.filter(Q(compania=request.user.compania) | Q(compania__isnull=True))
        else:
            documentos = documentos.filter(compania__isnull=True)
            carpetas = carpetas.filter(compania__isnull=True)
            
    # Filtro de privacidad: (No es privado) OR (Soy el creador)
    documentos = documentos.filter(
        Q(es_privado=False) |
        Q(subido_por=request.user)
    ).distinct()
    
    carpetas = carpetas.filter(
        Q(es_privado=False) |
        Q(creado_por=request.user)
    ).distinct()
            
    carpetas_accesibles = carpetas

    # Filtrar por carpeta actual
    carpeta_actual = None
    if carpeta_id:
        try:
            carpeta_actual = carpetas.get(id=carpeta_id)
            documentos = documentos.filter(carpeta=carpeta_actual)
            carpetas = carpetas.filter(padre=carpeta_actual)
        except Carpeta.DoesNotExist:
            documentos = documentos.filter(carpeta__isnull=True)
            carpetas = carpetas.filter(padre__isnull=True)
    else:
        documentos = documentos.filter(carpeta__isnull=True)
        carpetas = carpetas.filter(padre__isnull=True)

    ruta_carpetas = []
    ancestro = carpeta_actual
    while ancestro:
        ruta_carpetas.append(ancestro)
        ancestro = ancestro.padre
    ruta_carpetas.reverse()

    estado_documento = request.GET.get('estado')
    if estado_documento == 'vigente':
        documentos = documentos.filter(vigente=True)
    elif estado_documento == 'obsoleto':
        documentos = documentos.filter(vigente=False)

    # Filtrar por término de búsqueda
    if query:
        documentos = documentos.filter(
            Q(nombre__icontains=query) |
            Q(descripcion__icontains=query)
        )

    # Filtrar por tipo de archivo
    if tipo_archivo:
        if tipo_archivo == 'pdf':
            documentos = documentos.filter(archivo__iendswith='.pdf')
        elif tipo_archivo == 'word':
            documentos = documentos.filter(Q(archivo__iendswith='.doc') | Q(archivo__iendswith='.docx'))
        elif tipo_archivo == 'excel':
            documentos = documentos.filter(Q(archivo__iendswith='.xls') | Q(archivo__iendswith='.xlsx'))
        elif tipo_archivo == 'imagen':
            documentos = documentos.filter(Q(archivo__iendswith='.jpg') | Q(archivo__iendswith='.jpeg') | Q(archivo__iendswith='.png'))

    # Filtrar por tipo de documento
    if tipo_documento:
        documentos = documentos.filter(tipo=tipo_documento)

    # Filtrar por usuario
    if usuario_id:
        documentos = documentos.filter(subido_por__id=usuario_id)

    # Aplicar ordenamiento
    valid_sorts = ['-subido_en', 'subido_en', 'nombre', '-nombre']
    if ordenar_por in valid_sorts:
        documentos = documentos.order_by(ordenar_por)

    if not request.user.is_superuser and request.user.compania:
        usuarios_con_docs = Usuario.objects.filter(
            Q(compania__isnull=False) & (Q(documento__compania=request.user.compania) | Q(documento__compania__isnull=True)),
            documento__isnull=False,
            documento__es_de_inspector=False,
        ).distinct().order_by('nombre')
    else:
        usuarios_con_docs = Usuario.objects.filter(compania__isnull=False, documento__isnull=False, documento__es_de_inspector=False).distinct().order_by('nombre')

    carpetas_destino = list(carpetas_accesibles.select_related('padre').order_by('nombre'))
    for carpeta_destino in carpetas_destino:
        nombres_ruta = [carpeta_destino.nombre]
        padre_ruta = carpeta_destino.padre
        while padre_ruta:
            nombres_ruta.append(padre_ruta.nombre)
            padre_ruta = padre_ruta.padre
        carpeta_destino.nombre_ruta = ' / '.join(reversed(nombres_ruta))

    context = {
        'form': form, 
        'carpeta_form': carpeta_form,
        'documentos': documentos, 
        'carpetas': carpetas,
        'carpeta_actual': carpeta_actual,
        'ruta_carpetas': ruta_carpetas,
        'carpetas_destino': carpetas_destino,
        'usuarios_con_docs': usuarios_con_docs,
        'tipos_documento': Documento.TIPO_DOCUMENTO_CHOICES,
        'abrir_modal_carga': request.method == 'POST' and request.POST.get('action') == 'subir_lote_documentos',
    }
    return render(request, 'usuarios/documentos.html', context)

@login_required
def documento_descargar_view(request, doc_id):
    documento = get_object_or_404(Documento, id=doc_id)
    
    # 1. Verificación de compañía
    if not pertenencia_compania(request.user, documento.compania):
        messages.error(request, 'No tienes acceso a los documentos de esta compañía.')
        return redirect('documentos')
        
    # 2. Verificación si el documento es de inspectores
    if documento.es_de_inspector:
        if not request.user.es_inspector:
            messages.error(request, 'No tienes permiso para ver documentos de inspectores.')
            return redirect('dashboard')
            
    # 3. Verificación de documento privado
    if documento.es_privado and documento.subido_por != request.user and not request.user.is_superuser:
        messages.error(request, 'Este documento es privado.')
        return redirect('documentos')

    if not documento.vigente:
        messages.warning(request, 'Este documento está marcado como obsoleto y su descarga está deshabilitada.')
        return redirect('inspectores' if documento.es_de_inspector else 'documentos')

    if not documento.archivo_existe:
        messages.error(request, 'El archivo solicitado no se encuentra físicamente en el servidor.')
        return redirect('documentos')

    from django.http import FileResponse
    response = FileResponse(documento.archivo.open('rb'))
    response['Content-Disposition'] = f'inline; filename="{documento.nombre}"'
    return response

@login_required
def documento_delete_view(request, doc_id):

    documento = get_object_or_404(Documento, id=doc_id)
    is_inspector = documento.es_de_inspector
    
    if is_inspector:
        if not request.user.es_inspector:
            messages.error(request, 'No tienes permiso para acceder a documentos de inspectores.')
            return redirect('dashboard')
        if not (request.user.is_superuser or (hasattr(request.user, 'rol') and request.user.rol and request.user.rol.editar_inspectores)):
            messages.error(request, 'No tienes permiso para eliminar documentos de inspectores.')
            return redirect('inspectores')
    else:
        if not request.user.is_superuser and not (request.user.rol and request.user.rol.editar_documentacion):
            messages.error(request, 'No tienes permiso para eliminar este documento.')
            return redirect_to_previous_page(request, reverse('documentos'))

    if not pertenencia_compania(request.user, documento.compania):
        messages.error(request, 'No tienes acceso a documentos de esta compañía.')
        return redirect_to_previous_page(request, reverse('inspectores' if is_inspector else 'documentos'))

    if request.method == 'POST':
        doc_name = documento.nombre
        documento.delete()
        messages.success(request, f'Documento "{doc_name}" eliminado exitosamente.')
    
    return redirect_to_previous_page(request, reverse('inspectores' if is_inspector else 'documentos'))

@login_required
def carpeta_delete_view(request, carpeta_id):
    carpeta = get_object_or_404(Carpeta, id=carpeta_id)
    is_inspector = carpeta.es_de_inspector

    if is_inspector:
        if not request.user.es_inspector:
            messages.error(request, 'No tienes permiso para acceder a carpetas de inspectores.')
            return redirect('dashboard')
        if not (request.user.is_superuser or (hasattr(request.user, 'rol') and request.user.rol and request.user.rol.editar_inspectores)):
            messages.error(request, 'No tienes permiso para eliminar carpetas de inspectores.')
            return redirect('inspectores')
    else:
        if not request.user.is_superuser and not (request.user.rol and request.user.rol.editar_documentacion):
            messages.error(request, 'No tienes permiso para eliminar carpetas.')
            return redirect_to_previous_page(request, reverse('documentos'))

    if not pertenencia_compania(request.user, carpeta.compania):
        messages.error(request, 'No tienes acceso a carpetas de esta compañía.')
        return redirect_to_previous_page(request, reverse('inspectores' if is_inspector else 'documentos'))

    if request.method == 'POST':
        nombre = carpeta.nombre
        carpeta.delete()
        messages.success(request, f'Carpeta "{nombre}" y todo su contenido eliminados exitosamente.')
    return redirect_to_previous_page(request, reverse('inspectores' if is_inspector else 'documentos'))

@login_required
def inventario_view(request):
    if not request.user.is_superuser and not (request.user.rol and request.user.rol.ver_inventario):
        messages.error(request, 'No tienes permiso para acceder al Inventario.')
        return redirect('dashboard')

    # Esta vista ahora solo maneja la creación de nuevos ítems.
    if request.method == 'POST':
        if not puede_editar_inventario(request.user):
            messages.error(request, 'No tienes permiso para agregar ítems.')
            return redirect_to_previous_page(request, reverse('inventario'))
            
        form = InventarioForm(request.POST, user=request.user)
        if form.is_valid():
            if puede_gestionar_inventario_global(request.user):
                compania_id = request.POST.get('compania_activa', '')
                compania_objetivo = Compania.objects.filter(pk=compania_id).first() if compania_id.isdigit() else None
            else:
                compania_objetivo = request.user.compania

            if not compania_objetivo:
                form.add_error(None, 'Selecciona una compañía antes de agregar ítems al inventario.')
            else:
                cantidad = form.cleaned_data.get('cantidad', 1)

                for _ in range(cantidad):
                    item = Inventario(
                        nombre=form.cleaned_data['nombre'],
                        compania=compania_objetivo,
                        ubicacion=form.cleaned_data['ubicacion'],
                        estado=form.cleaned_data['estado'],
                        fecha_adquisicion=form.cleaned_data.get('fecha_adquisicion'),
                        valor=form.cleaned_data.get('valor'),
                        agregado_por=request.user
                    )
                    item.save() # El método save() del modelo se encarga del QR

                messages.success(request, f'{cantidad} ítem(s) de "{item.get_nombre_display()}" agregados exitosamente.')
                if puede_gestionar_inventario_global(request.user):
                    return redirect_to_previous_page(
                        request,
                        f"{reverse('inventario')}?compania_activa={compania_objetivo.id}",
                    )
                return redirect_to_previous_page(request, reverse('inventario'))
        else:
            messages.error(request, 'Error al agregar el ítem. Por favor, revisa el formulario.')

    # --- Lógica de visualización ---
    inventario_por_compania = {}
    puede_ver_todas_companias = puede_gestionar_inventario_global(request.user)
    companias_a_mostrar = Compania.objects.all()
    companias_selector = companias_a_mostrar

    if not puede_ver_todas_companias:
        companias_a_mostrar = Compania.objects.filter(pk=request.user.compania_id) if request.user.compania_id else Compania.objects.none()

    # Búsqueda general
    query = request.GET.get('q')
    compania_activa_id = request.POST.get('compania_activa', request.GET.get('compania_activa'))

    # El selector global y el detalle son pantallas distintas. En el detalle
    # solo se consulta y renderiza la compañía seleccionada.
    if puede_ver_todas_companias:
        if compania_activa_id and compania_activa_id.isdigit():
            companias_a_mostrar = companias_a_mostrar.filter(pk=compania_activa_id)
        else:
            compania_activa_id = ''
            companias_a_mostrar = Compania.objects.none()

    for compania in companias_a_mostrar:
        base_queryset = Inventario.objects.filter(compania=compania).select_related('asignado_a', 'compania', 'asignado_a_vehiculo')

        if query:
            base_queryset = base_queryset.filter(
                Q(nombre__icontains=query) |
                Q(asignado_a__nombre__icontains=query) |
                Q(asignado_a__apellido__icontains=query) |
                Q(asignado_a_vehiculo__nombre__icontains=query) |
                Q(ubicacion__icontains=query)
            )

        items_asignados_qs = base_queryset.filter(asignado_a__isnull=False).order_by('asignado_a__nombre', 'asignado_a__apellido', 'nombre')
        
        user_groups = {}
        for item in items_asignados_qs:
            if item.asignado_a not in user_groups:
                user_groups[item.asignado_a] = []
            user_groups[item.asignado_a].append(item)
            
        items_asignados = [{'usuario': u, 'items': items} for u, items in user_groups.items()]
        
        # Procesar los carros y sus ítems asignados para esta compañía (los carros se muestran primero)
        vehiculos_compania = Vehiculo.objects.filter(compania=compania).order_by('nombre')
        items_asignados_vehiculo_qs = base_queryset.filter(asignado_a_vehiculo__isnull=False).order_by('asignado_a_vehiculo__nombre', 'nombre')
        
        vehiculo_groups = {v: [] for v in vehiculos_compania}
        for item in items_asignados_vehiculo_qs:
            if item.asignado_a_vehiculo in vehiculo_groups:
                vehiculo_groups[item.asignado_a_vehiculo].append(item)
                
        items_asignados_vehiculos = [{'vehiculo': v, 'items': items} for v, items in vehiculo_groups.items()]
        
        # Procesamos los ítems disponibles para añadir el nombre completo
        items_disponibles_agrupados_qs = base_queryset.filter(asignado_a__isnull=True, asignado_a_vehiculo__isnull=True).values('nombre', 'ubicacion', 'estado', 'compania', 'fecha_adquisicion', 'valor').annotate(cantidad=Count('id')).order_by('nombre', 'ubicacion', 'estado')
        items_disponibles_agrupados = []
        for item in items_disponibles_agrupados_qs:
            item['nombre_completo'] = Inventario.get_nombre_completo(item['nombre'])
            items_disponibles_agrupados.append(item)

        inventario_por_compania[compania] = {
            'asignados': items_asignados,
            'asignados_vehiculos': items_asignados_vehiculos,
            'disponibles_agrupados': items_disponibles_agrupados
        }

    if compania_activa_id and not any(str(compania.id) == compania_activa_id for compania in inventario_por_compania):
        compania_activa_id = ''

    devoluciones = DevolucionInventario.objects.none()
    if puede_ver_todas_companias and compania_activa_id:
        devoluciones = DevolucionInventario.objects.filter(compania_id=compania_activa_id)
    elif not puede_ver_todas_companias and request.user.compania_id:
        devoluciones = DevolucionInventario.objects.filter(compania_id=request.user.compania_id)
    devoluciones = devoluciones.select_related('item', 'realizado_por').prefetch_related('fotos').order_by('-creado_en')

    # Datos para el nuevo panel de asignación
    usuarios_activos = Usuario.objects.miembros_activos().order_by('nombre')
    # Los roles limitados solo pueden asignar a miembros de su propia compañía.
    if not puede_ver_todas_companias:
        usuarios_activos = usuarios_activos.filter(compania_id=request.user.compania_id)
    
    # Obtener vehículos activos para la asignación
    vehiculos_activos = Vehiculo.objects.all().order_by('nombre')
    if not puede_ver_todas_companias and request.user.compania_id:
        vehiculos_activos = vehiculos_activos.filter(compania=request.user.compania)

    # CORRECCIÓN: Agrupar los ítems disponibles por nombre Y por compañía para el selector de asignación.
    items_disponibles_qs = Inventario.objects.filter(asignado_a__isnull=True, asignado_a_vehiculo__isnull=True).values('nombre', 'compania_id').annotate(cantidad=Count('id')).order_by('nombre')
    
    items_disponibles_para_asignar = []
    for item in items_disponibles_qs:
        item['nombre_completo'] = Inventario.get_nombre_completo(item['nombre'])
        items_disponibles_para_asignar.append(item)

    resumen_general = None
    if puede_ver_todas_companias:
        resumen_general_qs = Inventario.objects.values('nombre').annotate(
            total=Count('id'),
            buenos=Count('id', filter=Q(estado='Bueno')),
            regulares=Count('id', filter=Q(estado='Regular')),
            malos=Count('id', filter=Q(estado='Malo')),
            reparacion=Count('id', filter=Q(estado='En Reparación')),
            baja=Count('id', filter=Q(estado='De Baja')),
            asignados=Count('id', filter=Q(asignado_a__isnull=False) | Q(asignado_a_vehiculo__isnull=False)),
            disponibles=Count('id', filter=Q(asignado_a__isnull=True, asignado_a_vehiculo__isnull=True))
        ).order_by('nombre')
        
        resumen_general = []
        for item in resumen_general_qs:
            item['nombre_completo'] = Inventario.get_nombre_completo(item['nombre'])
            resumen_general.append(item)

    context = {
        'form': InventarioForm(user=request.user), 
        'edit_form': InventarioEditForm(user=request.user), # Para el modal de edición
        'group_edit_form': InventarioGroupEditForm(user=request.user), # Para el modal de edición de grupo
        'vehiculo_form': VehiculoForm(user=request.user), # Formulario para crear carro
        'inventario_por_compania': inventario_por_compania,
        'companias_selector': companias_selector,
        'items_disponibles_para_asignar': items_disponibles_para_asignar,
        'usuarios_activos': usuarios_activos,
        'vehiculos_activos': vehiculos_activos,
        'resumen_general': resumen_general,
        'first_compania_id': list(inventario_por_compania.keys())[0].id if inventario_por_compania else None,
        'puede_gestionar_inventario_global': puede_ver_todas_companias,
        'compania_activa_id': compania_activa_id or '',
        'devoluciones': devoluciones,
        'inventario_estados': Inventario.ESTADO_CHOICES,
    }
    return render(request, 'usuarios/inventario.html', context)

@login_required
def inventario_edit_view(request, item_id):
    item = get_object_or_404(Inventario, id=item_id)
    if not puede_editar_inventario(request.user):
        messages.error(request, 'No tienes permiso para editar este ítem.')
        return redirect_to_previous_page(request, reverse('inventario'))
    if not puede_acceder_inventario_compania(request.user, item.compania):
        messages.error(request, 'No tienes acceso al inventario de esta compañía.')
        return redirect_to_previous_page(request, reverse('inventario'))

    if request.method == 'POST':
        # Usamos un formulario sin el campo 'cantidad' para la edición
        form = InventarioEditForm(request.POST, instance=item, user=request.user)
        if form.is_valid():
            form.save()
            messages.success(request, f'Ítem "{item.get_nombre_display()}" actualizado exitosamente.')
        else:
            messages.error(request, 'Error al actualizar el ítem. Por favor, revisa el formulario.')
    return redirect_to_previous_page(request, reverse('inventario'))

@login_required
def inventario_delete_view(request, item_id):
    item = Inventario.objects.filter(id=item_id).first()

    def volver_al_inventario():
        parametros = {}
        if request.user.is_authenticated and puede_gestionar_inventario_global(request.user):
            compania_id = request.POST.get('compania_activa', '')
            if not compania_id.isdigit() or not Compania.objects.filter(pk=compania_id).exists():
                compania_id = str(item.compania_id) if item and item.compania_id else ''
            if compania_id:
                parametros['compania_activa'] = compania_id
        busqueda = request.POST.get('q', '').strip()
        if busqueda:
            parametros['q'] = busqueda
        url = reverse('inventario')
        return redirect(f'{url}?{urlencode(parametros)}' if parametros else url)

    if request.method != 'POST':
        return volver_al_inventario()

    if item is None:
        messages.warning(request, 'El ítem ya no existe o fue eliminado anteriormente.')
        return volver_al_inventario()

    if not puede_editar_inventario(request.user):
        messages.error(request, 'No tienes permiso para eliminar este ítem.')
        return volver_al_inventario()
    if not puede_acceder_inventario_compania(request.user, item.compania):
        messages.error(request, 'No tienes acceso al inventario de esta compañía.')
        return volver_al_inventario()

    item_name = item.get_nombre_display()
    item.delete()
    messages.success(request, f'Ítem "{item_name}" eliminado exitosamente.')
    return volver_al_inventario()

@login_required
def vehiculo_create_view(request):
    if not puede_editar_inventario(request.user):
        messages.error(request, 'No tienes permiso para realizar esta acción.')
        return redirect_to_previous_page(request, reverse('inventario'))

    if request.method == 'POST':
        form = VehiculoForm(request.POST, user=request.user)
        if form.is_valid():
            vehiculo = form.save(commit=False)
            if not puede_gestionar_inventario_global(request.user):
                vehiculo.compania = request.user.compania
            vehiculo.save()
            messages.success(request, f'Carro "{vehiculo.nombre}" registrado exitosamente.')
        else:
            messages.error(request, 'Error al registrar el carro. Por favor, verifica los datos.')
    return redirect_to_previous_page(request, reverse('inventario'))

@login_required
def vehiculo_edit_view(request, vehiculo_id):
    vehiculo = get_object_or_404(Vehiculo, id=vehiculo_id)
    if not puede_editar_inventario(request.user):
        messages.error(request, 'No tienes permiso para realizar esta acción.')
        return redirect_to_previous_page(request, reverse('inventario'))
    if not puede_acceder_inventario_compania(request.user, vehiculo.compania):
        messages.error(request, 'No tienes acceso a carros de esta compañía.')
        return redirect_to_previous_page(request, reverse('inventario'))

    if request.method == 'POST':
        form = VehiculoForm(request.POST, instance=vehiculo, user=request.user)
        if form.is_valid():
            estado_anterior = vehiculo.estado
            vehiculo = form.save(commit=False)
            if not puede_gestionar_inventario_global(request.user):
                vehiculo.compania = request.user.compania
            vehiculo.save()
            if vehiculo.estado != estado_anterior:
                _publicar_aviso_cambio_vehiculo(vehiculo, request.user, estado_anterior)
            messages.success(request, f'Carro "{vehiculo.nombre}" actualizado exitosamente.')
            return redirect('vehiculo_hoja_vida', vehiculo_id=vehiculo.id)
        messages.error(request, 'Error al actualizar el carro. Revisa los campos indicados.')
    else:
        form = VehiculoForm(instance=vehiculo, user=request.user)
    return render(request, 'usuarios/vehiculo_editar.html', {
        'vehiculo': vehiculo,
        'form': form,
    })


@login_required
def vehiculo_hoja_vida_view(request, vehiculo_id):
    vehiculo = get_object_or_404(Vehiculo.objects.select_related('compania'), id=vehiculo_id)
    rol = getattr(request.user, 'rol', None)
    puede_ver = request.user.is_superuser or bool(rol and (rol.ver_inventario or rol.ver_mantenimientos))
    if not puede_ver:
        messages.error(request, 'No tienes permiso para acceder a la hoja de vida del carro.')
        return redirect('dashboard')
    if not puede_acceder_inventario_compania(request.user, vehiculo.compania):
        messages.error(request, 'No tienes acceso a carros de esta compañía.')
        return redirect('inventario')

    puede_editar = puede_editar_inventario(request.user)
    puede_registrar_ronda = puede_editar_inventario(request.user) or bool(rol and rol.editar_mantenimientos)
    puede_editar_mantenimientos = request.user.is_superuser or bool(rol and rol.editar_mantenimientos)
    form = VehiculoHojaVidaForm(instance=vehiculo)
    documento_form = VehiculoDocumentacionForm(instance=vehiculo)
    ronda_form = RondaVehiculoForm()
    edit_ronda_form = RondaVehiculoForm(auto_id='id_editar_%s')
    active_tab = request.GET.get('tab') if request.GET.get('tab') in ('datos', 'documentacion', 'rondas') else 'datos'
    accion = request.POST.get('accion') if request.method == 'POST' else ''
    if accion == 'eliminar_mantenimiento':
        if not puede_editar_mantenimientos:
            messages.error(request, 'No tienes permiso para eliminar mantenimientos.')
            return redirect('vehiculo_hoja_vida', vehiculo_id=vehiculo.id)
        filtro_mantenimiento = Q(vehiculo__iexact=vehiculo.nombre)
        if vehiculo.patente:
            filtro_mantenimiento |= Q(vehiculo__iexact=vehiculo.patente)
        mantenimiento = get_object_or_404(Mantenimiento.objects.filter(filtro_mantenimiento), id=request.POST.get('mantenimiento_id'))
        mantenimiento.delete()
        messages.success(request, 'El mantenimiento se eliminó correctamente.')
        return redirect(f"{reverse('vehiculo_hoja_vida', kwargs={'vehiculo_id': vehiculo.id})}?tab=rondas")
    elif accion in ('registrar_ronda', 'editar_ronda', 'eliminar_ronda'):
        active_tab = 'rondas'
        if not puede_registrar_ronda:
            messages.error(request, 'No tienes permiso para registrar rondas de vehículos.')
            return redirect('vehiculo_hoja_vida', vehiculo_id=vehiculo.id)
        ronda = None
        if accion in ('editar_ronda', 'eliminar_ronda'):
            ronda = get_object_or_404(RondaVehiculo, id=request.POST.get('ronda_id'), vehiculo=vehiculo)
        if accion == 'eliminar_ronda':
            ronda.delete()
            messages.success(request, 'La ronda se eliminó correctamente.')
            return redirect(f"{reverse('vehiculo_hoja_vida', kwargs={'vehiculo_id': vehiculo.id})}?tab=rondas")
        if accion == 'editar_ronda':
            edit_ronda_form = RondaVehiculoForm(request.POST, instance=ronda, auto_id='id_editar_%s')
            ronda_post_form = edit_ronda_form
        else:
            ronda_form = RondaVehiculoForm(request.POST)
            ronda_post_form = ronda_form
        if ronda_post_form.is_valid():
            ronda = ronda_post_form.save(commit=False)
            ronda.vehiculo = vehiculo
            if not ronda.pk:
                ronda.registrado_por = request.user
            ronda.save()
            if accion == 'registrar_ronda' and ronda.estado_operativo and vehiculo.estado != ronda.estado_operativo:
                estado_anterior = vehiculo.estado
                vehiculo.estado = ronda.estado_operativo
                vehiculo.save(update_fields=['estado'])
                _publicar_aviso_cambio_vehiculo(vehiculo, request.user, estado_anterior)
            messages.success(request, 'La ronda del carro se guardó correctamente.')
            return redirect(f"{reverse('vehiculo_hoja_vida', kwargs={'vehiculo_id': vehiculo.id})}?tab=rondas")
        messages.error(request, 'No se pudo guardar la ronda. Revisa los campos indicados.')
        form = VehiculoHojaVidaForm(instance=vehiculo)
    elif accion in ('guardar_datos', 'guardar_documentacion'):
        if not puede_editar:
            messages.error(request, 'No tienes permiso para editar la hoja de vida del carro.')
            return redirect('vehiculo_hoja_vida', vehiculo_id=vehiculo.id)
        if accion == 'guardar_datos':
            form = VehiculoHojaVidaForm(request.POST, instance=vehiculo)
            documento_form = VehiculoDocumentacionForm(instance=vehiculo)
            if form.is_valid():
                form.save()
                messages.success(request, 'Las especificaciones y componentes del carro se actualizaron correctamente.')
                return redirect('vehiculo_hoja_vida', vehiculo_id=vehiculo.id)
            messages.error(request, 'No se pudieron guardar las especificaciones. Revisa los campos indicados.')
        else:
            active_tab = 'documentacion'
            documento_form = VehiculoDocumentacionForm(request.POST, request.FILES, instance=vehiculo)
            form = VehiculoHojaVidaForm(instance=vehiculo)
            if documento_form.is_valid():
                archivos_anteriores = {
                    nombre: getattr(vehiculo, nombre)
                    for nombre in ('revision_tecnica_archivo', 'permiso_circulacion_archivo')
                }
                documento_form.save()
                for nombre, archivo_anterior in archivos_anteriores.items():
                    archivo_actual = getattr(vehiculo, nombre)
                    if archivo_anterior and archivo_anterior.name != getattr(archivo_actual, 'name', None):
                        archivo_anterior.delete(save=False)
                messages.success(request, 'La documentación legal se actualizó correctamente.')
                return redirect(f"{reverse('vehiculo_hoja_vida', kwargs={'vehiculo_id': vehiculo.id})}?tab=documentacion")
            messages.error(request, 'No se pudo guardar la documentación. Revisa los campos indicados.')
    elif request.method == 'POST':
        messages.error(request, 'La acción solicitada no es válida.')
        return redirect('vehiculo_hoja_vida', vehiculo_id=vehiculo.id)
    else:
        if request.method != 'POST':
            form = VehiculoHojaVidaForm(instance=vehiculo)

    filtros_vehiculo = Q(vehiculo__iexact=vehiculo.nombre)
    if vehiculo.patente:
        filtros_vehiculo |= Q(vehiculo__iexact=vehiculo.patente)
    mantenimientos = Mantenimiento.objects.filter(
        filtros_vehiculo
    ).select_related('responsable').prefetch_related('archivos').order_by('-fecha')

    hoy = timezone.localdate()
    vencimientos = {}
    for field_name in ('revision_tecnica_vencimiento', 'permiso_circulacion_vencimiento', 'soap_vencimiento', 'seguro_vencimiento'):
        fecha = getattr(vehiculo, field_name)
        dias = (fecha - hoy).days if fecha else None
        vencimientos[field_name] = (
            'Sin fecha' if dias is None else
            'Vencido' if dias < 0 else
            'Vence pronto' if dias <= 30 else
            'Vigente'
        )
    return render(request, 'usuarios/vehiculo_hoja_vida.html', {
        'vehiculo': vehiculo,
        'form': form,
        'documento_form': documento_form,
        'active_tab': active_tab,
        'mantenimientos': mantenimientos,
        'puede_editar': puede_editar,
        'puede_editar_mantenimientos': puede_editar_mantenimientos,
        'puede_registrar_ronda': puede_registrar_ronda,
        'ronda_form': ronda_form,
        'edit_ronda_form': edit_ronda_form,
        'rondas': vehiculo.rondas.select_related('registrado_por').all(),
        'vencimientos': vencimientos,
    })

@login_required
def vehiculo_delete_view(request, vehiculo_id):
    vehiculo = get_object_or_404(Vehiculo, id=vehiculo_id)
    if not puede_editar_inventario(request.user):
        messages.error(request, 'No tienes permiso para realizar esta acción.')
        return redirect_to_previous_page(request, reverse('inventario'))
    if not puede_acceder_inventario_compania(request.user, vehiculo.compania):
        messages.error(request, 'No tienes acceso a carros de esta compañía.')
        return redirect_to_previous_page(request, reverse('inventario'))

    if request.method == 'POST':
        vehiculo_nombre = vehiculo.nombre
        items_asignados = Inventario.objects.filter(asignado_a_vehiculo=vehiculo)
        for item in items_asignados:
            item.asignado_a_vehiculo = None
            item.save()
        vehiculo.delete()
        messages.success(request, f'Carro "{vehiculo_nombre}" eliminado exitosamente.')
    return redirect_to_previous_page(request, reverse('inventario'))

@login_required
def inventario_unassign_view(request, item_id):
    item = get_object_or_404(Inventario, id=item_id)
    if not puede_editar_inventario(request.user):
        messages.error(request, 'No tienes permiso para modificar este ítem.')
        return redirect_to_previous_page(request, reverse('inventario'))
    if not puede_acceder_inventario_compania(request.user, item.compania):
        messages.error(request, 'No tienes acceso al inventario de esta compañía.')
        return redirect_to_previous_page(request, reverse('inventario'))

    if request.method == 'POST':
        form = DevolucionInventarioForm(request.POST, request.FILES)
        if not form.is_valid():
            messages.error(request, f'No se pudo registrar la devolución: {form.errors.as_text()}')
            return redirect_to_previous_page(request, reverse('inventario'))

        with transaction.atomic():
            item_actualizado = Inventario.objects.select_for_update().select_related(
                'asignado_a', 'asignado_a_vehiculo', 'compania'
            ).filter(pk=item.pk).first()
            if not item_actualizado:
                messages.error(request, 'El ítem ya no está disponible para registrar la devolución.')
                return redirect_to_previous_page(request, reverse('inventario'))
            item = item_actualizado
            usuario_anterior = item.asignado_a
            vehiculo_anterior = item.asignado_a_vehiculo
            if not usuario_anterior and not vehiculo_anterior:
                messages.warning(request, f'El ítem "{item.get_nombre_display()}" ya se encontraba en bodega.')
                return redirect_to_previous_page(request, reverse('inventario'))

            item_name = item.get_nombre_display()
            entregado_a = usuario_anterior.get_full_name() if usuario_anterior else f'Carro: {vehiculo_anterior.nombre}'
            devolucion = DevolucionInventario.objects.create(
                item=item,
                compania=item.compania,
                compania_nombre=item.compania.nombre if item.compania else '',
                nombre_item=item_name,
                entregado_a=entregado_a,
                ubicacion_anterior=item.ubicacion,
                ubicacion_retorno=form.cleaned_data['ubicacion_retorno'],
                estado_retorno=form.cleaned_data['estado_retorno'],
                observaciones=form.cleaned_data['observaciones'],
                acta=form.cleaned_data.get('acta') or '',
                realizado_por=request.user,
            )
            for foto in form.cleaned_data.get('fotos', []):
                DevolucionInventarioFoto.objects.create(devolucion=devolucion, archivo=foto)

            item.estado = devolucion.estado_retorno
            item.ubicacion = devolucion.ubicacion_retorno
            item.asignado_a = None
            item.asignado_a_vehiculo = None
            item.save()  # Actualiza el estado, ubicación y elimina el QR al quedar en bodega.

            if usuario_anterior:
                Notificacion.objects.create(
                    usuario=usuario_anterior,
                    mensaje=f"Has devuelto a bodega el equipo: {item_name}.",
                    link="/inventario/"
                )
            messages.success(request, f'Devolución de “{item_name}” registrada; estado: {devolucion.estado_retorno}.')

    return redirect_to_previous_page(request, reverse('inventario'))

@login_required
def inventario_assign_view(request):
    if not puede_editar_inventario(request.user):
        messages.error(request, 'No tienes permiso para realizar esta acción.')
        return redirect_to_previous_page(request, reverse('inventario'))

    if request.method == 'POST':
        tipo_asignacion = request.POST.get('tipo_asignacion', 'usuario') # 'usuario' o 'vehiculo'
        items_nombres = request.POST.getlist('item_a_asignar')
        cantidades = request.POST.getlist('cantidad_a_asignar')

        if not items_nombres or not cantidades:
            messages.error(request, 'Debes seleccionar al menos un ítem válido para asignar.')
            return redirect_to_previous_page(request, reverse('inventario'))

        usuario = None
        vehiculo = None
        compania_objetivo = None

        if tipo_asignacion == 'usuario':
            user_id = request.POST.get('usuario_a_asignar')
            if not user_id:
                messages.error(request, 'Debes seleccionar un usuario para asignar.')
                return redirect_to_previous_page(request, reverse('inventario'))
            usuario = get_object_or_404(Usuario, id=user_id)
            if not usuario.compania:
                messages.error(request, f'El usuario {usuario.get_full_name()} no tiene una compañía asignada.')
                return redirect_to_previous_page(request, reverse('inventario'))
            compania_objetivo = usuario.compania
        else:
            vehiculo_id = request.POST.get('vehiculo_a_asignar')
            if not vehiculo_id:
                messages.error(request, 'Debes seleccionar un carro de bomberos para asignar.')
                return redirect_to_previous_page(request, reverse('inventario'))
            vehiculo = get_object_or_404(Vehiculo, id=vehiculo_id)
            compania_objetivo = vehiculo.compania

        if not puede_acceder_inventario_compania(request.user, compania_objetivo):
            messages.error(request, 'No tienes permiso para administrar inventario de esta compañía.')
            return redirect_to_previous_page(request, reverse('inventario'))

        num_asignados_total = 0
        items_asignados_detalle = []
        errores = []

        for item_nombre, cantidad_str in zip(items_nombres, cantidades):
            try:
                cantidad_a_asignar = int(cantidad_str)
            except (ValueError, TypeError):
                cantidad_a_asignar = 0

            if cantidad_a_asignar <= 0:
                continue

            # Buscar ítems que estén totalmente disponibles (ni asignados a usuario ni a vehículo)
            items_para_asignar = Inventario.objects.filter(
                nombre=item_nombre, 
                asignado_a__isnull=True,
                asignado_a_vehiculo__isnull=True,
                compania=compania_objetivo
            )[:cantidad_a_asignar]

            if not items_para_asignar:
                errores.append(f'No hay ítems de "{Inventario.ITEM_CHOICES_DICT.get(item_nombre, item_nombre)}" disponibles en la {compania_objetivo.nombre}.')
                continue

            if len(items_para_asignar) < cantidad_a_asignar:
                errores.append(f'No había suficientes "{Inventario.ITEM_CHOICES_DICT.get(item_nombre, item_nombre)}". Solo se asignaron {len(items_para_asignar)} de {cantidad_a_asignar}.')

            asignados_de_este_tipo = 0
            for item in items_para_asignar:
                if tipo_asignacion == 'usuario':
                    item.asignado_a = usuario
                else:
                    item.asignado_a_vehiculo = vehiculo
                item.save()
                num_asignados_total += 1
                asignados_de_este_tipo += 1
                
            if asignados_de_este_tipo > 0:
                items_asignados_detalle.append(f"{asignados_de_este_tipo}x {Inventario.ITEM_CHOICES_DICT.get(item_nombre, item_nombre)}")

        if errores:
            for error in errores:
                messages.warning(request, error)

        if num_asignados_total > 0:
            detalle_msg = ", ".join(items_asignados_detalle)
            if tipo_asignacion == 'usuario':
                Notificacion.objects.create(
                    usuario=usuario,
                    mensaje=(
                        f"Se te asignaron {num_asignados_total} equipos nuevos. "
                        "Revisa Inventario para ver el detalle."
                    ),
                    link="/inventario/"
                )
                messages.success(request, f'Se asignaron exitosamente a {usuario.get_full_name()}: {detalle_msg}.')
            else:
                messages.success(request, f'Se asignaron exitosamente al carro {vehiculo.nombre}: {detalle_msg}.')
        elif not errores:
            messages.error(request, 'No se pudo asignar ningún ítem.')
            
    return redirect_to_previous_page(request, reverse('inventario'))

@login_required
def inventario_group_edit_view(request):
    if request.method != 'POST' or not puede_editar_inventario(request.user):
        messages.error(request, 'Acción no permitida.')
        return redirect_to_previous_page(request, reverse('inventario'))

    compania_origen_id = request.POST.get('group_compania') or ''
    if compania_origen_id and not compania_origen_id.isdigit():
        messages.error(request, 'La compañía del grupo no es válida.')
        return redirect_to_previous_page(request, reverse('inventario'))
    compania_origen = Compania.objects.filter(pk=compania_origen_id).first() if compania_origen_id else None
    if compania_origen_id and compania_origen is None:
        messages.error(request, 'La compañía del grupo no existe.')
        return redirect_to_previous_page(request, reverse('inventario'))
    if not puede_acceder_inventario_compania(request.user, compania_origen):
        messages.error(request, 'No tienes acceso al inventario de esta compañía.')
        return redirect_to_previous_page(request, reverse('inventario'))

    form = InventarioGroupEditForm(request.POST, user=request.user)
    if form.is_valid():
        nombre = request.POST.get('group_nombre')
        ubicacion_actual = request.POST.get('group_ubicacion')
        estado_actual = request.POST.get('group_estado')

        with transaction.atomic():
            items_a_actualizar = Inventario.objects.filter(
                asignado_a__isnull=True,
                asignado_a_vehiculo__isnull=True,
                nombre=nombre,
                ubicacion=ubicacion_actual,
                estado=estado_actual,
                compania_id=request.POST.get('group_compania') or None,
                fecha_adquisicion=request.POST.get('group_fecha_adquisicion') or None,
                valor=request.POST.get('group_valor') or None
            )
            items_existentes = list(items_a_actualizar.order_by('id'))
            cantidad_actual = len(items_existentes)
            cantidad_nueva = form.cleaned_data['cantidad']

            if not items_existentes:
                messages.warning(request, 'El grupo ya no existe o fue modificado por otro usuario.')
                return redirect_to_previous_page(request, reverse('inventario'))

            update_data = {
                'nombre': form.cleaned_data['nombre'],
                'ubicacion': form.cleaned_data['ubicacion'],
                'estado': form.cleaned_data['estado']
            }
            compania_nueva = form.cleaned_data.get('compania') or compania_origen
            fecha_nueva = form.cleaned_data.get('fecha_adquisicion') or items_existentes[0].fecha_adquisicion
            valor_nuevo = form.cleaned_data.get('valor')
            if valor_nuevo is None:
                valor_nuevo = items_existentes[0].valor

            update_data.update({
                'compania': compania_nueva,
                'fecha_adquisicion': fecha_nueva,
                'valor': valor_nuevo,
            })
            items_a_actualizar.update(**update_data)

            diferencia = cantidad_nueva - cantidad_actual
            if diferencia > 0:
                Inventario.objects.bulk_create([
                    Inventario(
                        **update_data,
                        agregado_por=request.user,
                    )
                    for _ in range(diferencia)
                ])
            elif diferencia < 0:
                ids_eliminar = [item.id for item in items_existentes[-abs(diferencia):]]
                Inventario.objects.filter(id__in=ids_eliminar).delete()

        messages.success(
            request,
            f'Grupo "{nombre}" actualizado. Cantidad: {cantidad_actual} → {cantidad_nueva} ítems.'
        )
    else:
        messages.error(request, 'Error al actualizar el grupo de ítems. Revisa el formulario.')
    
    return redirect_to_previous_page(request, reverse('inventario'))

@login_required
def inventario_group_delete_view(request):
    if request.method != 'POST' or not puede_editar_inventario(request.user):
        messages.error(request, 'Acción no permitida.')
        return redirect_to_previous_page(request, reverse('inventario'))

    compania_origen_id = request.POST.get('group_compania') or ''
    if compania_origen_id and not compania_origen_id.isdigit():
        messages.error(request, 'La compañía del grupo no es válida.')
        return redirect_to_previous_page(request, reverse('inventario'))
    compania_origen = Compania.objects.filter(pk=compania_origen_id).first() if compania_origen_id else None
    if compania_origen_id and compania_origen is None:
        messages.error(request, 'La compañía del grupo no existe.')
        return redirect_to_previous_page(request, reverse('inventario'))
    if not puede_acceder_inventario_compania(request.user, compania_origen):
        messages.error(request, 'No tienes acceso al inventario de esta compañía.')
        return redirect_to_previous_page(request, reverse('inventario'))

    Inventario.objects.filter(
        asignado_a__isnull=True, 
        nombre=request.POST.get('group_nombre'), 
        ubicacion=request.POST.get('group_ubicacion'), 
        estado=request.POST.get('group_estado'),
        compania_id=request.POST.get('group_compania') or None,
        fecha_adquisicion=request.POST.get('group_fecha_adquisicion') or None,
        valor=request.POST.get('group_valor') or None
    ).delete()
    messages.success(request, f'El grupo de ítems "{request.POST.get("group_nombre")}" ha sido eliminado.')
    return redirect_to_previous_page(request, reverse('inventario'))


@login_required
def inventario_global_delete_view(request):
    if request.method != 'POST' or not puede_gestionar_inventario_global(request.user):
        messages.error(request, 'No tienes permiso para eliminar ítems del inventario global.')
        return redirect_to_previous_page(request, reverse('inventario'))

    nombre = request.POST.get('nombre', '').strip()
    if not nombre:
        messages.error(request, 'No se indicó el ítem que se desea eliminar.')
        return redirect_to_previous_page(request, reverse('inventario'))

    items = Inventario.objects.filter(nombre=nombre)
    cantidad = items.count()
    if cantidad:
        items.delete()
        messages.success(request, f'Se eliminaron {cantidad} ítem(s) de "{nombre}" de todas las compañías.')
    else:
        messages.info(request, f'No se encontraron ítems de "{nombre}" para eliminar.')
    return redirect_to_previous_page(request, reverse('inventario'))

@login_required
def scan_qr_page_view(request):
    if not request.user.is_superuser and not (request.user.rol and request.user.rol.ver_escanear_qr):
        messages.error(request, 'No tienes permiso para usar el Escáner QR.')
        return redirect('dashboard')

    return render(request, 'usuarios/scan_qr.html')

@login_required
def inventario_qr_lookup_view(request):
    if not request.user.is_superuser and not (request.user.rol and request.user.rol.ver_escanear_qr):
        return JsonResponse({'error': 'No tienes permisos para realizar esta acción.'}, status=403)

    qr_content = request.GET.get('qr_content', '')
    item_id = None
    
    # Primero, intentamos extraer el ID del formato "BOMBEROS-ITEM-ID:XX"
    match = re.search(r'BOMBEROS-ITEM-ID:(\d+)', qr_content)
    if match:
        item_id = match.group(1)
    # Si no, asumimos que el contenido del QR es directamente el ID (formato nuevo y más robusto)
    elif qr_content.isdigit():
        item_id = qr_content

    if not item_id:
        return JsonResponse({'error': 'Código QR no válido o no reconocido.'}, status=400)

    try:
        item = Inventario.objects.select_related('asignado_a', 'asignado_a_vehiculo').get(id=item_id)
        if not item.asignado_a and not item.asignado_a_vehiculo:
            return JsonResponse({'error': 'Este ítem está en bodega y no está asignado a ningún voluntario o carro.'}, status=404)

        if item.asignado_a:
            data = {
                'tipo_asignacion': 'usuario',
                'item_nombre': item.get_nombre_display(),
                'usuario_nombre': item.asignado_a.get_full_name(),
                'usuario_foto_url': item.asignado_a.foto_perfil.url if item.asignado_a.foto_perfil else None,
                'usuario_iniciales': f"{item.asignado_a.nombre[0] if item.asignado_a.nombre else ''}{item.asignado_a.apellido[0] if item.asignado_a.apellido else ''}".upper(),
            }
        else:
            data = {
                'tipo_asignacion': 'vehiculo',
                'item_nombre': item.get_nombre_display(),
                'vehiculo_nombre': item.asignado_a_vehiculo.nombre,
                'compania_nombre': item.asignado_a_vehiculo.compania.nombre,
            }
        return JsonResponse(data)
    except Inventario.DoesNotExist:
        return JsonResponse({'error': 'Ítem de inventario no encontrado.'}, status=404)

@login_required
def salidas_terreno_view(request):
    if not request.user.is_superuser and not (request.user.rol and request.user.rol.ver_salidas_terreno):
        messages.error(request, 'No tienes permiso para acceder a Salidas a Terreno.')
        return redirect('dashboard')

    # La vista principal ahora también maneja los errores del formulario de creación
    if request.method == 'POST':
        if not request.user.is_superuser and not (request.user.rol and request.user.rol.editar_salidas_terreno):
            messages.error(request, 'No tienes permiso para registrar salidas.')
            return redirect_to_previous_page(request, reverse('salidas_terreno'))
            
        form = SalidaTerrenoForm(request.POST, user=request.user)
        if form.is_valid():
            with transaction.atomic():
                salida = form.save(commit=False)
                salida.creado_por = request.user
                salida.save()
                form.save_m2m()
                form.save_unit_attendance(salida)
                form.save_operational_record(salida, request.user)
            messages.success(request, f'Salida a terreno por "{salida.motivo}" registrada.')
            return redirect_to_previous_page(request, reverse('salidas_terreno'))
        else:
            messages.error(request, 'Error al registrar la salida. Por favor, revisa el formulario.')
    else:
        form = SalidaTerrenoForm(user=request.user)

    # --- Lógica de Búsqueda y Filtros ---
    query = request.GET.get('q')
    usuario_id = request.GET.get('usuario')
    motivo_filtro = request.GET.get('motivo')
    ordenar_por = request.GET.get('ordenar_por', '-fecha_hora_salida')

    salidas = SalidaTerreno.objects.select_related('personal_a_cargo').prefetch_related(
        'unidades__compania',
        Prefetch(
            'asistencias_unidades',
            queryset=SalidaTerrenoUnidad.objects.select_related('unidad').prefetch_related('asistentes'),
        ),
    ).all()

    if query:
        salidas = salidas.filter(
            Q(motivo__icontains=query) |
            Q(direccion__icontains=query) |
            Q(unidades_involucradas__icontains=query) |
            Q(unidades__nombre__icontains=query) |
            Q(descripcion__icontains=query) |
            Q(personal_a_cargo__nombre__icontains=query) |
            Q(personal_a_cargo__apellido__icontains=query)
        ).distinct()

    if usuario_id:
        salidas = salidas.filter(personal_a_cargo__id=usuario_id)
        
    if motivo_filtro:
        salidas = salidas.filter(motivo=motivo_filtro)

    valid_sorts = ['-fecha_hora_salida', 'fecha_hora_salida', 'motivo', '-motivo']
    if ordenar_por in valid_sorts:
        salidas = salidas.order_by(ordenar_por)

    salidas_page = Paginator(salidas, 10).get_page(request.GET.get('page'))
    salidas = salidas_page.object_list
    pagination_query = request.GET.copy()
    pagination_query.pop('page', None)
    pagination_items = []
    if salidas_page.paginator.num_pages > 1:
        pagination_items.append({
            'kind': 'previous', 'label': '‹',
            'number': salidas_page.previous_page_number() if salidas_page.has_previous() else None,
            'disabled': not salidas_page.has_previous(), 'aria_label': 'Página anterior',
        })
        first_page = max(1, salidas_page.number - 2)
        last_page = min(salidas_page.paginator.num_pages, first_page + 4)
        first_page = max(1, last_page - 4)
        if first_page > 1:
            pagination_items.append({'kind': 'number', 'label': '1', 'number': 1, 'active': False})
            if first_page > 2:
                pagination_items.append({'kind': 'gap', 'label': '…'})
        for page_number in range(first_page, last_page + 1):
            if page_number == 1 and first_page > 1:
                continue
            pagination_items.append({
                'kind': 'number', 'label': str(page_number), 'number': page_number,
                'active': page_number == salidas_page.number,
            })
        if last_page < salidas_page.paginator.num_pages:
            if last_page < salidas_page.paginator.num_pages - 1:
                pagination_items.append({'kind': 'gap', 'label': '…'})
            last_number = salidas_page.paginator.num_pages
            pagination_items.append({
                'kind': 'number', 'label': str(last_number), 'number': last_number, 'active': False,
            })
        pagination_items.append({
            'kind': 'next', 'label': '›',
            'number': salidas_page.next_page_number() if salidas_page.has_next() else None,
            'disabled': not salidas_page.has_next(), 'aria_label': 'Página siguiente',
        })

    usuarios_con_salidas = Usuario.objects.filter(compania__isnull=False, salidas_a_cargo__isnull=False).distinct().order_by('apellido', 'nombre')
    motivos_unicos = SalidaTerreno.objects.values_list('motivo', flat=True).distinct().order_by('motivo')
    unidades_seleccionadas = form['unidades'].value() or []
    unidades_seleccionadas = [str(getattr(unidad, 'pk', unidad)) for unidad in unidades_seleccionadas]
    for salida in salidas:
        detalles_asistencia = list(salida.asistencias_unidades.all())
        salida.detalles_asistencia = detalles_asistencia
        asistencia_visible = {}
        for detalle in detalles_asistencia:
            detalle.asistentes_visibles = _ordenar_voluntarios(usuario for usuario in detalle.asistentes.all() if usuario.compania_id)
            asistencia_visible[str(detalle.unidad_id)] = [usuario.pk for usuario in detalle.asistentes_visibles]
        salida.asistencia_unidades_json = json.dumps(asistencia_visible)
    usuarios_asistencia = [
        {'id': usuario.pk, 'nombre': usuario.nombre_operativo}
        for usuario in Usuario.objects.miembros_activos().only('id', 'nombre', 'apellido', 'clave_radial').order_by('apellido', 'nombre')
    ]
    
    context = {
        'form': form, 
        'unidades_seleccionadas': unidades_seleccionadas,
        'usuarios_asistencia': usuarios_asistencia,
        'salidas': salidas,
        'salidas_page': salidas_page,
        'pagination_query': pagination_query.urlencode(),
        'pagination_items': pagination_items,
        'usuarios_con_salidas': usuarios_con_salidas,
        'motivos_unicos': motivos_unicos
    }
    return render(request, 'usuarios/salidas_terreno.html', context)

@login_required
def salida_terreno_edit_view(request, salida_id):
    salida = get_object_or_404(SalidaTerreno, id=salida_id)
    if not request.user.is_superuser and not (request.user.rol and request.user.rol.editar_salidas_terreno):
        messages.error(request, 'No tienes permiso para editar esta salida.')
        return redirect_to_previous_page(request, reverse('salidas_terreno'))

    if request.method == 'POST':
        form = SalidaTerrenoForm(request.POST, instance=salida, user=request.user)
        if form.is_valid():
            with transaction.atomic():
                form.save()
                form.save_operational_record(salida, request.user)
            messages.success(request, f'Salida por "{salida.motivo}" actualizada exitosamente.')
            return redirect_to_previous_page(request, reverse('salidas_terreno'))
        else:
            messages.error(request, 'Error al actualizar la salida. Revisa el formulario.')
    return redirect_to_previous_page(request, reverse('salidas_terreno'))

@login_required
def salida_terreno_delete_view(request, salida_id):
    salida = get_object_or_404(SalidaTerreno, id=salida_id)
    if not request.user.is_superuser and not (request.user.rol and request.user.rol.editar_salidas_terreno):
        messages.error(request, 'No tienes permiso para eliminar esta salida.')
        return redirect_to_previous_page(request, reverse('salidas_terreno'))

    if request.method == 'POST':
        salida_motivo = salida.motivo
        salida.delete()
        messages.success(request, f'Salida por "{salida_motivo}" eliminada exitosamente.')
    return redirect_to_previous_page(request, reverse('salidas_terreno'))

@login_required
def emergencias_view(request):
    rol = getattr(request.user, 'rol', None)
    puede_ver_emergencias = request.user.is_superuser or bool(rol and rol.ver_emergencias)
    puede_ver_salidas = request.user.is_superuser or bool(rol and rol.ver_salidas_terreno)
    puede_editar_emergencias = request.user.is_superuser or bool(rol and rol.editar_emergencias)
    puede_editar_salidas = request.user.is_superuser or bool(rol and rol.editar_salidas_terreno)
    if not (puede_ver_emergencias or puede_ver_salidas):
        messages.error(request, 'No tienes permiso para acceder a Emergencias y Salidas a Terreno.')
        return redirect('dashboard')

    if request.method == 'POST':
        if request.POST.get('tipo_registro') == 'salida_terreno':
            if not puede_editar_salidas:
                messages.error(request, 'No tienes permiso para registrar salidas a terreno.')
                return redirect_to_previous_page(request, reverse('emergencias'))
            salida_form = SalidaTerrenoForm(request.POST, user=request.user)
            form = EmergenciaForm(user=request.user)
            if salida_form.is_valid():
                with transaction.atomic():
                    salida = salida_form.save(commit=False)
                    salida.creado_por = request.user
                    salida.save()
                    salida_form.save_m2m()
                    salida_form.save_unit_attendance(salida)
                    salida_form.save_operational_record(salida, request.user)
                messages.success(request, f'Salida a terreno por "{salida.motivo}" registrada.')
                return redirect_to_previous_page(request, reverse('emergencias'))
            messages.error(request, 'Error al registrar la salida. Revisa los datos ingresados.')
        else:
            if not puede_editar_emergencias:
                messages.error(request, 'No tienes permiso para registrar emergencias.')
                return redirect_to_previous_page(request, reverse('emergencias'))
            form = EmergenciaForm(request.POST, request.FILES, user=request.user)
            salida_form = SalidaTerrenoForm(user=request.user)
            if form.is_valid():
                with transaction.atomic():
                    emergencia = form.save(commit=False)
                    emergencia.creado_por = request.user
                    emergencia.registro_completado = 'guardar_incompleto' not in request.POST
                    emergencia.save()
                    form.save_m2m()
                    form.save_unit_attendance(emergencia)
                    _registrar_convocados_emergencia(emergencia, reemplazar=True)
                    form.save_operational_record(emergencia, request.user)
                messages.success(request, f'Emergencia "{emergencia.get_tipo_display()}" registrada exitosamente.')
                return redirect_to_previous_page(request, reverse('emergencias'))
            messages.error(request, 'Error al registrar la emergencia. Por favor, revisa el formulario.')
    else:
        form = EmergenciaForm(user=request.user)
        salida_form = SalidaTerrenoForm(user=request.user)

    # --- Lógica de Búsqueda y Filtros ---
    query_emergencias = request.GET.get('em_q')
    tipo_emergencia = request.GET.get('em_tipo')
    fecha_inicio_emergencias = request.GET.get('em_fecha_inicio')
    fecha_fin_emergencias = request.GET.get('em_fecha_fin')
    usuario_emergencias_id = request.GET.get('em_usuario')
    query_salidas = request.GET.get('sal_q')
    fecha_inicio_salidas = request.GET.get('sal_fecha_inicio')
    fecha_fin_salidas = request.GET.get('sal_fecha_fin')
    usuario_salidas_id = request.GET.get('sal_usuario')
    nombre_personal = request.GET.get('nombre_personal', '').strip() if request.user.es_programador else ''
    ordenar_emergencias = request.GET.get('em_ordenar_por', '-fecha_hora_alarma')
    ordenar_salidas = request.GET.get('sal_ordenar_por', '-fecha_hora_salida')

    emergencias = Emergencia.objects.select_related('oficial_a_cargo').prefetch_related(
        'asistentes',
        Prefetch(
            'unidades_asistencia',
            queryset=EmergenciaUnidad.objects.select_related('unidad').prefetch_related('asistentes'),
        ),
    ).all() if puede_ver_emergencias else Emergencia.objects.none()

    salidas = SalidaTerreno.objects.select_related('personal_a_cargo').prefetch_related(
        'unidades__compania',
        Prefetch(
            'asistencias_unidades',
            queryset=SalidaTerrenoUnidad.objects.select_related('unidad').prefetch_related('asistentes'),
        ),
    ).all() if puede_ver_salidas else SalidaTerreno.objects.none()

    if query_emergencias:
        emergencias = emergencias.filter(
            Q(direccion__icontains=query_emergencias) |
            Q(descripcion__icontains=query_emergencias) |
            Q(unidades_despachadas__icontains=query_emergencias)
        )
    
    if tipo_emergencia == 'salida_terreno':
        emergencias = Emergencia.objects.none()
    elif tipo_emergencia:
        emergencias = emergencias.filter(tipo=tipo_emergencia)
    
    if fecha_inicio_emergencias:
        emergencias = emergencias.filter(fecha_hora_alarma__gte=fecha_inicio_emergencias)
        
    if fecha_fin_emergencias:
        emergencias = emergencias.filter(fecha_hora_alarma__lte=f"{fecha_fin_emergencias} 23:59:59")

    if query_salidas:
        salidas = salidas.filter(
            Q(motivo__icontains=query_salidas) | Q(direccion__icontains=query_salidas) |
            Q(unidades_involucradas__icontains=query_salidas) | Q(unidades__nombre__icontains=query_salidas) |
            Q(descripcion__icontains=query_salidas) | Q(personal_a_cargo__nombre__icontains=query_salidas) |
            Q(personal_a_cargo__apellido__icontains=query_salidas)
        ).distinct()
    if tipo_emergencia and tipo_emergencia != 'salida_terreno':
        salidas = SalidaTerreno.objects.none()
    if fecha_inicio_salidas:
        salidas = salidas.filter(fecha_hora_salida__gte=fecha_inicio_salidas)
    if fecha_fin_salidas:
        salidas = salidas.filter(fecha_hora_salida__lte=f"{fecha_fin_salidas} 23:59:59")
    if usuario_salidas_id:
        salidas = salidas.filter(personal_a_cargo__id=usuario_salidas_id)

    if usuario_emergencias_id:
        emergencias = emergencias.filter(
            Q(oficial_a_cargo__id=usuario_emergencias_id) |
            Q(registros_operativos__obac_voluntario_id=usuario_emergencias_id)
        ).distinct()

    if nombre_personal:
        emergencias = emergencias.alias(
            _nombre_asistente_directo=Concat('asistentes__nombre', Value(' '), 'asistentes__apellido'),
            _nombre_asistente_unidad=Concat('unidades_asistencia__asistentes__nombre', Value(' '), 'unidades_asistencia__asistentes__apellido'),
            _nombre_oficial=Concat('oficial_a_cargo__nombre', Value(' '), 'oficial_a_cargo__apellido'),
        ).filter(
            Q(_nombre_asistente_directo__icontains=nombre_personal) |
            Q(_nombre_asistente_unidad__icontains=nombre_personal) |
            Q(_nombre_oficial__icontains=nombre_personal)
        ).distinct()

    valid_sorts = ['-fecha_hora_alarma', 'fecha_hora_alarma', 'tipo', '-tipo']
    if ordenar_emergencias in valid_sorts:
        emergencias = emergencias.order_by(ordenar_emergencias)

    usuarios_con_emergencias = Usuario.objects.filter(
        Q(compania__isnull=False, emergencias_a_cargo__isnull=False) |
        Q(compania__isnull=False, salidas_a_cargo__isnull=False)
    ).distinct().order_by('apellido', 'nombre')

    unidades_disponibles = list(form.fields['unidades'].queryset)
    unidades_por_nombre = {}
    unidades_por_id = {unidad.pk: unidad for unidad in unidades_disponibles}
    for unidad in unidades_disponibles:
        unidades_por_nombre.setdefault(unidad.nombre.strip().casefold(), []).append(unidad.pk)

    registros_por_emergencia = {}
    for registro in RegistroOperativo.objects.filter(emergencia__in=emergencias).select_related('maquinista', 'obac_voluntario').prefetch_related('unidades_asignadas__asistentes').order_by('-creado_en', '-pk'):
        registros_por_emergencia.setdefault(registro.emergencia_id, registro)
    oficiales_por_nombre = {}
    for usuario in Usuario.objects.miembros_activos().only('id', 'nombre', 'apellido', 'clave_radial'):
        for nombre in (usuario.nombre_operativo, usuario.get_full_name()):
            clave_nombre = re.sub(r'\s+', ' ', nombre).strip().casefold()
            oficiales_por_nombre.setdefault(clave_nombre, {})[usuario.pk] = usuario

    for emergencia in emergencias:
        emergencia.registro_operativo = registros_por_emergencia.get(emergencia.pk)
        emergencia.oficial_visible = emergencia.oficial_a_cargo or getattr(emergencia.registro_operativo, 'obac_voluntario', None)
        if not emergencia.oficial_visible:
            obac_texto = getattr(emergencia.registro_operativo, 'obac', '') or ''
            if not obac_texto:
                match_obac = re.search(r'^\s*OBAC:\s*(.*?)\s*$', emergencia.descripcion or '', flags=re.IGNORECASE | re.MULTILINE)
                obac_texto = match_obac.group(1) if match_obac else ''
            coincidencias = list(oficiales_por_nombre.get(re.sub(r'\s+', ' ', obac_texto).strip().casefold(), {}).values())
            if len(coincidencias) == 1:
                emergencia.oficial_visible = coincidencias[0]
        # Asistentes guardados antes de la asistencia por unidad quedan como
        # asistencia histórica sin carro asignado.
        emergencia.asistencia_anterior = _ordenar_voluntarios(usuario for usuario in emergencia.asistentes.all() if usuario.compania_id)
        detalles = list(emergencia.unidades_asistencia.all())
        emergencia.detalles_unidades = detalles
        for detalle in detalles:
            detalle.asistentes_visibles = _ordenar_voluntarios(usuario for usuario in detalle.asistentes.all() if usuario.compania_id)
        asistencia = {
            str(detalle.unidad_id): [usuario.pk for usuario in detalle.asistentes_visibles]
            for detalle in detalles
        }
        unidades_ids = [detalle.unidad_id for detalle in detalles]
        registro = emergencia.registro_operativo
        if registro:
            for detalle in registro.unidades_asignadas.all():
                if detalle.unidad_id not in unidades_ids:
                    unidades_ids.append(detalle.unidad_id)
                if not asistencia.get(str(detalle.unidad_id)):
                    asistencia[str(detalle.unidad_id)] = list(detalle.asistentes.values_list('pk', flat=True))
        for nombre in (emergencia.unidades_despachadas or '').replace(';', ',').split(','):
            coincidencias = unidades_por_nombre.get(nombre.strip().casefold(), [])
            if len(coincidencias) == 1 and coincidencias[0] not in unidades_ids:
                unidades_ids.append(coincidencias[0])
                asistencia[str(coincidencias[0])] = []
        emergencia.unidades_ids = unidades_ids
        emergencia.unidades_sin_asistencia = [
            unidades_por_id[unidad_id].nombre
            for unidad_id in unidades_ids
            if unidad_id in unidades_por_id
        ] if not detalles else []
        emergencia.asistencia_unidades_json = json.dumps(asistencia)

    for salida in salidas:
        salida.detalles_asistencia = list(salida.asistencias_unidades.all())
        for detalle in salida.detalles_asistencia:
            detalle.asistentes_visibles = _ordenar_voluntarios(usuario for usuario in detalle.asistentes.all() if usuario.compania_id)

    if ordenar_salidas not in {'-fecha_hora_salida', 'fecha_hora_salida'}:
        ordenar_salidas = '-fecha_hora_salida'
    salidas_page = Paginator(salidas.order_by(ordenar_salidas), 10).get_page(request.GET.get('salida_page'))

    unidades_seleccionadas = form['unidades'].value() or []
    unidades_seleccionadas = [str(getattr(unidad, 'pk', unidad)) for unidad in unidades_seleccionadas]
    salida_unidades_seleccionadas = salida_form['unidades'].value() or []
    salida_unidades_seleccionadas = [str(getattr(unidad, 'pk', unidad)) for unidad in salida_unidades_seleccionadas]
    usuarios_asistencia = [
        {'id': usuario.pk, 'nombre': usuario.nombre_operativo}
        for usuario in Usuario.objects.miembros_activos().only('id', 'nombre', 'apellido', 'clave_radial').order_by('apellido', 'nombre')
    ]

    context = {
        'form': form,
        'salida_form': salida_form,
        'tipo_registro_actual': request.POST.get('tipo_registro') or ('emergencia' if puede_editar_emergencias else 'salida_terreno'),
        'puede_ver_emergencias': puede_ver_emergencias,
        'puede_ver_salidas': puede_ver_salidas,
        'puede_editar_emergencias': puede_editar_emergencias,
        'puede_editar_salidas': puede_editar_salidas,
        'emergencias': emergencias,
        'salidas_page': salidas_page,
        'usuarios_con_emergencias': usuarios_con_emergencias,
        'nombre_personal_filtro': nombre_personal,
        'vista_actual': request.GET.get('vista') if request.GET.get('vista') in {'emergencias', 'salidas'} else ('emergencias' if puede_ver_emergencias else 'salidas'),
        'unidades_seleccionadas': unidades_seleccionadas,
        'salida_unidades_seleccionadas': salida_unidades_seleccionadas,
        'usuarios_asistencia': usuarios_asistencia,
    }
    return render(request, 'usuarios/emergencias.html', context)

@login_required
def emergencia_edit_view(request, emergencia_id):
    emergencia = get_object_or_404(Emergencia, id=emergencia_id)
    if not request.user.is_superuser and not (request.user.rol and request.user.rol.editar_emergencias):
        messages.error(request, 'No tienes permiso para editar esta emergencia.')
        return redirect_to_previous_page(request, reverse('emergencias'))

    registro_operativo = RegistroOperativo.objects.filter(emergencia=emergencia).select_related('maquinista', 'obac_voluntario').prefetch_related('unidades_asignadas__asistentes').order_by('-creado_en', '-pk').first()
    detalles_emergencia = list(EmergenciaUnidad.objects.filter(emergencia=emergencia).prefetch_related('asistentes'))
    asistencia_guardada = {
        str(detalle.unidad_id): list(detalle.asistentes.values_list('pk', flat=True))
        for detalle in detalles_emergencia
    }
    unidades_guardadas = list(dict.fromkeys(detalle.unidad_id for detalle in detalles_emergencia))
    if registro_operativo:
        for detalle in registro_operativo.unidades_asignadas.all():
            if detalle.unidad_id not in unidades_guardadas:
                unidades_guardadas.append(detalle.unidad_id)
            if not asistencia_guardada.get(str(detalle.unidad_id)):
                asistencia_guardada[str(detalle.unidad_id)] = list(detalle.asistentes.values_list('pk', flat=True))
    unidades_por_nombre = {}
    for unidad in Vehiculo.objects.all().only('id', 'nombre'):
        unidades_por_nombre.setdefault(unidad.nombre.strip().casefold(), []).append(unidad.pk)
    for nombre in (emergencia.unidades_despachadas or '').replace(';', ',').split(','):
        coincidencias = unidades_por_nombre.get(nombre.strip().casefold(), [])
        if len(coincidencias) == 1 and coincidencias[0] not in unidades_guardadas:
            unidades_guardadas.append(coincidencias[0])
            asistencia_guardada[str(coincidencias[0])] = []
    descripcion_inicial = emergencia.descripcion or ''
    oficial_inicial = emergencia.oficial_a_cargo_id or (registro_operativo.obac_voluntario_id if registro_operativo else None)
    apoyos_legacy = []
    novedades_legacy = ''
    lineas_descripcion = descripcion_inicial.splitlines()
    lineas_detalle = []
    apoyo_choices = dict(RegistroOperativo.APOYO_CHOICES)
    apoyo_por_etiqueta = {etiqueta.casefold(): clave for clave, etiqueta in RegistroOperativo.APOYO_CHOICES}
    for linea in lineas_descripcion:
        limpio = linea.strip()
        if limpio.casefold().startswith('apoyos:'):
            valores = limpio.split(':', 1)[1]
            for valor in valores.split(','):
                valor = valor.strip()
                clave = valor if valor in apoyo_choices else apoyo_por_etiqueta.get(valor.casefold())
                if clave and clave not in apoyos_legacy:
                    apoyos_legacy.append(clave)
        elif limpio.casefold() == 'sin novedad':
            novedades_legacy = limpio
        else:
            lineas_detalle.append(linea)
    descripcion_inicial = '\n'.join(lineas_detalle).strip()
    if registro_operativo and registro_operativo.informe:
        descripcion_inicial = registro_operativo.informe
    apoyos_iniciales = list(registro_operativo.instituciones_apoyo or []) if registro_operativo and registro_operativo.instituciones_apoyo else apoyos_legacy
    novedades_iniciales = (registro_operativo.novedades_unidad or '').strip() if registro_operativo else ''
    if not novedades_iniciales:
        novedades_iniciales = novedades_legacy
    linea_obac = re.search(r'^\s*OBAC:\s*(.*?)\s*$', descripcion_inicial, flags=re.IGNORECASE | re.MULTILINE)
    if linea_obac:
        nombre_obac = re.sub(r'\s+', ' ', linea_obac.group(1)).strip().casefold()
        miembros = Usuario.objects.miembros_activos()
        if not oficial_inicial:
            coincidencias = []
            for usuario in miembros:
                nombres = {
                    re.sub(r'\s+', ' ', usuario.nombre_operativo).strip().casefold(),
                    re.sub(r'\s+', ' ', usuario.get_full_name()).strip().casefold(),
                }
                if nombre_obac in nombres:
                    coincidencias.append(usuario)
            if len(coincidencias) == 1:
                oficial_inicial = coincidencias[0].pk
        oficial_actual = Usuario.objects.filter(pk=oficial_inicial).first() if oficial_inicial else None
        if oficial_actual and nombre_obac in {
            re.sub(r'\s+', ' ', oficial_actual.nombre_operativo).strip().casefold(),
            re.sub(r'\s+', ' ', oficial_actual.get_full_name()).strip().casefold(),
        }:
            descripcion_inicial = re.sub(r'^\s*OBAC:\s*.*?\s*$', '', descripcion_inicial, count=1, flags=re.IGNORECASE | re.MULTILINE).strip()

    initial = {
        'unidades': unidades_guardadas,
        'asistencia_unidades': json.dumps(asistencia_guardada),
        'descripcion': descripcion_inicial,
        'oficial_a_cargo': oficial_inicial,
        'instituciones_apoyo': apoyos_iniciales,
        'apoyo_otro_cuerpo': registro_operativo.apoyo_otro_cuerpo if registro_operativo else '',
        'apoyo_otros': registro_operativo.apoyo_otros if registro_operativo else '',
        'novedades_unidad': novedades_iniciales,
    }
    if request.method == 'POST':
        form = EmergenciaForm(request.POST, request.FILES, instance=emergencia, user=request.user)
        if form.is_valid():
            with transaction.atomic():
                emergencia = form.save(commit=False)
                if 'guardar_completo' in request.POST:
                    emergencia.registro_completado = True
                elif 'guardar_incompleto' in request.POST:
                    emergencia.registro_completado = False
                emergencia.save()
                form.save_m2m()
                form.save_unit_attendance(emergencia)
                _registrar_convocados_emergencia(emergencia)
                form.save_operational_record(emergencia, request.user)
            messages.success(request, f'Emergencia "{emergencia.get_tipo_display()}" actualizada exitosamente.')
            return redirect(f'{reverse("emergencias")}?vista=emergencias')
    else:
        form = EmergenciaForm(instance=emergencia, initial=initial, user=request.user)

    unidades_iniciales = request.POST.getlist('unidades') if request.method == 'POST' else unidades_guardadas
    usuarios_asistencia = [
        {'id': usuario.pk, 'nombre': usuario.nombre_operativo}
        for usuario in Usuario.objects.miembros_activos().only('id', 'nombre', 'apellido', 'clave_radial').order_by('apellido', 'nombre')
    ]
    asistencia_para_script = request.POST.get('asistencia_unidades') or json.dumps(asistencia_guardada)
    try:
        asistencia_para_script = json.loads(asistencia_para_script)
    except (TypeError, ValueError):
        asistencia_para_script = asistencia_guardada
    return render(request, 'usuarios/editar_emergencia.html', {
        'form': form,
        'emergencia': emergencia,
        'unidades_iniciales': unidades_iniciales,
        'usuarios_asistencia': usuarios_asistencia,
        'asistencia_inicial': asistencia_para_script,
    })

@login_required
def emergencia_delete_view(request, emergencia_id):
    emergencia = get_object_or_404(Emergencia, id=emergencia_id)
    if not request.user.is_superuser and not (request.user.rol and request.user.rol.editar_emergencias):
        messages.error(request, 'No tienes permiso para eliminar esta emergencia.')
        return redirect_to_previous_page(request, reverse('emergencias'))

    if request.method == 'POST':
        emergencia_tipo = emergencia.get_tipo_display()
        emergencia.delete()
        messages.success(request, f'Emergencia tipo "{emergencia_tipo}" eliminada exitosamente.')
    return redirect_to_previous_page(request, reverse('emergencias'))

def enviar_email_capacitacion(capacitacion, usuarios, accion="invitado al"):
    emails = [u.email for u in usuarios if u.email]
    if not emails:
        return
    
    from django.utils import timezone
    fecha_str = timezone.localtime(capacitacion.fecha_inicio).strftime('%d/%m/%Y %H:%M')
    from django.conf import settings
    
    html_message = f'''
    <!DOCTYPE html>
    <html>
    <head><meta charset="UTF-8"></head>
    <body style="margin:0; padding:0; background-color:#f4f4f7; font-family: 'Segoe UI', Tahoma, Geneva, Verdana, sans-serif;">
        <table width="100%" cellpadding="0" cellspacing="0" style="background-color:#f4f4f7; padding: 40px 0;">
            <tr>
                <td align="center">
                    <table width="500" cellpadding="0" cellspacing="0" style="background:#ffffff; border-radius:12px; overflow:hidden; box-shadow: 0 4px 20px rgba(0,0,0,0.08);">
                        <tr>
                            <td style="background: linear-gradient(135deg, #dc3545, #c82333); padding: 30px 40px; text-align: center;">
                                <img src="https://www.sigbomberosmulchen.cl/media/logos_companias/Compania_general.png" alt="Logo Bomberos" style="max-width: 100px; border-radius: 8px; margin-bottom: 10px;">
                                <h2 style="color:#ffffff; margin: 10px 0 0 0; font-size: 20px; font-weight: 600;">Cuerpo de Bomberos de Mulchén</h2>
                            </td>
                        </tr>
                        <tr>
                            <td style="padding: 40px;">
                                <h1 style="color:#212529; font-size: 22px; text-align: center; margin: 0 0 10px 0;">Notificación de {capacitacion.tipo_actividad}</h1>
                                <p style="color:#6c757d; font-size: 15px; text-align: center; margin: 0 0 30px 0; line-height: 1.6;">
                                    Estimado miembro, has sido <strong>{accion}</strong> {capacitacion.tipo_actividad.lower()}: <br>
                                    <strong style="color: #212529; font-size: 18px;">{capacitacion.nombre}</strong>
                                </p>
                                
                                <div style="background: #f8f9fa; border-left: 4px solid #dc3545; padding: 15px 20px; margin-bottom: 25px;">
                                    <p style="margin: 0 0 10px 0; font-size: 14px; color: #495057;"><strong>📅 Fecha y Hora:</strong> {fecha_str}</p>
                                    <p style="margin: 0 0 10px 0; font-size: 14px; color: #495057;"><strong>📍 Lugar:</strong> {capacitacion.lugar}</p>
                                    <p style="margin: 0; font-size: 14px; color: #495057;"><strong>👨‍🏫 Instructor:</strong> {capacitacion.instructor}</p>
                                </div>
                                
                                <p style="color:#6c757d; font-size: 14px; margin: 0; line-height: 1.6;">
                                    <strong>Descripción:</strong><br>
                                    {capacitacion.descripcion if capacitacion.descripcion else 'Sin descripción detallada.'}
                                </p>
                            </td>
                        </tr>
                        <tr>
                            <td style="background:#f8f9fa; padding: 20px 40px; text-align: center; border-top: 1px solid #e9ecef;">
                                <p style="color:#adb5bd; font-size: 12px; margin: 0;">
                                    Sistema de Gestión de Bomberos &copy; 2026<br>
                                    Este es un correo automático, por favor no responder.
                                </p>
                            </td>
                        </tr>
                    </table>
                </td>
            </tr>
        </table>
    </body>
    </html>
    '''
    try:
        from django.core.mail import EmailMultiAlternatives
        msg = EmailMultiAlternatives(
            subject=f"Notificación: {capacitacion.nombre}",
            body=f"Has sido {accion} {capacitacion.tipo_actividad}: {capacitacion.nombre}. Fecha: {fecha_str}",
            from_email=settings.DEFAULT_FROM_EMAIL,
            to=[],
            bcc=emails
        )
        msg.attach_alternative(html_message, "text/html")
        msg.send(fail_silently=True)
    except Exception as e:
        print(f"Error al enviar correo de capacitacion: {e}")

@login_required
def malla_curricular_view(request):
    rol = getattr(request.user, 'rol', None)
    puede_ver = bool(
        request.user.is_superuser
        or request.user.is_staff
        or (rol and (rol.ver_malla_curricular or rol.editar_malla_curricular))
    )
    puede_editar = bool(
        request.user.is_superuser
        or request.user.is_staff
        or (rol and rol.editar_malla_curricular)
    )
    if not puede_ver:
        messages.error(request, 'No tienes permiso para ver la malla curricular.')
        return redirect('dashboard')

    if request.method == 'POST':
        if not puede_editar:
            messages.error(request, 'No tienes permiso para modificar la malla curricular.')
            return redirect_to_previous_page(request, reverse('malla_curricular'))
        ramo = get_object_or_404(CursoMalla, pk=request.POST.get('ramo_id'))
        if not ramo.activo:
            messages.error(request, 'Este curso está desactivado y ya no admite cambios de inscripción. Su historial se conserva.')
            return redirect_to_previous_page(request, reverse('malla_curricular'))
        usuarios_validos = Usuario.objects.all()
        ids_seleccionados = [
            int(user_id) for user_id in request.POST.getlist('usuarios')
            if user_id.isdigit()
        ]
        ramo.usuarios.set(usuarios_validos.filter(id__in=ids_seleccionados))
        messages.success(request, f'Se actualizaron los voluntarios de “{ramo.nombre}”.')
        return redirect_to_previous_page(request, reverse('malla_curricular'))

    usuarios = list(
        Usuario.objects.all().select_related('compania').order_by('apellido', 'nombre')
    ) if puede_editar else []
    usuarios_json = [
        {
            'id': usuario.id,
            'nombre': usuario.nombre_operativo,
            'compania': usuario.compania.nombre if usuario.compania else 'Sin compañía',
        }
        for usuario in usuarios
    ]

    definiciones_niveles = [
        ('Nivel postulante', 'postulante'),
        ('Nivel inicial', 'inicial'),
        ('Nivel operativo', 'operativo'),
        ('Nivel profesional', 'profesional'),
        ('Cursos complementarios', 'complementario'),
    ]
    niveles = []
    for nombre, estilo in definiciones_niveles:
        ramos = list(
            CursoMalla.objects.filter(nivel=nombre)
            .prefetch_related(Prefetch(
                'usuarios',
                queryset=Usuario.objects.select_related('compania').order_by('apellido', 'nombre'),
            ))
            .order_by('orden', 'nombre')
        )
        for ramo in ramos:
            ramo.usuarios_actuales = list(ramo.usuarios.all())
            ramo.usuario_inscrito = any(
                usuario.id == request.user.id for usuario in ramo.usuarios_actuales
            )
            ramo.usuarios_actuales_json = json.dumps(
                [usuario.id for usuario in ramo.usuarios_actuales]
            )
        niveles.append({
            'nombre': nombre,
            'estilo': estilo,
            'ramos': ramos,
            'total_inscritos': sum(len(ramo.usuarios_actuales) for ramo in ramos),
        })

    return render(request, 'usuarios/malla_curricular.html', {
        'niveles': niveles,
        'usuarios_json': usuarios_json,
        'total_usuarios': Usuario.objects.count(),
        'total_ramos': CursoMalla.objects.filter(activo=True).count(),
        'puede_editar_malla': puede_editar,
    })

def capacitaciones_view(request):
    if not request.user.is_superuser and not (request.user.rol and request.user.rol.ver_capacitaciones):
        messages.error(request, 'No tienes permiso para acceder a Cursos.')
        return redirect('dashboard')

    if request.method == 'POST':
        if not request.user.is_superuser and not (request.user.rol and request.user.rol.editar_capacitaciones):
            messages.error(request, 'No tienes permiso para registrar capacitaciones.')
            return redirect_to_previous_page(request, reverse('capacitaciones'))
            
        form = CapacitacionForm(request.POST, request.FILES)
        if form.is_valid():
            capacitacion = form.save(commit=False)
            capacitacion.creado_por = request.user
            if capacitacion.tipo_actividad == 'Curso' and capacitacion.curso_malla_id:
                capacitacion.abonable_al_registrar = capacitacion.curso_malla.abonable
            elif capacitacion.clave_citacion_curso:
                capacitacion.abonable_al_registrar = _catalogo_abonable('clave_citacion', capacitacion.clave_citacion_curso)
            else:
                capacitacion.abonable_al_registrar = _catalogo_abonable('tipo_actividad', capacitacion.tipo_actividad)
            capacitacion.save()
            form.save_m2m()

            enviar_invitacion = request.POST.get('enviar_invitacion') == 'on'
            audiencia = request.POST.get('audiencia', 'general')
            if audiencia == 'especificos':
                convocados_ids = set(capacitacion.asistentes.values_list('pk', flat=True))
            else:
                convocados_ids = _convocados_de_companias(
                    capacitacion.companias_invitadas.values_list('pk', flat=True),
                    capacitacion.asistentes.values_list('pk', flat=True) if not capacitacion.companias_invitadas.exists() else (),
                )
            capacitacion.convocados.set(convocados_ids)
            if enviar_invitacion:
                if audiencia == 'general':
                    usuarios_a_notificar = Usuario.objects.filter(
                        is_active=True,
                        compania__in=capacitacion.companias_invitadas.all()
                    ) if capacitacion.companias_invitadas.exists() else Usuario.objects.none()
                else:
                    usuarios_a_notificar = capacitacion.asistentes.filter(compania__isnull=False)

                notificaciones = []
                for usuario in usuarios_a_notificar:
                    mensaje = f"Has sido invitado/a a {capacitacion.get_tipo_actividad_display().lower()}: {capacitacion.nombre}."
                    if capacitacion.cupos:
                        mensaje += f" ¡Cupos limitados ({capacitacion.cupos})!"
                    notificaciones.append(Notificacion(usuario=usuario, mensaje=mensaje, link='/capacitaciones/'))

                if notificaciones:
                    Notificacion.objects.bulk_create(notificaciones)
                    enviar_email_capacitacion(capacitacion, usuarios_a_notificar, accion='invitado/a a')
                    messages.success(request, f'{capacitacion.get_tipo_actividad_display()} "{capacitacion.nombre}" creado/a y se notificó a {len(notificaciones)} usuarios.')
                else:
                    messages.success(request, f'{capacitacion.get_tipo_actividad_display()} "{capacitacion.nombre}" creada; no hubo destinatarios para notificar.')
            else:
                messages.success(request, f'{capacitacion.get_tipo_actividad_display()} "{capacitacion.nombre}" creada exitosamente.')

            tab = 'cursos' if capacitacion.tipo_actividad == 'Curso' else 'actividades'
            return redirect_to_previous_page(request, f"{reverse('capacitaciones')}?tab={tab}")
        messages.error(request, 'No se pudo guardar la actividad. Revisa los campos marcados.')
    else:
        form = CapacitacionForm()
    
    # Lógica de Visibilidad: Superusuarios y Editores ven todo. 
    # Los demás solo ven los cursos de su compañía o a los que están invitados.
    if request.user.is_superuser or (request.user.rol and request.user.rol.editar_capacitaciones):
        capacitaciones = Capacitacion.objects.all()
    else:
        if request.user.compania:
            capacitaciones = Capacitacion.objects.filter(
                Q(creado_por=request.user) | Q(asistentes=request.user) |
                Q(companias_invitadas=request.user.compania)
            ).distinct()
        else:
            capacitaciones = Capacitacion.objects.filter(
                Q(creado_por=request.user) | Q(asistentes=request.user)
            ).distinct()

    capacitaciones = capacitaciones.select_related('curso_malla', 'facilitador').prefetch_related(
        Prefetch(
            'asistentes',
            queryset=Usuario.objects.filter(compania__isnull=False).select_related('compania'),
            to_attr='asistentes_visibles',
        ),
    )

    reuniones = list(
        capacitaciones.filter(tipo_actividad='Reunión')
        .prefetch_related('companias_invitadas')
        .order_by('-fecha_inicio')
    )
    for reunion in reuniones:
        companias_participantes = {compania.id: compania for compania in reunion.companias_invitadas.all()}
        if not companias_participantes:
            companias_participantes = {
                asistente.compania_id: asistente.compania
                for asistente in reunion.asistentes_visibles
                if asistente.compania_id and asistente.compania
            }
        reunion.companias_asistentes = sorted(companias_participantes.values(), key=lambda compania: compania.nombre.lower())
        reunion.companias_filtro_ids = ','.join(str(compania_id) for compania_id in companias_participantes)
    actividades_internas = list(
        capacitaciones.exclude(tipo_actividad__in=['Curso', 'Reunión'])
        .prefetch_related('companias_invitadas')
        .select_related('creado_por__compania')
    )
    for actividad in actividades_internas:
        companias_actividad = {compania.id: compania for compania in actividad.companias_invitadas.all()}
        if not companias_actividad:
            companias_actividad = {
                asistente.compania_id: asistente.compania
                for asistente in actividad.asistentes_visibles
                if asistente.compania_id and asistente.compania
            }
        actividad.companias_actividad = sorted(companias_actividad.values(), key=lambda compania: compania.nombre.lower())
        actividad.companias_filtro_ids = ','.join(str(compania_id) for compania_id in companias_actividad)
    companias = Compania.objects.all().order_by('nombre')
    usuarios_info = list(Usuario.objects.miembros_activos().values('id', 'compania_id'))
    usuarios_companias = {u['id']: u['compania_id'] for u in usuarios_info}

    # --- Lista de Abono (asistencia y abono) ---
    hoy_abono = timezone.localdate()
    periodo_abono_filtro = request.GET.get('periodo_abono', 'anio')
    if periodo_abono_filtro not in {'anio', 'historico'}:
        periodo_abono_filtro = 'anio'
    fecha_inicio_solicitada = parse_date(request.GET.get('fecha_inicio', ''))
    fecha_fin_solicitada = parse_date(request.GET.get('fecha_fin', ''))
    fecha_inicio_filtro = fecha_inicio_solicitada.isoformat() if fecha_inicio_solicitada else ''
    fecha_fin_filtro = fecha_fin_solicitada.isoformat() if fecha_fin_solicitada else ''
    if periodo_abono_filtro == 'anio':
        fecha_inicio_filtro = fecha_inicio_filtro or f'{hoy_abono.year}-01-01'
        fecha_fin_filtro = fecha_fin_filtro or hoy_abono.isoformat()
    compania_filtro = request.GET.get('compania', '')
    estado_abono_filtro = request.GET.get('estado_abono', '')
    busqueda_abono_filtro = request.GET.get('buscar_abono', '').strip()
    rol_nombre_abono = getattr(getattr(request.user, 'rol', None), 'nombre', '').strip().casefold()
    puede_ver_rut_abono = bool(
        request.user.is_superuser or request.user.is_staff or
        rol_nombre_abono in {'admin', 'administrador'} or
        (getattr(request.user, 'rol', None) and request.user.rol.ver_rut_voluntarios)
    )

    usuarios_abono = Usuario.objects.miembros_activos().select_related('compania')
    detalle_usuario_id = request.GET.get('detalle_usuario', '')
    if detalle_usuario_id.isdigit():
        usuarios_abono = usuarios_abono.filter(pk=detalle_usuario_id)
    if compania_filtro and compania_filtro.isdigit():
        usuarios_abono = usuarios_abono.filter(compania_id=compania_filtro)

    estado_abono_actual = EstadoVoluntario.objects.filter(voluntario_id=OuterRef('pk')).order_by('-fecha', '-creado_en', '-id').values('estado')[:1]
    lista_abono = usuarios_abono.annotate(estado_actual=Subquery(estado_abono_actual)).order_by('apellido', 'nombre')
    if estado_abono_filtro in {'aspirante', 'voluntario'}:
        lista_abono = lista_abono.filter(estado_actual=estado_abono_filtro)
    if busqueda_abono_filtro:
        busqueda_q = Q()
        for palabra in busqueda_abono_filtro.split():
            coincidencia_palabra = Q(nombre__icontains=palabra) | Q(apellido__icontains=palabra) | Q(clave_radial__icontains=palabra)
            if puede_ver_rut_abono:
                coincidencia_palabra |= Q(rut__icontains=palabra)
            busqueda_q &= coincidencia_palabra
        lista_abono = lista_abono.filter(busqueda_q)
    filas_abono = list(lista_abono)
    ids_abono = {usuario.pk for usuario in filas_abono}

    categorias_abono = (
        'emergencias', 'citaciones', 'reuniones', 'ejercicios', 'academias', 'campanas',
        'servicios_especiales', 'cursos_malla', 'salidas_terreno', 'charlas', 'otros',
    )
    conteos_abono = {
        usuario_id: {**{categoria: set() for categoria in categorias_abono}, 'total_abono': set()}
        for usuario_id in ids_abono
    }
    eventos_abono = _construir_eventos_abono(fecha_inicio_filtro or None, fecha_fin_filtro or None)
    for evento in eventos_abono:
        for usuario_id in evento['asistentes'] & ids_abono:
            conteos_abono[usuario_id][evento['categoria']].add(evento['id'])
            if evento.get('es_emergencia') or evento['abonable']:
                conteos_abono[usuario_id]['total_abono'].add(evento['id'])

    historiales = {usuario_id: [] for usuario_id in ids_abono}
    for cambio in EstadoVoluntario.objects.filter(voluntario_id__in=ids_abono).order_by('voluntario_id', 'fecha', 'creado_en', 'id'):
        historiales[cambio.voluntario_id].append(cambio)
    licencias_abono = {usuario_id: [] for usuario_id in ids_abono}
    for integrante_id, inicio, termino in LicenciaMedica.objects.filter(integrante_id__in=ids_abono).values_list('integrante_id', 'fecha_inicio', 'fecha_termino'):
        licencias_abono[integrante_id].append((inicio, termino))

    for usuario in filas_abono:
        estados = historiales[usuario.pk]
        convocados_por_estado = {'aspirante': 0, 'voluntario': 0}
        asistidos_por_estado = {'aspirante': 0, 'voluntario': 0}
        fechas_estado = [cambio.fecha for cambio in estados]
        for evento in eventos_abono:
            if usuario.pk not in evento['convocados']:
                continue
            fecha_evento = evento['fecha']
            indice_estado = bisect_right(fechas_estado, fecha_evento) - 1
            estado_evento = estados[indice_estado].estado if indice_estado >= 0 else None
            if estado_evento not in convocados_por_estado:
                continue
            if any(inicio <= fecha_evento <= termino for inicio, termino in licencias_abono[usuario.pk]):
                continue
            convocados_por_estado[estado_evento] += 1
            if usuario.pk in evento['asistentes']:
                asistidos_por_estado[estado_evento] += 1

        usuario.porcentaje_aspirante = round(100 * asistidos_por_estado['aspirante'] / convocados_por_estado['aspirante'], 1) if convocados_por_estado['aspirante'] else None
        usuario.porcentaje_voluntario = round(100 * asistidos_por_estado['voluntario'] / convocados_por_estado['voluntario'], 1) if convocados_por_estado['voluntario'] else None
        for categoria in categorias_abono:
            setattr(usuario, f'total_{categoria}', len(conteos_abono[usuario.pk][categoria]))
        usuario.total_general = len(conteos_abono[usuario.pk]['total_abono'])
        usuario.convocatorias_aspirante = convocados_por_estado['aspirante']
        usuario.convocatorias_voluntario = convocados_por_estado['voluntario']
        usuario.estado_actual_abono = estados[-1].estado if estados else ''
        usuario.rut_abono_mostrado = usuario.rut if puede_ver_rut_abono else _rut_abono_parcial(usuario.rut)

    detalle_categoria = request.GET.get('detalle_abono', '')
    if detalle_categoria:
        usuario = next((item for item in filas_abono if str(item.pk) == detalle_usuario_id), None)
        if not usuario or (detalle_categoria not in categorias_abono and detalle_categoria != 'total_abono'):
            return JsonResponse({'eventos': []}, status=404)
        detalle = []
        for evento in eventos_abono:
            coincide = evento['categoria'] == detalle_categoria if detalle_categoria != 'total_abono' else (evento.get('es_emergencia') or evento['abonable'])
            if not coincide or usuario.pk not in evento['asistentes']:
                continue
            fecha_evento = evento['fecha']
            detalle.append({'fecha': fecha_evento.strftime('%d/%m/%Y'), 'nombre': evento['nombre'], 'tipo': evento['tipo'], 'clave': evento['codigo']})
        return JsonResponse({'eventos': detalle})

    orden_abono = request.GET.get('orden_abono', 'nombre')
    campos_orden_abono = {
        'nombre': lambda usuario: usuario.nombre_operativo.casefold(),
        'rut': lambda usuario: usuario.rut_abono_mostrado.casefold(),
        'porcentaje_aspirante': lambda usuario: usuario.porcentaje_aspirante if usuario.porcentaje_aspirante is not None else -1,
        'porcentaje_voluntario': lambda usuario: usuario.porcentaje_voluntario if usuario.porcentaje_voluntario is not None else -1,
        **{categoria: (lambda usuario, categoria=categoria: getattr(usuario, f'total_{categoria}')) for categoria in categorias_abono},
        'total_abono': lambda usuario: usuario.total_general,
    }
    descendente_abono = orden_abono.startswith('-')
    clave_orden = orden_abono[1:] if descendente_abono else orden_abono
    if clave_orden not in campos_orden_abono:
        orden_abono, descendente_abono, clave_orden = 'nombre', False, 'nombre'
    filas_abono.sort(key=campos_orden_abono[clave_orden], reverse=descendente_abono)

    context = {
        'form': form,
        'capacitaciones': capacitaciones,
        'cursos': capacitaciones.filter(tipo_actividad='Curso'),
        'actividades_internas': actividades_internas,
        'reuniones': reuniones,
        'companias': companias,
        'cursos_malla': CursoMalla.objects.filter(activo=True).order_by('nivel', 'orden', 'nombre'),
        'facilitadores': FacilitadorCapacitacion.objects.filter(activo=True).order_by('tipo', 'nombre'),
        'usuarios_companias_json': json.dumps(usuarios_companias),
        'lista_abono': lista_abono,
        'fecha_inicio_filtro': fecha_inicio_filtro,
        'fecha_fin_filtro': fecha_fin_filtro,
        'compania_filtro': compania_filtro,
        'estado_abono_filtro': estado_abono_filtro,
        'buscar_abono_filtro': busqueda_abono_filtro,
        'periodo_abono_filtro': periodo_abono_filtro,
        'hoy_abono': hoy_abono,
        'orden_abono': orden_abono,
        'categorias_abono': categorias_abono,
        'puede_ver_rut_abono': puede_ver_rut_abono,
    }
    context['lista_abono'] = filas_abono

    exportar_abono = request.GET.get('exportar', '')
    if exportar_abono in {'excel', 'pdf'}:
        columnas = [
            ('Integrante', 'nombre'), ('Aspirante %', 'porcentaje_aspirante'), ('Voluntario %', 'porcentaje_voluntario'),
            ('Emergencias', 'total_emergencias'), ('Citaciones', 'total_citaciones'), ('Reuniones', 'total_reuniones'),
            ('Ejercicios', 'total_ejercicios'), ('Academias', 'total_academias'), ('Campañas', 'total_campanas'),
            ('Servicios especiales', 'total_servicios_especiales'), ('Cursos Malla', 'total_cursos_malla'),
            ('Salidas a terreno', 'total_salidas_terreno'), ('Charlas', 'total_charlas'), ('Otros', 'total_otros'),
            ('Total Abono', 'total_general'),
        ]
        filas_exportacion = []
        for usuario in filas_abono:
            nombre_integrante = usuario.nombre_operativo
            if usuario.rut:
                nombre_integrante += f' · {usuario.rut_abono_mostrado}'
            valores = []
            for _titulo, atributo in columnas:
                if atributo == 'nombre':
                    valores.append(nombre_integrante)
                elif atributo in {'porcentaje_aspirante', 'porcentaje_voluntario'}:
                    porcentaje = getattr(usuario, atributo)
                    valores.append(f'{porcentaje:g}%' if porcentaje is not None else '—')
                else:
                    valor = getattr(usuario, atributo)
                    valores.append(valor if valor else '—')
            filas_exportacion.append(valores)

        if exportar_abono == 'excel':
            workbook = openpyxl.Workbook()
            hoja = workbook.active
            hoja.title = 'Lista de Abono'
            hoja.append([titulo for titulo, _atributo in columnas])
            for fila in filas_exportacion:
                hoja.append(fila)
            for celda in hoja[1]:
                celda.font = openpyxl.styles.Font(bold=True, color='FFFFFF')
                celda.fill = openpyxl.styles.PatternFill('solid', fgColor='DC3545')
            hoja.freeze_panes = 'A2'
            hoja.auto_filter.ref = hoja.dimensions
            for columna in hoja.columns:
                ancho = min(max(max(len(str(celda.value or '')) for celda in columna) + 2, 12), 34)
                hoja.column_dimensions[columna[0].column_letter].width = ancho
            buffer_excel = BytesIO()
            workbook.save(buffer_excel)
            respuesta = HttpResponse(buffer_excel.getvalue(), content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
            respuesta['Content-Disposition'] = 'attachment; filename="lista_abono.xlsx"'
            return respuesta

        from reportlab.lib.pagesizes import landscape
        estilos_pdf = getSampleStyleSheet()
        estilo_celda = ParagraphStyle('AbonoCell', parent=estilos_pdf['BodyText'], fontName='Helvetica', fontSize=5.5, leading=6.3, spaceAfter=0)
        datos_pdf = [[Paragraph(escape(titulo), estilo_celda) for titulo, _atributo in columnas]]
        for fila in filas_exportacion:
            datos_pdf.append([Paragraph(escape(str(valor)), estilo_celda) for valor in fila])
        buffer_pdf = BytesIO()
        documento_pdf = SimpleDocTemplate(buffer_pdf, pagesize=landscape(letter), leftMargin=16, rightMargin=16, topMargin=18, bottomMargin=18)
        anchos = [138, 46, 46] + [40] * (len(columnas) - 3)
        tabla_pdf = Table(datos_pdf, colWidths=anchos, repeatRows=1, hAlign='LEFT')
        tabla_pdf.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#dc3545')),
            ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
            ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
            ('GRID', (0, 0), (-1, -1), .25, colors.HexColor('#d7dce1')),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('ALIGN', (1, 1), (-1, -1), 'CENTER'),
            ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#f5f6f7')]),
            ('LEFTPADDING', (0, 0), (-1, -1), 3), ('RIGHTPADDING', (0, 0), (-1, -1), 3),
            ('TOPPADDING', (0, 0), (-1, -1), 3), ('BOTTOMPADDING', (0, 0), (-1, -1), 3),
        ]))
        documento_pdf.build([Paragraph('Lista de Abono (Asistencias)', estilos_pdf['Title']), Spacer(1, 8), tabla_pdf])
        respuesta = HttpResponse(buffer_pdf.getvalue(), content_type='application/pdf')
        respuesta['Content-Disposition'] = 'attachment; filename="lista_abono.pdf"'
        return respuesta

    return render(request, 'usuarios/capacitaciones.html', context)


@login_required
def capacitacion_edit_view(request, capacitacion_id):
    capacitacion = get_object_or_404(Capacitacion, id=capacitacion_id)
    if not request.user.is_superuser and not (request.user.rol and request.user.rol.editar_capacitaciones):
        messages.error(request, 'No tienes permiso para editar este curso.')
        return redirect_to_previous_page(request, reverse('capacitaciones'))

    if request.method == 'POST':
        if capacitacion.tipo_actividad == 'Reunión':
            form = ReunionForm(request.POST, request.FILES, instance=capacitacion)
        else:
            form = CapacitacionForm(request.POST, request.FILES, instance=capacitacion)
        if form.is_valid():
            capacitacion = form.save()
            
            # Lógica de Notificaciones / Actualizaciones en Edición
            enviar_invitacion = request.POST.get('enviar_invitacion') == 'on'
            audiencia = request.POST.get('audiencia', 'general')

            if enviar_invitacion:
                if audiencia == 'general':
                    usuarios_a_notificar = Usuario.objects.filter(is_active=True, compania__in=capacitacion.companias_invitadas.all()) if capacitacion.companias_invitadas.exists() else Usuario.objects.none()
                else:
                    usuarios_a_notificar = capacitacion.asistentes.filter(compania__isnull=False)
                notificaciones = []
                for u in usuarios_a_notificar:
                    mensaje = f"Actualización de {capacitacion.get_tipo_actividad_display().lower()}: {capacitacion.nombre}."
                    notificaciones.append(Notificacion(usuario=u, mensaje=mensaje, link=f"/capacitaciones/"))
                
                if notificaciones:
                    Notificacion.objects.bulk_create(notificaciones)
                    enviar_email_capacitacion(capacitacion, usuarios_a_notificar, accion="notificado/a de una actualización en")
                    messages.success(request, f'{capacitacion.get_tipo_actividad_display()} "{capacitacion.nombre}" actualizada y se notificó a {len(notificaciones)} usuarios.')
                else:
                    messages.success(request, f'{capacitacion.get_tipo_actividad_display()} "{capacitacion.nombre}" actualizada exitosamente.')
            else:
                messages.success(request, f'{capacitacion.get_tipo_actividad_display()} "{capacitacion.nombre}" actualizada exitosamente.')
            if capacitacion.tipo_actividad == 'Curso':
                tab = 'cursos'
            elif capacitacion.tipo_actividad == 'Reunión':
                tab = 'reuniones'
            else:
                tab = 'actividades'
            return redirect_to_previous_page(request, f"{reverse('capacitaciones')}?tab={tab}")
    else:
        if capacitacion.tipo_actividad == 'Reunión':
            form = ReunionForm(instance=capacitacion)
        else:
            form = CapacitacionForm(instance=capacitacion)

    return render(request, 'usuarios/capacitacion_editar.html', {
        'form': form,
        'capacitacion': capacitacion,
        'cursos_malla': CursoMalla.objects.filter(Q(activo=True) | Q(pk=capacitacion.curso_malla_id)).order_by('nivel', 'orden', 'nombre') if capacitacion.curso_malla_id else CursoMalla.objects.filter(activo=True).order_by('nivel', 'orden', 'nombre'),
        'facilitadores': FacilitadorCapacitacion.objects.filter(activo=True).order_by('tipo', 'nombre'),
    })

@login_required
def capacitacion_delete_view(request, capacitacion_id):
    capacitacion = get_object_or_404(Capacitacion, id=capacitacion_id)
    if not request.user.is_superuser and not (request.user.rol and request.user.rol.editar_capacitaciones):
        messages.error(request, 'No tienes permiso para eliminar este curso.')
        return redirect_to_previous_page(request, reverse('capacitaciones'))

    if request.method == 'POST':
        capacitacion_nombre = capacitacion.nombre
        tipo_actividad = capacitacion.tipo_actividad
        capacitacion.delete()
        messages.success(request, f'{tipo_actividad} "{capacitacion_nombre}" eliminada exitosamente.')
        tab = 'cursos' if tipo_actividad == 'Curso' else ('reuniones' if tipo_actividad == 'Reunión' else 'actividades')
        return redirect_to_previous_page(request, f"{reverse('capacitaciones')}?tab={tab}")
    return redirect_to_previous_page(request, reverse('capacitaciones'))


@login_required
def mantenimiento_view(request):
    if not request.user.is_superuser and not (request.user.rol and request.user.rol.ver_mantenimientos):
        messages.error(request, 'No tienes permiso para acceder a Mantenimiento.')
        return redirect('dashboard')

    if request.method == 'POST':
        if not request.user.is_superuser and not (request.user.rol and request.user.rol.editar_mantenimientos):
            messages.error(request, 'No tienes permiso para registrar mantenimientos.')
            return redirect_to_previous_page(request, reverse('mantenimiento'))
            
        form = MantenimientoForm(request.POST)
        archivo_form = ArchivoMantenimientoForm(request.POST, request.FILES) # Para validación de archivos

        if form.is_valid() and archivo_form.is_valid():
            mantenimiento = form.save(commit=False)
            es_nuevo = not mantenimiento.pk
            
            # --- LÓGICA DE CAJA: Descuento manual ---
            caja_descuento = form.cleaned_data.get('caja_descuento')
            if (
                es_nuevo
                and mantenimiento.costo > 0
                and caja_descuento
                and caja_descuento != 'sin_costo'
                and form.cleaned_data.get('tipo_cuenta') != 'no_aplica'
            ):
                compania_caja = None if caja_descuento == 'general' else Compania.objects.filter(id=int(caja_descuento)).first()
                mantenimiento.compania_caja = compania_caja
                mantenimiento.save()
                
                CajaChica.objects.create(
                    tipo='Egreso',
                    tipo_cuenta=form.cleaned_data['tipo_cuenta'],
                    monto=mantenimiento.costo,
                    descripcion=f"Pago por mantenimiento de {mantenimiento.vehiculo} ({mantenimiento.tipo})",
                    responsable=request.user,
                    compania=compania_caja
                )
            else:
                mantenimiento.save()
            # --------------------------------------------------

            files = request.FILES.getlist('archivos')
            for f in files:
                ArchivoMantenimiento.objects.create(mantenimiento=mantenimiento, archivo=f)

            messages.success(request, f'Mantenimiento para "{mantenimiento.vehiculo}" registrado exitosamente.')
            return redirect_to_previous_page(request, reverse('mantenimiento'))
        else:
            # Unir errores de ambos formularios para mostrarlos
            error_list = {**form.errors, **archivo_form.errors}
            messages.error(request, 'Error al registrar el mantenimiento. Por favor, revisa el formulario.')
    else:
        form = MantenimientoForm(initial={'vehiculo': request.GET.get('vehiculo', '')})
        archivo_form = ArchivoMantenimientoForm()

    # --- Lógica de Búsqueda y Filtros ---
    query = request.GET.get('q')
    tipo = request.GET.get('tipo')
    estado = request.GET.get('estado')
    usuario_id = request.GET.get('usuario')
    ordenar_por = request.GET.get('ordenar_por', '-fecha')

    # Pre-cargamos archivos y responsables para optimizar la carga de la tabla
    mantenimientos = Mantenimiento.objects.select_related('responsable').prefetch_related('archivos').all()

    if query:
        mantenimientos = mantenimientos.filter(
            Q(vehiculo__icontains=query) |
            Q(descripcion__icontains=query)
        )

    if tipo:
        mantenimientos = mantenimientos.filter(tipo=tipo)

    if estado:
        mantenimientos = mantenimientos.filter(estado=estado)

    if usuario_id:
        mantenimientos = mantenimientos.filter(responsable__id=usuario_id)

    valid_sorts = ['-fecha', 'fecha', 'vehiculo']
    if ordenar_por in valid_sorts:
        mantenimientos = mantenimientos.order_by(ordenar_por)

    usuarios_con_mantenimientos = Usuario.objects.filter(compania__isnull=False, mantenimientos_responsable__isnull=False).distinct().order_by('nombre')

    rol = getattr(request.user, 'rol', None)
    puede_registrar_ronda = request.user.is_superuser or bool(rol and (rol.editar_mantenimientos or rol.editar_inventario))
    vehiculos_para_ronda = Vehiculo.objects.select_related('compania').order_by('compania__nombre', 'nombre')
    if not request.user.is_superuser:
        vehiculos_para_ronda = vehiculos_para_ronda.filter(compania=request.user.compania) if request.user.compania_id else Vehiculo.objects.none()

    context = {
        'form': form,
        'archivo_form': archivo_form,
        'mantenimientos': mantenimientos,
        'usuarios_con_mantenimientos': usuarios_con_mantenimientos,
        'puede_registrar_ronda': puede_registrar_ronda,
        'vehiculos_para_ronda': vehiculos_para_ronda,
    }
    return render(request, 'usuarios/mantenimiento.html', context)

@login_required
def mantenimiento_edit_view(request, mantenimiento_id):
    mantenimiento = get_object_or_404(Mantenimiento, id=mantenimiento_id)
    if not request.user.is_superuser and not (request.user.rol and request.user.rol.editar_mantenimientos):
        messages.error(request, 'No tienes permiso para editar este mantenimiento.')
        return redirect_to_previous_page(request, reverse('mantenimiento'))

    if request.method == 'POST':
        form = MantenimientoForm(request.POST, instance=mantenimiento)
        archivo_form = ArchivoMantenimientoForm(request.POST, request.FILES)
        if form.is_valid() and archivo_form.is_valid():
            mantenimiento_actualizado = form.save()
            
            files = request.FILES.getlist('archivos')
            for f in files:
                ArchivoMantenimiento.objects.create(mantenimiento=mantenimiento_actualizado, archivo=f)
                
            messages.success(request, f'Mantenimiento para "{mantenimiento_actualizado.vehiculo}" actualizado exitosamente.')
        else:
            messages.error(request, 'Error al actualizar el mantenimiento. Revisa el formulario.')
    return redirect_to_previous_page(request, reverse('mantenimiento'))

@login_required
def mantenimiento_delete_view(request, mantenimiento_id):
    mantenimiento = get_object_or_404(Mantenimiento, id=mantenimiento_id)
    if not request.user.is_superuser and not (request.user.rol and request.user.rol.editar_mantenimientos):
        messages.error(request, 'No tienes permiso para eliminar este mantenimiento.')
        return redirect_to_previous_page(request, reverse('mantenimiento'))
    if request.method == 'POST':
        mantenimiento_vehiculo = mantenimiento.vehiculo
        mantenimiento.delete()
        messages.success(request, f'Mantenimiento para "{mantenimiento_vehiculo}" eliminado exitosamente.')
    return redirect_to_previous_page(request, reverse('mantenimiento'))

@login_required
def caja_chica_view(request):
    if not request.user.is_superuser and not (request.user.rol and request.user.rol.ver_caja_chica):
        messages.error(request, 'No tienes permiso para acceder a Caja.')
        return redirect('dashboard')

    if request.method == 'POST':
        if not request.user.is_superuser and not (request.user.rol and request.user.rol.editar_caja_chica):
            messages.error(request, 'No tienes permiso para registrar movimientos.')
            return redirect_to_previous_page(request, reverse('caja_chica'))
            
        form = CajaChicaForm(request.POST, request.FILES, user=request.user)
        if form.is_valid():
            movimiento = form.save(commit=False)
            movimiento.responsable = request.user
            if not request.user.is_superuser and request.user.compania:
                movimiento.compania = request.user.compania
            movimiento.save()
            messages.success(request, f'{movimiento.get_tipo_display()} de CLP ${movimiento.monto:,.0f} registrado exitosamente.')
            return redirect_to_previous_page(request, reverse('caja_chica'))
        else:
            messages.error(request, 'Error al registrar el movimiento. Revisa el formulario.')
    else:
        form = CajaChicaForm(user=request.user)

    movimientos = CajaChica.objects.all()

    if not request.user.is_superuser:
        if request.user.compania:
            movimientos = movimientos.filter(compania=request.user.compania)
            nombre_caja = request.user.compania.nombre
            filtro_compania = str(request.user.compania.id)
        else:
            movimientos = CajaChica.objects.none()
            nombre_caja = "Sin Compañía"
            filtro_compania = "ninguna"
    else:
        filtro_compania = request.GET.get('compania', 'todas')
        
        if filtro_compania == 'general':
            movimientos = movimientos.filter(compania__isnull=True)
            nombre_caja = "Caja General"
        elif filtro_compania != 'todas' and filtro_compania.isdigit():
            movimientos = movimientos.filter(compania_id=filtro_compania)
            try:
                nombre_caja = Compania.objects.get(id=filtro_compania).nombre
            except:
                nombre_caja = "Caja"
        else:
            nombre_caja = "Todas las Cajas (General + Compañía)"
    
    # Calcular saldo
    saldo_actual = movimientos.aggregate(
        saldo=Sum(Case(
            When(tipo='Ingreso', then=F('monto')),
            When(tipo='Egreso', then=-F('monto')),
            output_field=DecimalField()
        ))
    )['saldo'] or 0.00

    saldo_caja_propia = movimientos.filter(tipo_cuenta='caja_propia').aggregate(
        saldo=Sum(Case(When(tipo='Ingreso', then=F('monto')), When(tipo='Egreso', then=-F('monto')), output_field=DecimalField()))
    )['saldo'] or 0.00
    saldo_cuenta_bancaria = movimientos.filter(tipo_cuenta='cuenta_bancaria').aggregate(
        saldo=Sum(Case(When(tipo='Ingreso', then=F('monto')), When(tipo='Egreso', then=-F('monto')), output_field=DecimalField()))
    )['saldo'] or 0.00

    companias = Compania.objects.all() if request.user.is_superuser else (Compania.objects.filter(id=request.user.compania.id) if request.user.compania else None)

    context = {'form': form, 'movimientos': movimientos, 'saldo_actual': saldo_actual, 'saldo_caja_propia': saldo_caja_propia, 'saldo_cuenta_bancaria': saldo_cuenta_bancaria, 'companias': companias, 'filtro_compania': filtro_compania, 'nombre_caja': nombre_caja}
    return render(request, 'usuarios/caja_chica.html', context)


@login_required
def caja_cuotas_view(request):
    rol = getattr(request.user, 'rol', None)
    if not request.user.is_superuser and not (rol and rol.ver_caja_chica):
        messages.error(request, 'No tienes permiso para acceder a Caja.')
        return redirect('dashboard')

    permite_editar = request.user.is_superuser or bool(rol and rol.editar_caja_chica)
    compania_filtro = request.POST.get('compania') or request.GET.get('compania', 'todas')
    if request.user.is_superuser:
        filtro_valido = compania_filtro in ('todas', 'general') or (
            str(compania_filtro).isdigit()
            and Compania.objects.filter(pk=compania_filtro).exists()
        )
        if not filtro_valido:
            compania_filtro = 'todas'
    else:
        compania_filtro = str(request.user.compania_id) if request.user.compania_id else 'ninguna'
    anio_raw = request.POST.get('anio') or request.GET.get('anio', str(timezone.localdate().year))
    try:
        anio = int(anio_raw)
        if not 2000 <= anio <= 2100:
            raise ValueError
    except (TypeError, ValueError):
        anio = timezone.localdate().year
        messages.warning(request, 'El año indicado no es válido; se muestra el año actual.')

    meses = [
        'Ene', 'Feb', 'Mar', 'Abr', 'May', 'Jun',
        'Jul', 'Ago', 'Sep', 'Oct', 'Nov', 'Dic',
    ]

    if request.method == 'POST':
        if not permite_editar:
            messages.error(request, 'No tienes permiso para registrar cuotas.')
            return redirect_to_previous_page(request, reverse('caja_cuotas'))

        try:
            voluntario_id = int(request.POST.get('voluntario_id', ''))
            mes = int(request.POST.get('mes', ''))
            if not 1 <= mes <= 12:
                raise ValueError
        except (TypeError, ValueError):
            messages.error(request, 'Selecciona un voluntario y un mes válidos.')
            return redirect(f"{reverse('caja_cuotas')}?anio={anio}&compania={compania_filtro}")

        voluntario = get_object_or_404(
            Usuario.objects.miembros_activos().select_related('compania'),
            pk=voluntario_id,
        )
        if not request.user.is_superuser and voluntario.compania_id != request.user.compania_id:
            messages.error(request, 'No tienes permiso para registrar cuotas de otra compañía.')
            return redirect_to_previous_page(request, reverse('caja_cuotas'))

        cuota_existente = CuotaVoluntario.objects.select_related('movimiento').filter(
            voluntario=voluntario,
            anio=anio,
            mes=mes,
        ).first()
        if request.POST.get('accion') == 'eliminar':
            if not cuota_existente:
                messages.error(request, 'No existe una cuota registrada para eliminar.')
            else:
                with transaction.atomic():
                    # El movimiento tiene la cuota asociada por OneToOne y la elimina en cascada.
                    cuota_existente.movimiento.delete()
                messages.success(
                    request,
                    f"Cuota de {meses[mes - 1]} {anio} eliminada para {voluntario.get_full_name()}.",
                )
            return redirect(f"{reverse('caja_cuotas')}?anio={anio}&compania={compania_filtro}")

        descripcion = f"Cuota {meses[mes - 1]} {anio} - {voluntario.get_full_name()}"
        datos = request.POST.copy()
        datos['tipo'] = 'Ingreso'
        # Las cuotas de voluntarios se ingresan siempre a Caja propia.
        # No confiar en el valor enviado por el navegador.
        datos['tipo_cuenta'] = 'caja_propia'
        datos['descripcion'] = descripcion
        # La caja asociada siempre corresponde a la compañía del voluntario.
        datos['compania'] = str(voluntario.compania_id or '')
        form = CajaChicaForm(
            datos,
            request.FILES,
            instance=cuota_existente.movimiento if cuota_existente else None,
            user=request.user,
        )

        if form.is_valid():
            with transaction.atomic():
                movimiento = form.save(commit=False)
                movimiento.tipo = 'Ingreso'
                movimiento.descripcion = descripcion
                movimiento.responsable = request.user
                movimiento.compania = voluntario.compania
                movimiento.save()
                CuotaVoluntario.objects.update_or_create(
                    voluntario=voluntario,
                    anio=anio,
                    mes=mes,
                    defaults={
                        'compania': voluntario.compania,
                        'movimiento': movimiento,
                    },
                )
            messages.success(
                request,
                f"Cuota de {meses[mes - 1]} {anio} registrada para {voluntario.get_full_name()}.",
            )
        else:
            detalles_error = ' | '.join(
                f"{form.fields[campo].label if campo in form.fields else 'Formulario'}: {', '.join(errores)}"
                for campo, errores in form.errors.items()
            )
            messages.error(request, f'No se pudo registrar la cuota. {detalles_error or "Revisa los datos."}')
        return redirect(f"{reverse('caja_cuotas')}?anio={anio}&compania={compania_filtro}")

    companias = Compania.objects.order_by('nombre') if request.user.is_superuser else Compania.objects.none()
    voluntarios = Usuario.objects.miembros_activos().select_related('compania').order_by('clave_radial', 'nombre', 'apellido')
    if request.user.is_superuser:
        if compania_filtro == 'general':
            voluntarios = voluntarios.none()
        elif compania_filtro != 'todas' and str(compania_filtro).isdigit():
            voluntarios = voluntarios.filter(compania_id=compania_filtro)
    elif request.user.compania_id:
        compania_filtro = str(request.user.compania_id)
        voluntarios = voluntarios.filter(compania_id=request.user.compania_id)
    else:
        voluntarios = voluntarios.none()

    cuotas = CuotaVoluntario.objects.filter(
        anio=anio,
        voluntario__in=voluntarios,
    ).select_related('movimiento')
    cuotas_por_voluntario = {}
    for cuota in cuotas:
        cuotas_por_voluntario.setdefault(cuota.voluntario_id, {})[cuota.mes] = cuota

    filas = []
    total_final = Decimal('0.00')
    for voluntario in voluntarios:
        cuotas_mes = [cuotas_por_voluntario.get(voluntario.id, {}).get(mes) for mes in range(1, 13)]
        cuotas_detalle = [
            {'mes': meses[indice], 'numero': indice + 1, 'cuota': cuota}
            for indice, cuota in enumerate(cuotas_mes)
        ]
        total = sum(
            (cuota.movimiento.monto for cuota in cuotas_mes if cuota and cuota.movimiento_id),
            Decimal('0.00'),
        )
        filas.append({'voluntario': voluntario, 'cuotas': cuotas_mes, 'cuotas_detalle': cuotas_detalle, 'total': total})
        total_final += total

    return render(request, 'usuarios/caja_cuotas.html', {
        'anio': anio,
        'meses': meses,
        'filas': filas,
        'total_final': total_final,
        'companias': companias,
        'compania_filtro': compania_filtro,
        'permite_editar': permite_editar,
        'fecha_actual': timezone.localtime().strftime('%Y-%m-%dT%H:%M'),
    })

@login_required
def caja_chica_edit_view(request, movimiento_id):
    movimiento = get_object_or_404(CajaChica, id=movimiento_id)
    if not request.user.is_superuser and not (request.user.rol and request.user.rol.editar_caja_chica):
        messages.error(request, 'No tienes permiso para editar este movimiento.')
        return redirect_to_previous_page(request, reverse('caja_chica'))
    if not pertenencia_compania(request.user, movimiento.compania):
        messages.error(request, 'No tienes acceso a la caja de esta compañía.')
        return redirect_to_previous_page(request, reverse('caja_chica'))

    if request.method == 'POST':
        form = CajaChicaForm(request.POST, request.FILES, instance=movimiento, user=request.user)
        if form.is_valid():
            form.save()
            messages.success(request, 'Movimiento actualizado exitosamente.')
        else:
            detalles_error = ' | '.join(
                f"{form.fields[campo].label if campo in form.fields else 'Formulario'}: {', '.join(errores)}"
                for campo, errores in form.errors.items()
            )
            messages.error(
                request,
                f'No se pudo actualizar el movimiento. {detalles_error or "Revisa los datos ingresados."}'
            )
    return redirect_to_previous_page(request, reverse('caja_chica'))

@login_required
def caja_chica_delete_view(request, movimiento_id):
    movimiento = get_object_or_404(CajaChica, id=movimiento_id)
    if not request.user.is_superuser and not (request.user.rol and request.user.rol.editar_caja_chica):
        messages.error(request, 'No tienes permiso para eliminar este movimiento.')
        return redirect_to_previous_page(request, reverse('caja_chica'))
    if not pertenencia_compania(request.user, movimiento.compania):
        messages.error(request, 'No tienes acceso a la caja de esta compañía.')
        return redirect_to_previous_page(request, reverse('caja_chica'))
    if request.method == 'POST':
        movimiento_desc = movimiento.descripcion
        movimiento.delete()
        messages.success(request, f'Movimiento "{movimiento_desc}" eliminado exitosamente.')
    return redirect_to_previous_page(request, reverse('caja_chica'))

@login_required
def mantenedor_catalogos_view(request):
    rol_nombre = getattr(getattr(request.user, 'rol', None), 'nombre', '').strip().casefold()
    puede_gestionar_catalogos = bool(request.user.is_superuser or request.user.is_staff or rol_nombre in {'admin', 'administrador'})
    if not puede_gestionar_catalogos:
        messages.error(request, 'Solo los administradores del sistema pueden gestionar los catálogos.')
        return redirect('dashboard')

    if request.method == 'POST':
        accion = request.POST.get('accion', '')
        entidad = request.POST.get('entidad', '')
        object_id = request.POST.get('id') or None
        modelos = {
            'catalogo': CatalogoAdministrable,
            'especialidad': EspecialidadVoluntario,
            'facilitador': FacilitadorCapacitacion,
            'curso': CursoMalla,
        }
        modelo = modelos.get(entidad)
        if not modelo:
            messages.error(request, 'No se reconoce el tipo de elemento.')
            return redirect('mantenedor_catalogos')

        objeto = modelo.objects.filter(pk=object_id).first() if object_id else None
        if accion in {'desactivar', 'reactivar'}:
            if not objeto:
                messages.error(request, 'No se encontró el elemento solicitado.')
            else:
                campo_activo = 'activa' if entidad == 'especialidad' else 'activo'
                with transaction.atomic():
                    setattr(objeto, campo_activo, accion == 'reactivar')
                    objeto.save(update_fields=[campo_activo])
                    CatalogoAuditoria.objects.create(
                        entidad=entidad, objeto_id=objeto.pk, objeto_nombre=str(objeto),
                        accion=accion, cambios={campo_activo: accion == 'reactivar'}, usuario=request.user,
                    )
                messages.success(request, f'Elemento {"reactivado" if accion == "reactivar" else "desactivado"}; el historial se conserva.')
            return redirect('mantenedor_catalogos')

        try:
            campos_auditoria = {}
            if entidad == 'catalogo':
                categoria = request.POST.get('categoria', '')
                if categoria not in dict(CatalogoAdministrable.CATEGORIAS):
                    raise ValueError('Selecciona una categoría válida.')
                codigo = request.POST.get('codigo', '').strip()
                nombre = request.POST.get('nombre', '').strip()
                if not codigo or not nombre:
                    raise ValueError('Código y nombre son obligatorios.')
                orden = int(request.POST.get('orden') or 0)
                familia_codigo = request.POST.get('familia_codigo', '').strip()
                familia_nombre = request.POST.get('familia_nombre', '').strip()
                if categoria == 'clave_emergencia' and (not familia_codigo or not familia_nombre):
                    raise ValueError('Completa el código y nombre de la familia para esta clave.')
                if objeto and objeto.categoria != categoria:
                    raise ValueError('La categoría de un elemento existente no se puede cambiar.')
                if objeto and objeto.codigo != codigo:
                    from .models import RegistroOperativo
                    if categoria == 'tipo_emergencia':
                        usado = Emergencia.objects.filter(tipo=objeto.codigo).exists()
                    elif categoria == 'clave_emergencia':
                        usado = RegistroOperativo.objects.filter(codigo=objeto.codigo).exists() or Emergencia.objects.filter(tipo=objeto.codigo).exists()
                    elif categoria == 'tipo_actividad':
                        usado = Capacitacion.objects.filter(tipo_actividad=objeto.codigo).exists()
                    elif categoria == 'tipo_operativo':
                        usado = RegistroOperativo.objects.filter(tipo=objeto.codigo).exists()
                    else:
                        usado = Capacitacion.objects.filter(clave_citacion_curso=objeto.codigo).exists()
                    if usado:
                        raise ValueError('Este código ya aparece en registros. Desactívalo y crea otro para conservar la trazabilidad histórica.')
                abonable = request.POST.get('abonable') == 'on' if categoria in {'tipo_actividad', 'clave_citacion', 'tipo_operativo'} else (objeto.abonable if objeto else True)
                valores = {'categoria': categoria, 'codigo': codigo, 'nombre': nombre,
                           'familia_codigo': familia_codigo,
                           'familia_nombre': familia_nombre,
                           'orden': orden, 'activo': request.POST.get('activo') == 'on',
                           'abonable': abonable}
            elif entidad == 'especialidad':
                slug = request.POST.get('slug', '').strip()
                nombre = request.POST.get('nombre', '').strip()
                if not slug or not nombre:
                    raise ValueError('Nombre e identificador son obligatorios.')
                # El orden se gestiona automáticamente; no se solicita al usuario.
                orden = objeto.orden if objeto else (EspecialidadVoluntario.objects.order_by('-orden').values_list('orden', flat=True).first() or 0) + 1
                activa = request.POST.get('activa') == 'on' if 'activa' in request.POST else (objeto.activa if objeto else True)
                valores = {'slug': slug, 'nombre': nombre, 'orden': orden, 'activa': activa}
            elif entidad == 'facilitador':
                nombre = request.POST.get('nombre', '').strip()
                tipo = request.POST.get('tipo', '')
                if not nombre or tipo not in dict(FacilitadorCapacitacion.TIPO_CHOICES):
                    raise ValueError('Ingresa un nombre y tipo válidos.')
                valores = {'nombre': nombre, 'tipo': tipo, 'activo': request.POST.get('activo') == 'on'}
            else:
                nombre = request.POST.get('nombre', '').strip()
                nivel = request.POST.get('nivel', '')
                if not nombre or nivel not in dict(CursoMalla.NIVELES):
                    raise ValueError('Ingresa un nombre y nivel válidos.')
                valores = {'nombre': nombre, 'nivel': nivel, 'orden': int(request.POST.get('orden') or 0),
                           'complementario': request.POST.get('complementario') == 'on',
                           'aula_virtual': request.POST.get('aula_virtual') == 'on',
                           'activo': request.POST.get('activo') == 'on',
                           'abonable': request.POST.get('abonable') == 'on'}

            with transaction.atomic():
                if objeto:
                    for campo, valor in valores.items():
                        anterior = getattr(objeto, campo)
                        if anterior != valor:
                            campos_auditoria[campo] = {'antes': str(anterior), 'despues': str(valor)}
                        setattr(objeto, campo, valor)
                    objeto.save()
                    evento = 'editar'
                else:
                    objeto = modelo.objects.create(**valores)
                    campos_auditoria = {campo: str(valor) for campo, valor in valores.items()}
                    evento = 'crear'
                CatalogoAuditoria.objects.create(
                    entidad=entidad, objeto_id=objeto.pk, objeto_nombre=str(objeto),
                    accion=evento, cambios=campos_auditoria, usuario=request.user,
                )
            messages.success(request, 'Elemento guardado correctamente.')
        except (ValueError, IntegrityError) as error:
            mensaje = 'El código, nombre o identificador ya existe.' if isinstance(error, IntegrityError) else str(error)
            messages.error(request, mensaje)
        return redirect('mantenedor_catalogos')

    catalogos = CatalogoAdministrable.objects.all()
    contexto = {
        'tipos_emergencia': catalogos.filter(categoria='tipo_emergencia'),
        'claves_emergencia': catalogos.filter(categoria='clave_emergencia'),
        'tipos_actividad': catalogos.filter(categoria='tipo_actividad'),
        'claves_citacion': catalogos.filter(categoria='clave_citacion'),
        'tipos_operativos': catalogos.filter(categoria='tipo_operativo'),
        'especialidades': EspecialidadVoluntario.objects.all(),
        'facilitadores': FacilitadorCapacitacion.objects.all(),
        'cursos_malla': CursoMalla.objects.all(),
        'categorias_catalogo': CatalogoAdministrable.CATEGORIAS,
        'tipos_facilitador': FacilitadorCapacitacion.TIPO_CHOICES,
        'niveles_malla': CursoMalla.NIVELES,
        'historial_catalogos': CatalogoAuditoria.objects.select_related('usuario')[:100],
    }
    return render(request, 'usuarios/mantenedor_catalogos.html', contexto)


def administracion_view(request):
    rol = getattr(request.user, 'rol', None)
    nombre_rol = (getattr(rol, 'nombre', '') or '').strip().casefold()
    puede_administrar = request.user.is_superuser or request.user.is_staff or nombre_rol in {'admin', 'administrador'}
    if not puede_administrar:
        messages.error(request, 'No tienes permiso para acceder a esta sección.')
        return redirect('dashboard')

    # Formularios para los modales
    user_creation_form = AdminUserCreationForm()
    # Pasamos el request para manejar errores en el formulario de edición
    user_change_form = AdminUserChangeForm(request=request)
    rol_form = RolForm()
    compania_form = CompaniaForm()

    # Búsqueda y filtrado de usuarios
    query = request.GET.get('q')
    base_users = Usuario.objects.all()

    if query:
        base_users = base_users.filter(
            Q(nombre__icontains=query) | 
            Q(apellido__icontains=query) | 
            Q(email__icontains=query)
        )

    roles = Rol.objects.all().order_by('nombre')
    companias = Compania.objects.all().order_by('nombre')
    pending_users = Usuario.objects.filter(is_active=False).order_by('-date_joined')

    # Separamos los usuarios en activos y pendientes de aprobación
    active_users = base_users.filter(is_active=True).select_related('rol', 'compania').prefetch_related('especialidades').order_by('nombre')

    context = {
        'active_users': active_users,
        'pending_users': pending_users,
        'roles': roles, 
        'companias': companias,
        'user_creation_form': user_creation_form,
        'user_change_form': user_change_form,
        'rol_form': rol_form,
        'compania_form': compania_form,
        'puede_gestionar_catalogos': bool(request.user.is_superuser or request.user.is_staff or getattr(getattr(request.user, 'rol', None), 'nombre', '').strip().casefold() in {'admin', 'administrador'}),
        'edit_form_user_id': request.session.pop('edit_form_user_id', None) # Para saber qué modal de edición abrir si hay error en la edición de usuario
    }
    return render(request, 'usuarios/administracion.html', context)

@admin_required
def user_create_view(request):
    if not request.user.is_superuser:
        messages.error(request, 'Acción no permitida.')
        return redirect('dashboard')
    
    if request.method == 'POST':
        form = AdminUserCreationForm(request.POST)
        if form.is_valid():
            form.save()
            # El RUT se guarda desde el formulario
            messages.success(request, 'Usuario creado exitosamente.')
            return redirect_to_previous_page(request, reverse('administracion'))
        else:
            messages.error(request, 'Error al crear el usuario. Por favor, revisa los errores en el formulario.')
            
            # Recuperar contexto para re-renderizar la página con el formulario inválido
            user_change_form = AdminUserChangeForm(request=request)
            rol_form = RolForm()
            compania_form = CompaniaForm()
            
            base_users = Usuario.objects.all()
            roles = Rol.objects.all().order_by('nombre')
            companias = Compania.objects.all().order_by('nombre')
            pending_users = Usuario.objects.filter(is_active=False).order_by('-date_joined')
            active_users = base_users.filter(is_active=True).prefetch_related('especialidades').order_by('nombre')

            context = {
                'active_users': active_users,
                'pending_users': pending_users,
                'roles': roles, 
                'companias': companias,
                'user_creation_form': form, # Mandamos el formulario con los errores
                'user_change_form': user_change_form,
                'rol_form': rol_form,
                'compania_form': compania_form,
            }
            return render(request, 'usuarios/administracion.html', context)
    return redirect_to_previous_page(request, reverse('administracion'))


def _publicar_aviso_cambio_vehiculo(vehiculo, actor, estado_anterior):
    """Publica en el tablón los cambios de disponibilidad relevantes de un carro."""
    estados_fuera = {'En Taller', 'Fuera de Servicio'}
    estados_servicio = {'Disponible', 'En Servicio'}
    if vehiculo.estado in estados_fuera:
        titulo = f'{vehiculo.nombre} fuera de servicio'
        mensaje = f'El carro {vehiculo.nombre} ({vehiculo.compania.nombre}) quedó en estado {vehiculo.get_estado_display()}.'
    elif estado_anterior in estados_fuera and vehiculo.estado in estados_servicio:
        titulo = f'{vehiculo.nombre} de vuelta en servicio'
        mensaje = f'El carro {vehiculo.nombre} ({vehiculo.compania.nombre}) volvió a estar {vehiculo.get_estado_display().lower()}.'
    else:
        return

    destinatarios_usuarios = Usuario.objects.filter(is_active=True, compania=vehiculo.compania)
    aviso = Aviso.objects.create(
        titulo=titulo,
        mensaje=mensaje,
        categoria='vehiculo',
        creado_por=actor,
    )
    destinatarios = [AvisoDestinatario(aviso=aviso, usuario=usuario) for usuario in destinatarios_usuarios]
    AvisoDestinatario.objects.bulk_create(destinatarios)
    filas = AvisoDestinatario.objects.filter(aviso=aviso)
    Notificacion.objects.bulk_create([
        Notificacion(
            usuario=fila.usuario,
            mensaje=f'📢 {aviso.titulo}',
            link=f'/avisos/{fila.id}/leer/',
        ) for fila in filas
    ])

@admin_required
def user_edit_view(request, user_id):
    if not request.user.is_superuser:
        messages.error(request, 'Acción no permitida.')
        return redirect('dashboard')

    user_to_edit = get_object_or_404(Usuario, id=user_id)
    if request.method == 'POST':
        # Pasamos el request al formulario para que pueda usarlo si es necesario
        form = AdminUserChangeForm(request.POST, instance=user_to_edit, request=request)
        if form.is_valid():
            form.save()
            messages.success(request, f'Usuario "{user_to_edit.get_full_name()}" actualizado exitosamente.')
            return redirect_to_previous_page(request, reverse('administracion'))
        else:
            messages.error(request, 'Error al actualizar el usuario. Por favor, revisa el formulario.')
            
            # --- Gather all context needed by administracion.html to re-render on error ---
            user_creation_form = AdminUserCreationForm()
            rol_form = RolForm()
            compania_form = CompaniaForm()
            
            base_users = Usuario.objects.all()

            roles = Rol.objects.all().order_by('nombre')
            companias = Compania.objects.all().order_by('nombre')
            pending_users = Usuario.objects.filter(is_active=False).order_by('-date_joined')
            active_users = base_users.filter(is_active=True).prefetch_related('especialidades').order_by('nombre')

            context = {
                'active_users': active_users,
                'pending_users': pending_users,
                'roles': roles, 
                'companias': companias,
                'user_creation_form': user_creation_form,
                'user_change_form': form, # Pass the invalid form instance
                'rol_form': rol_form,
                'compania_form': compania_form,
                'edit_form_user_id': user_id # Pass the user ID to re-open the modal
            }
            return render(request, 'usuarios/administracion.html', context)

    return redirect_to_previous_page(request, reverse('administracion'))

@admin_required
def user_approve_view(request, user_id):
    if not request.user.is_superuser:
        messages.error(request, 'Acción no permitida.')
        return redirect('dashboard')

    if request.method == 'POST':
        user_to_approve = get_object_or_404(Usuario, id=user_id)
        user_to_approve.is_active = True
        user_to_approve.save()

        # Limpiar notificaciones pendientes relacionadas a este usuario para todos los admins
        Notificacion.objects.filter(
            mensaje=f"Nueva solicitud de registro: {user_to_approve.get_full_name()}",
            leida=False
        ).update(leida=True)

        messages.success(request, f'Usuario "{user_to_approve.get_full_name()}" ha sido aprobado y ahora puede iniciar sesión.')
    return redirect_to_previous_page(request, reverse('administracion'))

@admin_required
def user_delete_view(request, user_id):
    if request.method == 'POST' and request.user.is_superuser:
        user_to_delete = get_object_or_404(Usuario, id=user_id)
        messages.success(request, f'Usuario "{user_to_delete.get_full_name()}" eliminado.')
        
        # Limpiar notificaciones pendientes relacionadas a este usuario para todos los admins
        Notificacion.objects.filter(
            mensaje=f"Nueva solicitud de registro: {user_to_delete.get_full_name()}",
            leida=False
        ).update(leida=True)
        
        user_to_delete.delete()
    return redirect_to_previous_page(request, reverse('administracion'))

@admin_required
def rol_create_view(request):
    if not request.user.is_superuser:
        messages.error(request, 'Acción no permitida.')
        return redirect('dashboard')
    
    if request.method == 'POST':
        form = RolForm(request.POST)
        if form.is_valid():
            form.save()
            messages.success(request, 'Rol creado exitosamente.')
        else:
            messages.error(request, f'Error al crear el rol: {form.errors.as_text()}')
    return redirect_to_previous_page(request, reverse('administracion'))

@admin_required
def rol_edit_view(request, rol_id):
    if not request.user.is_superuser:
        messages.error(request, 'Acción no permitida.')
        return redirect('dashboard')

    rol = get_object_or_404(Rol, id=rol_id)
    if request.method == 'POST':
        form = RolForm(request.POST, instance=rol)
        if form.is_valid():
            form.save()
            messages.success(request, f'Rol "{rol.nombre}" actualizado exitosamente.')
        else:
            messages.error(request, f'Error al actualizar el rol: {form.errors.as_text()}')
    return redirect_to_previous_page(request, reverse('administracion'))

@admin_required
def rol_delete_view(request, rol_id):
    if request.method == 'POST' and request.user.is_superuser:
        rol = get_object_or_404(Rol, id=rol_id)
        messages.success(request, f'Rol "{rol.nombre}" eliminado.')
        rol.delete()
    return redirect_to_previous_page(request, reverse('administracion'))

@login_required
def aviso_create_view(request):
    if not request.user.is_superuser and not (request.user.rol and request.user.rol.editar_avisos):
        messages.error(request, 'Acción no permitida.')
        return redirect('dashboard')
    
    if request.method == 'POST':
        form = AvisoForm(request.POST)
        if form.is_valid():
            aviso = form.save(commit=False)
            aviso.creado_por = request.user
            aviso.save()
            
            usuarios = form.cleaned_data['usuarios']
            destinatarios = []
            for u in usuarios:
                destinatarios.append(AvisoDestinatario(aviso=aviso, usuario=u))
                
            AvisoDestinatario.objects.bulk_create(destinatarios)
            destinatarios_db = AvisoDestinatario.objects.filter(aviso=aviso)
            
            notificaciones = []
            for dest in destinatarios_db:
                notificaciones.append(Notificacion(
                    usuario=dest.usuario,
                    mensaje=f"📢 Aviso del Administrador: {aviso.titulo}",
                    link=f"/avisos/{dest.id}/leer/"
                ))
            Notificacion.objects.bulk_create(notificaciones)

            avisos_por_correo = []
            asunto = f"Aviso: {' '.join(aviso.titulo.splitlines())}"
            for destinatario in destinatarios_db.select_related('usuario'):
                if not destinatario.usuario.email:
                    continue
                enlace = request.build_absolute_uri(reverse('aviso_leer', args=[destinatario.id]))
                nombre = escape(destinatario.usuario.get_full_name() or destinatario.usuario.get_username())
                titulo_html = escape(aviso.titulo).replace('\n', '<br>')
                mensaje_html = escape(aviso.mensaje).replace('\n', '<br>')
                cuerpo_texto = (
                    f"Hola {destinatario.usuario.get_full_name() or destinatario.usuario.get_username()},\n\n"
                    f"{aviso.titulo}\n\n{aviso.mensaje}\n\n"
                    f"Abre el aviso en el sistema: {enlace}\n\n"
                    "Sistema de Gestión de Bomberos — Cuerpo de Bomberos de Mulchén"
                )
                cuerpo_html = f'''<!doctype html>
<html lang="es"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1.0"></head>
<body style="margin:0;padding:0;background:#f3f5f8;font-family:Arial,Helvetica,sans-serif;color:#263238;">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="background:#f3f5f8;padding:32px 12px;">
    <tr><td align="center">
      <table role="presentation" width="600" cellspacing="0" cellpadding="0" style="width:100%;max-width:600px;background:#ffffff;border:1px solid #e2e6ea;border-radius:12px;overflow:hidden;">
        <tr><td style="background:#c9233a;padding:22px 30px;color:#ffffff;text-align:center;">
          <img src="https://www.sigbomberosmulchen.cl/media/logos_companias/Compania_general.png" alt="Logo del Cuerpo de Bomberos de Mulchén" width="68" height="68" style="display:block;width:68px;height:68px;object-fit:contain;margin:0 auto 14px;background:#ffffff;border-radius:50%;padding:5px;">
          <div style="font-size:12px;letter-spacing:1.2px;text-transform:uppercase;opacity:.9;">Cuerpo de Bomberos de Mulchén</div>
          <div style="font-size:21px;font-weight:700;margin-top:6px;">Sistema de Gestión de Bomberos</div>
        </td></tr>
        <tr><td style="padding:30px;">
          <p style="font-size:15px;margin:0 0 18px;">Hola {nombre},</p>
          <div style="border-left:4px solid #c9233a;background:#fff7f8;padding:16px 18px;border-radius:4px;margin:0 0 22px;">
            <div style="font-size:19px;line-height:1.35;font-weight:700;color:#252a30;">{titulo_html}</div>
          </div>
          <div style="font-size:15px;line-height:1.7;color:#4b5563;">{mensaje_html}</div>
          <table role="presentation" cellspacing="0" cellpadding="0" style="margin:28px 0 20px;"><tr><td bgcolor="#c9233a" style="border-radius:6px;">
            <a href="{escape(enlace)}" style="display:inline-block;padding:13px 22px;color:#ffffff;text-decoration:none;font-size:15px;font-weight:700;">Ver aviso en el sistema</a>
          </td></tr></table>
          <p style="font-size:12px;line-height:1.6;color:#7b8490;margin:0;">Si el botón no funciona, copia este enlace en tu navegador:<br><a href="{escape(enlace)}" style="color:#b51f34;word-break:break-all;">{escape(enlace)}</a></p>
        </td></tr>
        <tr><td style="border-top:1px solid #edf0f2;padding:17px 30px;background:#fafbfc;color:#7b8490;font-size:12px;line-height:1.5;">
          Mensaje automático del Sistema de Gestión de Bomberos.<br>Por favor, no respondas a este correo.
        </td></tr>
      </table>
    </td></tr>
  </table>
</body></html>'''
                correo = EmailMultiAlternatives(asunto, cuerpo_texto, settings.DEFAULT_FROM_EMAIL, [destinatario.usuario.email])
                correo.attach_alternative(cuerpo_html, 'text/html')
                avisos_por_correo.append(correo)

            if form.cleaned_data.get('enviar_correo') and avisos_por_correo:
                try:
                    correos_enviados = sum(correo.send(fail_silently=False) for correo in avisos_por_correo)
                except Exception:
                    logger.exception('No se pudieron enviar por correo todos los avisos para el aviso %s', aviso.pk)
                    messages.warning(request, 'El aviso quedó publicado en el sistema, pero hubo un problema enviando los correos.')
                else:
                    if correos_enviados == len(avisos_por_correo):
                        messages.success(request, 'Aviso enviado por correo y notificado en el sistema a los destinatarios seleccionados.')
                    else:
                        messages.warning(request, 'El aviso quedó publicado en el sistema, pero no se enviaron todos los correos.')
            elif form.cleaned_data.get('enviar_correo'):
                messages.success(request, 'Aviso publicado en el sistema; los destinatarios no tienen correo registrado.')
            else:
                messages.success(request, 'Aviso publicado en el tablón y notificado en la campanita.')
        else:
            messages.error(request, 'Error al enviar el aviso.')
    return redirect_to_previous_page(request, reverse('novedades'))

@login_required
def aviso_leer_view(request, destinatario_id):
    destinatario = get_object_or_404(AvisoDestinatario, id=destinatario_id, usuario=request.user)
    if not destinatario.leido:
        destinatario.leido = True
        destinatario.fecha_lectura = timezone.now()
        destinatario.save()
        
    return render(request, 'usuarios/aviso_leer.html', {'aviso': destinatario.aviso})

@admin_required
def compania_create_view(request):
    if not request.user.is_superuser:
        messages.error(request, 'Acción no permitida.')
        return redirect('dashboard')
    
    if request.method == 'POST':
        form = CompaniaForm(request.POST, request.FILES)
        if form.is_valid():
            compania = form.save()
            
            if form.cleaned_data.get('generar_inventario'):
                items_iniciales = [
                    ('Traje estructural', 20),
                    ('Casco de bombero', 20),
                    ('Botas estructurales', 20),
                    ('Guantes de bombero', 20),
                    ('Equipo de respiración autónoma (ERA)', 15),
                    ('Manguera de 1.5 pulgadas', 10),
                    ('Manguera de 2.5 pulgadas', 5),
                    ('Pitón / Lanza de agua', 5),
                    ('Herramienta Halligan', 2),
                ]
                for item_nombre, cantidad in items_iniciales:
                    for _ in range(cantidad):
                        Inventario.objects.create(
                            nombre=item_nombre, compania=compania,
                            ubicacion='Bodega', estado='Bueno'
                        )
                messages.success(request, 'Compañía creada y su inventario base fue añadido automáticamente.')
            else:
                messages.success(request, 'Compañía creada exitosamente (sin inventario base).')
        else:
            messages.error(request, f'Error al crear la compañía: {form.errors.as_text()}')
    return redirect_to_previous_page(request, reverse('administracion'))

@admin_required
def compania_edit_view(request, compania_id):
    if not request.user.is_superuser:
        messages.error(request, 'Acción no permitida.')
        return redirect('dashboard')

    compania = get_object_or_404(Compania, id=compania_id)
    if request.method == 'POST':
        form = CompaniaForm(request.POST, request.FILES, instance=compania)
        if form.is_valid():
            form.save()
            messages.success(request, f'Compañía "{compania.nombre}" actualizada exitosamente.')
        else:
            messages.error(request, f'Error al actualizar la compañía: {form.errors.as_text()}')
    return redirect_to_previous_page(request, reverse('administracion'))

@admin_required
def compania_delete_view(request, compania_id):
    if request.method == 'POST' and request.user.is_superuser:
        compania = get_object_or_404(Compania, id=compania_id)
        messages.success(request, f'Compañía "{compania.nombre}" eliminada.')
        compania.delete()
    return redirect_to_previous_page(request, reverse('administracion'))

@login_required
def voluntarios_view(request):
    rol = getattr(request.user, 'rol', None)
    puede_ver_modulo = request.user.is_superuser or bool(rol and rol.ver_voluntarios)
    if not puede_ver_modulo:
        messages.error(request, 'Tu rol no tiene acceso al módulo Voluntarios.')
        return redirect('dashboard')
    puede_ver_inactivos = request.user.is_superuser or bool(rol and rol.ver_voluntarios_inactivos)
    puede_ver_rut = request.user.is_superuser or bool(rol and rol.ver_rut_voluntarios)
    estado_actual = EstadoVoluntario.objects.filter(voluntario_id=OuterRef('pk')).order_by('-fecha', '-creado_en', '-id').values('estado')[:1]
    voluntarios = Usuario.objects.filter(compania__isnull=False).exclude(
        clave_radial__iexact='programador'
    ).select_related('compania').prefetch_related('especialidades').annotate(
        estado_actual=Subquery(estado_actual)
    ).order_by('clave_radial', 'apellido', 'nombre')
    if not puede_ver_inactivos:
        voluntarios = voluntarios.filter(is_active=True).exclude(estado_actual='baja')
    busqueda = (request.GET.get('q') or '').strip()
    estado_filtro = request.GET.get('estado', '')
    compania_filtro = request.GET.get('compania', '') if request.user.is_superuser else ''
    if busqueda:
        voluntarios = voluntarios.filter(
            Q(nombre__icontains=busqueda) | Q(apellido__icontains=busqueda) |
            Q(clave_radial__icontains=busqueda) | Q(compania__nombre__icontains=busqueda)
        )
    if estado_filtro in {'aspirante', 'voluntario', 'baja'}:
        voluntarios = voluntarios.filter(estado_actual=estado_filtro)
    if compania_filtro.isdigit():
        voluntarios = voluntarios.filter(compania_id=int(compania_filtro))
    page_obj = Paginator(voluntarios, 10).get_page(request.GET.get('page'))
    return render(request, 'usuarios/voluntarios.html', {
        'page_obj': page_obj,
        'busqueda': busqueda,
        'estado_filtro': estado_filtro,
        'compania_filtro': compania_filtro,
        'companias_filtro': Compania.objects.all().order_by('nombre') if request.user.is_superuser else (),
        'puede_ver_rut': puede_ver_rut,
        'puede_ver_inactivos': puede_ver_inactivos,
    })


@login_required
def voluntarios_exportar_excel_view(request):
    rol = getattr(request.user, 'rol', None)
    if not (request.user.is_superuser or bool(rol and rol.ver_voluntarios)):
        messages.error(request, 'Tu rol no tiene acceso al listado de voluntarios.')
        return redirect('dashboard')
    puede_ver_inactivos = request.user.is_superuser or bool(rol and rol.ver_voluntarios_inactivos)
    puede_ver_rut = request.user.is_superuser or bool(rol and rol.ver_rut_voluntarios)
    estado_actual = EstadoVoluntario.objects.filter(voluntario_id=OuterRef('pk')).order_by('-fecha', '-creado_en', '-id').values('estado')[:1]
    voluntarios = Usuario.objects.filter(compania__isnull=False).exclude(clave_radial__iexact='programador').select_related('compania').annotate(estado_actual=Subquery(estado_actual)).order_by('clave_radial', 'apellido', 'nombre')
    if not puede_ver_inactivos:
        voluntarios = voluntarios.filter(is_active=True).exclude(estado_actual='baja')
    busqueda = (request.GET.get('q') or '').strip()
    if busqueda:
        voluntarios = voluntarios.filter(Q(nombre__icontains=busqueda) | Q(apellido__icontains=busqueda) | Q(clave_radial__icontains=busqueda) | Q(compania__nombre__icontains=busqueda))
    estado_filtro = request.GET.get('estado', '')
    if estado_filtro in {'aspirante', 'voluntario', 'baja'}:
        voluntarios = voluntarios.filter(estado_actual=estado_filtro)
    compania_filtro = request.GET.get('compania', '') if request.user.is_superuser else ''
    if compania_filtro.isdigit():
        voluntarios = voluntarios.filter(compania_id=int(compania_filtro))
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = 'Voluntarios'
    headers = ['N° de registro', 'Nombre', 'Compañía', 'Estado', 'Especialidades']
    if puede_ver_rut:
        headers.insert(2, 'RUT')
    sheet.append(headers)
    for voluntario in voluntarios.prefetch_related('especialidades'):
        fila = [voluntario.clave_radial or '', voluntario.get_full_name().upper()]
        if puede_ver_rut:
            fila.append(voluntario.rut or '')
        fila.extend([
            voluntario.compania.nombre,
            dict(EstadoVoluntario.ESTADOS).get(voluntario.estado_actual, 'Sin estado'),
            ', '.join(voluntario.especialidades.values_list('nombre', flat=True)),
        ])
        sheet.append(fila)
    for columna in sheet.columns:
        ancho = min(max(max(len(str(celda.value or '')) for celda in columna) + 2, 14), 42)
        sheet.column_dimensions[columna[0].column_letter].width = ancho
    output = BytesIO()
    workbook.save(output)
    output.seek(0)
    response = HttpResponse(output.getvalue(), content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    response['Content-Disposition'] = 'attachment; filename="voluntarios.xlsx"'
    return response


@login_required
def voluntario_detalle_view(request, user_id):
    rol = getattr(request.user, 'rol', None)
    if not (request.user.is_superuser or bool(rol and rol.ver_voluntarios)):
        messages.error(request, 'Tu rol no tiene acceso a las fichas de voluntarios.')
        return redirect('dashboard')
    puede_ver_inactivos = request.user.is_superuser or bool(rol and rol.ver_voluntarios_inactivos)
    voluntarios = Usuario.objects.filter(compania__isnull=False).exclude(clave_radial__iexact='programador')
    if not puede_ver_inactivos:
        voluntarios = voluntarios.filter(is_active=True)
    estado_actual_qs = EstadoVoluntario.objects.filter(voluntario_id=OuterRef('pk')).order_by('-fecha', '-creado_en', '-id').values('estado')[:1]
    voluntarios = voluntarios.annotate(estado_actual=Subquery(estado_actual_qs))
    if not puede_ver_inactivos:
        voluntarios = voluntarios.exclude(estado_actual='baja')
    voluntario = get_object_or_404(voluntarios.select_related('compania').prefetch_related('especialidades'), pk=user_id)
    puede_gestionar = request.user.is_superuser or bool(rol and rol.editar_voluntarios)
    puede_ver_rut = request.user.is_superuser or bool(rol and rol.ver_rut_voluntarios)
    puede_ver_licencias = _puede_ver_licencias_voluntario(request.user, voluntario.compania_id)
    puede_editar_licencias = request.user.is_superuser or bool(puede_ver_licencias and rol and rol.editar_licencias_voluntarios)

    estado_form = EstadoVoluntarioForm()
    cargo_form = CargoVoluntarioForm()
    licencia_form = LicenciaVoluntarioForm()
    if request.method == 'POST':
        accion = request.POST.get('accion')
        if accion == 'estado':
            if not puede_gestionar:
                messages.error(request, 'No tienes permiso para actualizar estados de voluntarios.')
            else:
                estado_form = EstadoVoluntarioForm(request.POST)
                ultimo = voluntario.historial_estados.order_by('-fecha', '-creado_en', '-id').first()
                if estado_form.is_valid():
                    nuevo_estado = estado_form.cleaned_data['estado']
                    permitidos = {
                        None: {'aspirante', 'voluntario'},
                        'aspirante': {'voluntario', 'baja'},
                        'voluntario': {'baja'},
                        'baja': {'aspirante'},
                    }
                    if nuevo_estado not in permitidos.get(ultimo.estado if ultimo else None, set()):
                        estado_form.add_error('estado', 'La secuencia no es válida. Después de una baja, registra el reingreso como aspirante.')
                    elif ultimo and estado_form.cleaned_data['fecha'] < ultimo.fecha:
                        estado_form.add_error('fecha', 'La fecha debe ser igual o posterior al último cambio de estado.')
                    else:
                        estado = estado_form.save(commit=False)
                        estado.voluntario = voluntario
                        estado.registrado_por = request.user
                        estado.save()
                        if nuevo_estado == 'baja' and voluntario.is_active:
                            voluntario.is_active = False
                            voluntario.save(update_fields=['is_active'])
                        elif nuevo_estado == 'aspirante' and not voluntario.is_active:
                            voluntario.is_active = True
                            voluntario.save(update_fields=['is_active'])
                        messages.success(request, 'Estado agregado al historial.')
                        return redirect('voluntario_detalle', user_id=voluntario.pk)
                if estado_form.errors:
                    messages.error(request, 'Revisa los datos del cambio de estado.')
        elif accion == 'cargo':
            if not puede_gestionar:
                messages.error(request, 'No tienes permiso para administrar cargos.')
            else:
                cargo_form = CargoVoluntarioForm(request.POST)
                if cargo_form.is_valid():
                    cargo = cargo_form.save(commit=False)
                    cargo.voluntario = voluntario
                    cargo.registrado_por = request.user
                    cargo.save()
                    messages.success(request, 'Cargo agregado al historial. No modifica el estado del voluntario.')
                    return redirect('voluntario_detalle', user_id=voluntario.pk)
        elif accion == 'licencia':
            if not puede_editar_licencias:
                messages.error(request, 'No tienes permiso para registrar licencias o permisos de esta compañía.')
            else:
                licencia_form = LicenciaVoluntarioForm(request.POST, request.FILES)
                if licencia_form.is_valid():
                    licencia = licencia_form.save(commit=False)
                    licencia.integrante = voluntario
                    licencia.compania = voluntario.compania
                    licencia.registrado_por = request.user
                    licencia.save()
                    messages.success(request, 'Licencia o permiso registrado en la ficha.')
                    return redirect('voluntario_detalle', user_id=voluntario.pk)
        elif accion == 'eliminar_licencia' and puede_editar_licencias:
            licencia = get_object_or_404(LicenciaMedica, pk=request.POST.get('licencia_id'), integrante=voluntario, compania=voluntario.compania)
            archivo = licencia.archivo
            licencia.delete()
            if archivo:
                archivo.delete(save=False)
            messages.success(request, 'Registro de licencia o permiso eliminado.')
            return redirect('voluntario_detalle', user_id=voluntario.pk)

    ultimo_estado = voluntario.historial_estados.order_by('-fecha', '-creado_en', '-id').first()
    licencias = LicenciaMedica.objects.filter(integrante=voluntario).select_related('registrado_por').order_by('-fecha_inicio') if puede_ver_licencias else LicenciaMedica.objects.none()
    return render(request, 'usuarios/voluntario_detalle.html', {
        'voluntario': voluntario,
        'ultimo_estado': ultimo_estado,
        'historial_estados': voluntario.historial_estados.select_related('registrado_por').all(),
        'historial_cargos': voluntario.historial_cargos.select_related('registrado_por').all(),
        'puede_gestionar': puede_gestionar,
        'puede_ver_rut': puede_ver_rut,
        'puede_ver_licencias': puede_ver_licencias,
        'puede_editar_licencias': puede_editar_licencias,
        'licencias': licencias,
        'estado_form': estado_form,
        'cargo_form': cargo_form,
        'licencia_form': licencia_form,
        'hoy': timezone.localdate(),
    })


@login_required
def perfil_view(request):
    user = request.user
    perfil_form = PerfilForm(instance=user)
    password_form = PasswordChangeForm(user)

    if request.method == 'POST':
        if 'update_profile' in request.POST:
            perfil_form = PerfilForm(request.POST, request.FILES, instance=user)
            if perfil_form.is_valid():
                perfil_form.save()
                messages.success(request, 'Tu perfil ha sido actualizado exitosamente.')
                return redirect('perfil')
            else:
                messages.error(request, 'Por favor, corrige los errores al actualizar el perfil.')


    capacitaciones_asistidas = user.capacitaciones_asistidas.all()
    cursos_malla_asignados = user.ramos_malla_curricular.all().order_by('nivel', 'orden', 'nombre')
    cantidad_cursos_malla = cursos_malla_asignados.count()
    reuniones_asistidas = capacitaciones_asistidas.filter(tipo_actividad='Reunión').order_by('-fecha_inicio')
    if user.es_programador:
        salidas_participadas = SalidaTerreno.objects.none()
        emergencias_participadas = Emergencia.objects.none()
        reuniones_asistidas = capacitaciones_asistidas.none()
    else:
        salidas_participadas = SalidaTerreno.objects.filter(
            Q(asistencias_unidades__asistentes=user) | Q(personal_a_cargo=user)
        ).select_related('personal_a_cargo').prefetch_related(
            'unidades', 'asistencias_unidades__unidad'
        ).distinct().order_by('-fecha_hora_salida')
        emergencias_participadas = Emergencia.objects.filter(
            Q(asistentes=user) |
            Q(unidades_asistencia__asistentes=user) |
            Q(oficial_a_cargo=user)
        ).select_related('oficial_a_cargo').prefetch_related(
            'unidades_asistencia__unidad'
        ).distinct().order_by('-fecha_hora_alarma')
    equipos_asignados = user.inventario_asignado.all()
    
    context = {
        'perfil_form': perfil_form,
'user': user, 
        'capacitaciones_asistidas': capacitaciones_asistidas,
        'cursos_malla_asignados': cursos_malla_asignados,
        'cantidad_cursos_malla': cantidad_cursos_malla,
        'reuniones_asistidas': reuniones_asistidas,
        'salidas_participadas': salidas_participadas,
        'emergencias_participadas': emergencias_participadas,
        'equipos_asignados': equipos_asignados
    }
    return render(request, 'usuarios/perfil.html', context)

@login_required
def enviar_reporte_error_view(request):
    if not request.user.is_superuser:
        messages.error(request, 'No tienes permiso para enviar reportes de errores.')
        return redirect('dashboard')
    if request.method != 'POST':
        return redirect('dashboard')

    destino = request.POST.get('next', '')
    if not url_has_allowed_host_and_scheme(
        destino,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        destino = reverse('dashboard')

    form = ReporteErrorForm(request.POST)
    if not form.is_valid():
        messages.error(request, 'Completa el nombre y la descripción del error para enviar el reporte.')
        return redirect(destino)

    nombre = form.cleaned_data['nombre']
    descripcion = form.cleaned_data['descripcion']
    reportante = request.user.get_full_name().strip() or request.user.get_username()
    compania_reportante = request.user.compania.nombre if request.user.compania else 'Sin compañía'
    rol_reportante = request.user.rol.nombre if request.user.rol else ('Superusuario' if request.user.is_superuser else 'Sin rol')
    reporte = ReporteError.objects.create(
        nombre=nombre,
        descripcion=descripcion,
        reportante_nombre=reportante,
        reportante_compania=compania_reportante,
        reportante_rol=rol_reportante,
        creado_por=request.user,
    )

    destinatarios = sorted({
        usuario.email.strip()
        for usuario in Usuario.objects.filter(is_active=True).only('email', 'clave_radial')
        if usuario.clave_radial and usuario.clave_radial.strip().casefold() == 'programador'
        and usuario.email and usuario.email.strip()
    })
    if not destinatarios:
        messages.warning(
            request,
            f'Reporte #{reporte.id} guardado con estado “En espera”, pero no se encontraron desarrolladores con correo registrado.'
        )
        return redirect(destino)

    url_seguimiento = request.build_absolute_uri(reverse('reportes_errores'))
    cuerpo_texto = (
        f"Se recibió el reporte de error #{reporte.id}.\n\n"
        f"Nombre: {nombre}\n\n"
        f"Descripción:\n{descripcion}\n\n"
        f"Reportado por: {reportante}\n"
        f"Compañía: {compania_reportante}\n"
        f"Rol: {rol_reportante}\n\n"
        f"Estado: En espera\n"
        f"Seguimiento: {url_seguimiento}"
    )
    descripcion_html = escape(descripcion).replace('\r\n', '\n').replace('\n', '<br>')
    cuerpo_html = f'''<!doctype html>
    <html><body style="margin:0;background:#f4f5f7;font-family:Arial,sans-serif;color:#212529;padding:24px">
      <table role="presentation" style="max-width:640px;width:100%;margin:auto;background:#fff;border-radius:12px;border:1px solid #e5e7eb;border-collapse:separate;border-spacing:0;overflow:hidden">
        <tr><td style="background:#dc3545;color:#fff;padding:20px 24px;font-size:20px;font-weight:700">Reporte de error #{reporte.id}</td></tr>
        <tr><td style="padding:24px">
          <p style="margin:0 0 8px;color:#6c757d;font-size:13px">NOMBRE DEL ERROR</p>
          <h1 style="font-size:21px;margin:0 0 22px">{escape(nombre)}</h1>
          <p style="margin:0 0 8px;color:#6c757d;font-size:13px">DESCRIPCIÓN</p>
          <div style="padding:16px;background:#f8f9fa;border-radius:8px;line-height:1.6">{descripcion_html}</div>
          <p style="margin:22px 0 0;color:#6c757d;font-size:13px;line-height:1.7">
            Reportado por: <strong>{escape(reportante)}</strong><br>
            Compañía: <strong>{escape(compania_reportante)}</strong><br>
            Rol: <strong>{escape(rol_reportante)}</strong>
          </p>
          <p style="margin:18px 0 0"><strong>Estado:</strong> En espera</p>
          <p style="margin:16px 0 0"><a href="{escape(url_seguimiento)}" style="display:inline-block;background:#dc3545;color:#fff;text-decoration:none;padding:10px 16px;border-radius:6px">Ver seguimiento del reporte</a></p>
        </td></tr>
      </table>
    </body></html>'''

    enviados = 0
    fallidos = 0
    for destinatario in destinatarios:
        try:
            correo = EmailMultiAlternatives(
                subject='Nuevo reporte de error del sistema',
                body=cuerpo_texto,
                from_email=settings.DEFAULT_FROM_EMAIL,
                to=[destinatario],
            )
            correo.attach_alternative(cuerpo_html, 'text/html')
            enviados += correo.send(fail_silently=False)
        except Exception:
            fallidos += 1
            logger.exception('No se pudo enviar un reporte de error a un programador.')

    if enviados and not fallidos:
        messages.success(request, f'Reporte #{reporte.id} creado y enviado a {enviados} desarrollador(es). Estado: En espera.')
    elif enviados:
        messages.warning(request, f'Reporte #{reporte.id} enviado a {enviados} desarrollador(es), pero falló el envío a {fallidos}. Estado: En espera.')
    else:
        messages.error(request, f'Reporte #{reporte.id} quedó guardado con estado “En espera”, pero no se pudo enviar el correo.')
    return redirect(destino)


@login_required
def reportes_errores_view(request):
    if not (
        request.user.es_programador
        or request.user.is_superuser
        or ReporteError.objects.filter(creado_por=request.user).exists()
    ):
        messages.error(request, 'No tienes permiso para consultar los reportes de errores.')
        return redirect('dashboard')

    reportes = ReporteError.objects.select_related('creado_por', 'corregido_por')
    if not request.user.es_programador:
        reportes = reportes.filter(creado_por=request.user)
    return render(request, 'usuarios/reportes_errores.html', {
        'reportes': reportes,
        'puede_ver_todos': request.user.es_programador,
    })


@login_required
def resolver_reporte_error_view(request, reporte_id):
    if not request.user.es_programador:
        messages.error(request, 'Solo los usuarios identificados como desarrolladores pueden corregir un reporte.')
        return redirect('dashboard')
    if request.method != 'POST':
        return redirect_to_previous_page(request, reverse('reportes_errores'))

    reporte = get_object_or_404(ReporteError, pk=reporte_id)
    if reporte.estado == ReporteError.ESTADO_PENDIENTE:
        reporte.estado = ReporteError.ESTADO_CORREGIDO
        reporte.corregido_por = request.user
        reporte.fecha_resolucion = timezone.now()
        reporte.save(update_fields=['estado', 'corregido_por', 'fecha_resolucion'])
        messages.success(request, f'El reporte #{reporte.id} quedó marcado como corregido.')
    else:
        messages.info(request, f'El reporte #{reporte.id} ya estaba corregido.')
    return redirect_to_previous_page(request, reverse('reportes_errores'))


@login_required
def eliminar_reporte_error_view(request, reporte_id):
    if not request.user.es_programador:
        messages.error(request, 'Solo los usuarios identificados como desarrolladores pueden eliminar reportes.')
        return redirect('dashboard')
    if request.method != 'POST':
        return redirect_to_previous_page(request, reverse('reportes_errores'))

    reporte = get_object_or_404(ReporteError, pk=reporte_id)
    reporte_id = reporte.id
    reporte.delete()
    messages.success(request, f'El reporte #{reporte_id} fue eliminado.')
    return redirect_to_previous_page(request, reverse('reportes_errores'))


@login_required
def api_notificaciones(request):
    # Filtramos para mostrar y enviar al frontend SOLO las notificaciones no leídas
    notifs = request.user.notificaciones_recibidas.filter(leida=False)[:10]
    data = [{
        'id': n.id,
        'mensaje': n.mensaje,
        'leida': n.leida,
        'link': n.link,
        'fecha': n.fecha_creacion.strftime("%d/%m %H:%M")
    } for n in notifs]
    no_leidas = request.user.notificaciones_recibidas.filter(leida=False).count()
    return JsonResponse({'notificaciones': data, 'no_leidas': no_leidas})


@require_POST
def chatbot_api_view(request):
    if not request.user.is_authenticated:
        return JsonResponse({'text': 'Inicia sesión para usar el asistente.'}, status=401)

    mensaje = (request.POST.get('message') or '').strip()
    if not mensaje:
        return JsonResponse({'text': 'Escribe una pregunta para poder ayudarte.'}, status=400)
    if len(mensaje) > 500:
        return JsonResponse({'text': 'La pregunta es demasiado larga. Usa hasta 500 caracteres.'}, status=400)

    respuesta = responder_chatbot(request.user, mensaje)
    accion = None
    if respuesta.get('url'):
        accion = {'url': respuesta['url'], 'label': respuesta.get('label') or 'Abrir módulo'}
    return JsonResponse({'text': respuesta['text'], 'action': accion})

@login_required
def aviso_delete_view(request, aviso_id):
    if request.method == 'POST' and (request.user.is_superuser or (request.user.rol and request.user.rol.editar_avisos)):
        aviso = get_object_or_404(Aviso, id=aviso_id)
        links_destinatarios = [
            f'/avisos/{destinatario_id}/leer/'
            for destinatario_id in aviso.destinatarios.values_list('id', flat=True)
        ]
        Notificacion.objects.filter(link__in=links_destinatarios).delete()
        messages.success(request, f'Aviso "{aviso.titulo}" eliminado exitosamente.')
        aviso.delete()
    return redirect_to_previous_page(request, reverse('novedades'))

@login_required
def marcar_notificacion_leida(request, notif_id):
    notif = get_object_or_404(Notificacion, id=notif_id, usuario=request.user)
    notif.leida = True
    notif.save()
    if notif.link:
        return redirect(notif.link)
    return redirect('dashboard')

def password_reset_request_view(request):
    if request.method == 'POST':
        form = PasswordResetRequestForm(request.POST)
        if form.is_valid():
            email = form.cleaned_data['email']
            user = Usuario.objects.filter(email=email).first()
            if user:
                codigo = str(random.randint(100000, 999999))
                PasswordResetCode.objects.filter(usuario=user, usado=False).update(usado=True)
                PasswordResetCode.objects.create(usuario=user, codigo=codigo)
                try:
                    html_message = f'''
                    <!DOCTYPE html>
                    <html>
                    <head><meta charset="UTF-8"></head>
                    <body style="margin:0; padding:0; background-color:#f4f4f7; font-family: 'Segoe UI', Tahoma, Geneva, Verdana, sans-serif;">
                        <table width="100%" cellpadding="0" cellspacing="0" style="background-color:#f4f4f7; padding: 40px 0;">
                            <tr>
                                <td align="center">
                                    <table width="500" cellpadding="0" cellspacing="0" style="background:#ffffff; border-radius:12px; overflow:hidden; box-shadow: 0 4px 20px rgba(0,0,0,0.08);">
                                        <tr>
                                            <td style="background: linear-gradient(135deg, #dc3545, #c82333); padding: 30px 40px; text-align: center;">
                                                <img src="https://www.sigbomberosmulchen.cl/media/logos_companias/Compania_general.png" alt="Logo Bomberos" style="max-width: 100px; border-radius: 8px; margin-bottom: 10px;">
                                                <h2 style="color:#ffffff; margin: 10px 0 0 0; font-size: 20px; font-weight: 600;">Cuerpo de Bomberos de Mulchén</h2>
                                            </td>
                                        </tr>
                                        <tr>
                                            <td style="padding: 40px;">
                                                <h1 style="color:#212529; font-size: 24px; text-align: center; margin: 0 0 10px 0;">Código de Verificación</h1>
                                                <p style="color:#6c757d; font-size: 14px; text-align: center; margin: 0 0 30px 0; line-height: 1.6;">
                                                    Hola <strong>{user.nombre}</strong>, hemos recibido una solicitud para restablecer la contraseña de tu cuenta.
                                                </p>
                                                <table width="100%" cellpadding="0" cellspacing="0">
                                                    <tr>
                                                        <td align="center">
                                                            <div style="background: #f8f9fa; border: 2px dashed #dc3545; border-radius: 12px; padding: 20px 30px; display: inline-block;">
                                                                <span style="font-size: 36px; font-weight: 700; letter-spacing: 12px; color: #dc3545; font-family: monospace;">{codigo}</span>
                                                            </div>
                                                        </td>
                                                    </tr>
                                                </table>
                                                <p style="color:#6c757d; font-size: 13px; text-align: center; margin: 25px 0 0 0; line-height: 1.6;">
                                                    Este código es válido por <strong>15 minutos</strong>.<br>
                                                    Si no solicitaste este cambio, puedes ignorar este correo con total seguridad.
                                                </p>
                                            </td>
                                        </tr>
                                        <tr>
                                            <td style="background:#f8f9fa; padding: 20px 40px; text-align: center; border-top: 1px solid #e9ecef;">
                                                <p style="color:#adb5bd; font-size: 12px; margin: 0;">
                                                    Sistema de Gestión de Bomberos &copy; 2026<br>
                                                    Este es un correo automático, por favor no responder.
                                                </p>
                                            </td>
                                        </tr>
                                    </table>
                                </td>
                            </tr>
                        </table>
                    </body>
                    </html>
                    '''
                    send_mail(
                        'Código de Recuperación - Sistema Bomberos',
                        f'Hola {user.nombre}, tu código de verificación es: {codigo}. Válido por 15 minutos.',
                        settings.DEFAULT_FROM_EMAIL,
                        [email],
                        fail_silently=False,
                        html_message=html_message,
                    )
                except Exception as e:
                    logger.error(f"Error al enviar correo de recuperación a {email}: {str(e)}")
            
            # Respuesta uniforme anti-enumeraciones (OWASP A07)
            request.session['reset_email'] = email
            request.session['reset_attempts'] = 0
            messages.success(request, 'Si el correo ingresado se encuentra registrado, recibirás un código de verificación de 6 dígitos.')
            return redirect('password_reset_verify')
    else:
        form = PasswordResetRequestForm()
    return render(request, 'usuarios/password_reset_request.html', {'form': form})

def password_reset_verify_view(request):
    email = request.session.get('reset_email')
    if not email:
        return redirect('password_reset_request')
        
    if request.method == 'POST':
        form = PasswordResetVerifyForm(request.POST)
        if form.is_valid():
            try:
                codigo = form.cleaned_data['codigo']
                user = Usuario.objects.filter(email=email).first()
                
                # Obtener el último código activo registrado en base de datos para este usuario
                reset_code = PasswordResetCode.objects.filter(usuario=user, usado=False).last() if user else None
                
                if not reset_code:
                    request.session.pop('reset_email', None)
                    messages.error(request, 'No hay un código activo. Por favor solicita uno nuevo.')
                    return redirect('password_reset_request')

                # Incrementar contador persistido en BD (Inmune a manipulación de cookies)
                reset_code.intentos += 1
                reset_code.save(update_fields=['intentos'])

                if reset_code.intentos > 5:
                    reset_code.usado = True
                    reset_code.save(update_fields=['usado'])
                    request.session.pop('reset_email', None)
                    messages.error(request, 'Has superado el número máximo de 5 intentos fallidos para este código. Solicita uno nuevo por seguridad.')
                    return redirect('password_reset_request')

                if reset_code.codigo == codigo and reset_code.is_valid():
                    reset_code.usado = True
                    reset_code.save(update_fields=['usado'])
                    request.session['reset_verified'] = True
                    messages.success(request, 'Código verificado correctamente.')
                    return redirect('password_reset_new_password')
                else:
                    messages.error(request, f'El código ingresado es incorrecto o expiró. (Intento {reset_code.intentos} de 5)')
            except Exception as e:
                logger.error(f"Error al verificar código de recuperación: {str(e)}")
                messages.error(request, 'Ocurrió un error al procesar tu solicitud. Inténtalo nuevamente.')
    else:
        form = PasswordResetVerifyForm()
    return render(request, 'usuarios/password_reset_verify.html', {'form': form})


def password_reset_new_password_view(request):
    email = request.session.get('reset_email')
    verified = request.session.get('reset_verified')
    
    if not email or not verified:
        return redirect('password_reset_request')
        
    if request.method == 'POST':
        form = PasswordResetNewPasswordForm(request.POST)
        if form.is_valid():
            user = Usuario.objects.filter(email=email).first()
            if user:
                user.set_password(form.cleaned_data['password'])
                user.save()
                request.session.pop('reset_email', None)
                request.session.pop('reset_verified', None)
                request.session.pop('reset_attempts', None)
                messages.success(request, 'Tu contraseña ha sido cambiada exitosamente. Ahora puedes iniciar sesión.')
                return redirect('login')
    else:
        form = PasswordResetNewPasswordForm()
        
    return render(request, 'usuarios/password_reset_new_password.html', {'form': form})


@login_required
def inspectores_view(request):
    from .forms import InspectorDocumentoForm, InspectorCarpetaForm
    if not request.user.es_inspector:
        messages.error(request, 'No tienes permiso para acceder a Inspectores.')
        return redirect('dashboard')

    if request.method == 'POST':
        if not (request.user.is_superuser or (hasattr(request.user, 'rol') and request.user.rol and request.user.rol.editar_inspectores)):
            messages.error(request, 'No tienes permiso para modificar documentos de inspectores.')
            return redirect_to_previous_page(request, reverse('inspectores'))
            
        accion = request.POST.get('action')
        if accion == 'crear_texto':
            nombre = request.POST.get('nombre_texto')
            descripcion = request.POST.get('descripcion_texto', '')
            contenido = request.POST.get('contenido_texto', '')
            tipo_texto = request.POST.get('tipo', 'General')
            carpeta_id = request.POST.get('carpeta')
            es_privado = request.POST.get('es_privado') == 'on'

            if not nombre or not contenido:
                messages.error(request, 'El título y el contenido son obligatorios.')
                return redirect_to_previous_page(request, reverse('inspectores'))

            from io import BytesIO
            from reportlab.lib.pagesizes import letter
            from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer
            from reportlab.lib.styles import getSampleStyleSheet
            import re
            from django.core.files.base import ContentFile
            
            buffer = BytesIO()
            doc_pdf = SimpleDocTemplate(buffer, pagesize=letter)
            styles = getSampleStyleSheet()
            story = []
            
            story.append(Paragraph(nombre, styles['Title']))
            story.append(Spacer(1, 12))
            
            for line in contenido.split('\n'):
                if line.strip():
                    clean_line = line.strip().replace('<', '&lt;').replace('>', '&gt;')
                    story.append(Paragraph(clean_line, styles['Normal']))
                else:
                    story.append(Spacer(1, 12))
                    
            doc_pdf.build(story)
            pdf_bytes = buffer.getvalue()
            buffer.close()

            safe_filename = re.sub(r'[^a-zA-Z0-9_\-]', '_', nombre) + '.pdf'

            documento = Documento(
                nombre=nombre,
                descripcion=descripcion,
                tipo=tipo_texto,
                subido_por=request.user,
                es_privado=es_privado,
                es_de_inspector=True
            )
            
            if carpeta_id:
                try:
                    documento.carpeta = Carpeta.objects.get(id=carpeta_id, es_de_inspector=True)
                except Carpeta.DoesNotExist:
                    pass
                
            documento.archivo.save(safe_filename, ContentFile(pdf_bytes), save=False)
            documento.save()
            
            messages.success(request, f'Documento "{nombre}" redactado y guardado como PDF exitosamente.')
            return redirect_to_previous_page(request, reverse('inspectores'))
        elif accion == 'crear_carpeta':
            carpeta_form = InspectorCarpetaForm(request.POST, user=request.user)
            if carpeta_form.is_valid():
                carpeta = carpeta_form.save(commit=False)
                carpeta.creado_por = request.user
                carpeta.es_de_inspector = True
                carpeta.save()
                carpeta_form.save_m2m()
                messages.success(request, f'Carpeta "{carpeta.nombre}" creada exitosamente.')
                return redirect_to_previous_page(request, reverse('inspectores'))
            else:
                messages.error(request, f'Error al crear la carpeta: {carpeta_form.errors.as_text()}')
        else:
            form = InspectorDocumentoForm(request.POST, request.FILES, user=request.user)
            if form.is_valid():
                documento = form.save(commit=False)
                documento.subido_por = request.user
                documento.es_de_inspector = True
                documento.save()
                form.save_m2m()
                messages.success(request, f'Documento "{documento.nombre}" subido exitosamente.')
                return redirect_to_previous_page(request, reverse('inspectores'))
            else:
                messages.error(request, f'Error al subir el documento: {form.errors.as_text()}')
    else:
        form = InspectorDocumentoForm(user=request.user)
    
    carpeta_form = InspectorCarpetaForm(user=request.user)
    
    query = request.GET.get('q')
    tipo_archivo = request.GET.get('tipo_archivo')
    tipo_documento = request.GET.get('tipo_documento')
    usuario_id = request.GET.get('usuario')
    ordenar_por = request.GET.get('ordenar_por', '-subido_en')
    carpeta_id = request.GET.get('carpeta')

    documentos = Documento.objects.select_related('subido_por', 'carpeta').filter(es_de_inspector=True)
    carpetas = Carpeta.objects.select_related('creado_por').filter(es_de_inspector=True)

    # Filtro de privacidad: (No es privado) OR (Soy el creador)
    from django.db.models import Q
    documentos = documentos.filter(
        Q(es_privado=False) |
        Q(subido_por=request.user)
    ).distinct()
    
    carpetas = carpetas.filter(
        Q(es_privado=False) |
        Q(creado_por=request.user)
    ).distinct()
            
    carpeta_actual = None
    if carpeta_id:
        try:
            carpeta_actual = carpetas.get(id=carpeta_id)
            documentos = documentos.filter(carpeta=carpeta_actual)
            carpetas = Carpeta.objects.none()
        except Carpeta.DoesNotExist:
            documentos = documentos.filter(carpeta__isnull=True)
    else:
        documentos = documentos.filter(carpeta__isnull=True)

    if query:
        documentos = documentos.filter(
            Q(nombre__icontains=query) |
            Q(descripcion__icontains=query)
        )

    if tipo_archivo:
        if tipo_archivo == 'pdf':
            documentos = documentos.filter(archivo__iendswith='.pdf')
        elif tipo_archivo == 'word':
            documentos = documentos.filter(Q(archivo__iendswith='.doc') | Q(archivo__iendswith='.docx'))
        elif tipo_archivo == 'excel':
            documentos = documentos.filter(Q(archivo__iendswith='.xls') | Q(archivo__iendswith='.xlsx'))
        elif tipo_archivo == 'imagen':
            documentos = documentos.filter(Q(archivo__iendswith='.jpg') | Q(archivo__iendswith='.jpeg') | Q(archivo__iendswith='.png'))

    if tipo_documento:
        documentos = documentos.filter(tipo=tipo_documento)

    if usuario_id:
        documentos = documentos.filter(subido_por__id=usuario_id)

    valid_sorts = ['-subido_en', 'subido_en', 'nombre', '-nombre']
    if ordenar_por in valid_sorts:
        documentos = documentos.order_by(ordenar_por)

    usuarios_con_docs = Usuario.objects.filter(documento__es_de_inspector=True).distinct().order_by('nombre')

    context = {
        'form': form, 
        'carpeta_form': carpeta_form,
        'documentos': documentos, 
        'carpetas': carpetas,
        'carpeta_actual': carpeta_actual,
        'usuarios_con_docs': usuarios_con_docs,
        'tipos_documento': Documento.TIPO_DOCUMENTO_CHOICES
    }
    return render(request, 'usuarios/inspectores.html', context)
