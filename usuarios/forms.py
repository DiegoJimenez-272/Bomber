import json
from datetime import timedelta
from django import forms
from django.contrib.auth.forms import UserCreationForm, AuthenticationForm, PasswordChangeForm as AuthPasswordChangeForm
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Sum, Case, When, DecimalField, F, Q
from django.utils import timezone
from .models import CatalogoAdministrable, Usuario, Compania, Rol, EspecialidadVoluntario, Proyecto, Documento, Carpeta, SalidaTerreno, SalidaTerrenoUnidad, Emergencia, EmergenciaUnidad, RegistroOperativo, RegistroOperativoUnidad, Capacitacion, CursoMalla, FacilitadorCapacitacion, Mantenimiento, Inventario, CajaChica, Aviso, PasswordResetCode, Vehiculo, RondaVehiculo, LicenciaMedica
from .validators import validar_rut_chileno, formatear_rut, validar_extension_imagen, validar_extension_archivo
from .inventory_permissions import puede_gestionar_inventario_global


class RegistroForm(UserCreationForm):
    email = forms.EmailField(
        label=False,
        widget=forms.EmailInput(attrs={ # Se renderiza manualmente en la plantilla
            'class': 'form-control',
            'placeholder': 'Correo electrónico'
        })
    )
    nombre = forms.CharField(
        label=False,
        widget=forms.TextInput(attrs={
            'class': 'form-control me-1', # Se renderiza manualmente en la plantilla
            'placeholder': 'Nombre'
        })
    )
    apellido = forms.CharField(
        label=False,
        widget=forms.TextInput(attrs={
            'class': 'form-control', # Se renderiza manualmente en la plantilla
            'placeholder': 'Apellido'
        })
    )
    rut = forms.CharField(
        label=False,
        widget=forms.TextInput(attrs={
            'class': 'form-control',
            'placeholder': 'RUT (ej: 12345678-9)'
        })
    )
    clave_radial = forms.CharField(
        label=False,
        required=False,
        widget=forms.TextInput(attrs={
            'class': 'form-control',
            'placeholder': 'Clave Radial (ej: 1-1, 02)'
        })
    )
    compania = forms.ModelChoiceField(
        label=False,
        queryset=Compania.objects.all(),
        widget=forms.Select(attrs={'class': 'form-select'}), # Se renderiza manualmente en la plantilla
        required=False,
        empty_label="Selecciona tu compañía (opcional)"
    )
    foto_perfil = forms.ImageField(
        label="Foto de Perfil (Opcional)",
        required=False,
        widget=forms.FileInput(attrs={'class': 'form-control', 'accept': 'image/*'})
    )

    class Meta:
        model = Usuario
        fields = ['nombre', 'apellido', 'rut', 'clave_radial', 'email', 'compania', 'foto_perfil', 'password1', 'password2']
    
    def clean_rut(self):
        rut = self.cleaned_data.get('rut')
        if rut:
            validar_rut_chileno(rut)
            rut = formatear_rut(rut)
        return rut

    def validate_unique(self):
        # La existencia de correo/RUT se maneja después de verificar el email para
        # evitar revelar qué dato coincide con una cuenta registrada.
        return

    def save(self, commit=True):
        user = super().save(commit=False)
        user.nombre = self.cleaned_data['nombre']
        user.apellido = self.cleaned_data['apellido']
        user.rut = self.cleaned_data['rut']
        user.clave_radial = self.cleaned_data.get('clave_radial')
        user.compania = self.cleaned_data.get('compania')
        # El campo de la foto se maneja directamente por el ModelForm,
        # pero lo asignamos explícitamente si es necesario.
        user.foto_perfil = self.cleaned_data.get('foto_perfil')
        if commit:
            user.save()
        return user
    
    def __init__(self, *args, **kwargs):
        super(RegistroForm, self).__init__(*args, **kwargs)
        # Este código se ejecuta después de que el formulario se ha inicializado (y posiblemente validado).
        # Si hay errores, los recorremos y añadimos la clase 'is-invalid' de Bootstrap al widget del campo correspondiente.
        if self.errors:
            for field_name in self.errors:
                if field_name in self.fields:
                    # Obtiene las clases existentes o un string vacío si no hay ninguna.
                    existing_classes = self.fields[field_name].widget.attrs.get('class', '')
                    self.fields[field_name].widget.attrs['class'] = f'{existing_classes} is-invalid'.strip()

class LoginForm(AuthenticationForm):
    username = forms.EmailField(
        widget=forms.EmailInput(attrs={
            'class': 'form-control',
            'placeholder': 'Correo electrónico'
        })
    )
    password = forms.CharField(
        widget=forms.PasswordInput(attrs={
            'class': 'form-control',
            'placeholder': 'Contraseña'
        })
    )

class AdminUserCreationForm(forms.ModelForm):
    password = forms.CharField(widget=forms.PasswordInput, label="Contraseña")

    class Meta:
        model = Usuario
        fields = ['nombre', 'apellido', 'rut', 'clave_radial', 'email', 'rol', 'compania', 'especialidades', 'is_active', 'is_superuser']

    def clean_rut(self):
        rut = self.cleaned_data.get('rut')
        if rut:
            validar_rut_chileno(rut)
            rut = formatear_rut(rut)
            if Usuario.objects.filter(rut=rut).exists():
                raise forms.ValidationError("Este RUT ya se encuentra registrado en el sistema.")
        return rut

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['rol'].queryset = Rol.objects.all()
        self.fields['rol'].required = False
        self.fields['compania'].queryset = Compania.objects.all()
        self.fields['compania'].required = False
        especialidades = EspecialidadVoluntario.objects.filter(activa=True)
        if self.instance.pk:
            especialidades = EspecialidadVoluntario.objects.filter(Q(activa=True) | Q(voluntarios=self.instance)).distinct()
        self.fields['especialidades'].queryset = especialidades
        self.fields['especialidades'].required = False
        self.fields['especialidades'].widget = forms.CheckboxSelectMultiple(choices=self.fields['especialidades'].choices)
        for field_name, field in self.fields.items():
            if isinstance(field.widget, forms.CheckboxInput):
                field.widget.attrs['class'] = 'form-check-input'
            elif isinstance(field.widget, forms.CheckboxSelectMultiple):
                field.widget.attrs['class'] = 'form-check-input'
            elif isinstance(field.widget, forms.Select):
                field.widget.attrs['class'] = 'form-select'
            else:
                field.widget.attrs['class'] = 'form-control'

        # Añadir clase 'is-invalid' a los campos con errores
        if self.errors:
            for field_name in self.errors:
                if field_name in self.fields:
                    existing_classes = self.fields[field_name].widget.attrs.get('class', '')
                    self.fields[field_name].widget.attrs['class'] = f'{existing_classes} is-invalid'.strip()

    def save(self, commit=True):
        user = super().save(commit=False)
        user.set_password(self.cleaned_data["password"])
        if commit:
            user.save()
            self.save_m2m()
        return user

class AdminUserChangeForm(forms.ModelForm):
    class Meta:
        model = Usuario
        fields = ['nombre', 'apellido', 'rut', 'clave_radial', 'email', 'rol', 'compania', 'especialidades', 'is_active', 'is_superuser']

    def __init__(self, *args, **kwargs):
        # Sacamos 'request' de kwargs para que no interfiera con el __init__ del padre
        self.request = kwargs.pop('request', None)
        super().__init__(*args, **kwargs)
        self.fields['rol'].queryset = Rol.objects.all()
        self.fields['rol'].required = False
        self.fields['compania'].queryset = Compania.objects.all()
        self.fields['compania'].required = False
        # El formulario de edición es compartido por el modal de varios usuarios;
        # incluir todas permite mostrar también especialidades inactivas ya asignadas.
        especialidades = EspecialidadVoluntario.objects.all()
        self.fields['especialidades'].queryset = especialidades
        self.fields['especialidades'].required = False
        self.fields['especialidades'].widget = forms.CheckboxSelectMultiple(choices=self.fields['especialidades'].choices)
        self.fields['especialidades'].label_from_instance = lambda item: f'{item.nombre} (inactiva)' if not item.activa else item.nombre
        for field_name, field in self.fields.items():
            if isinstance(field.widget, forms.CheckboxInput):
                field.widget.attrs['class'] = 'form-check-input'
            elif isinstance(field.widget, forms.CheckboxSelectMultiple):
                field.widget.attrs['class'] = 'form-check-input'
            elif isinstance(field.widget, forms.Select):
                field.widget.attrs['class'] = 'form-select'
            else:
                field.widget.attrs['class'] = 'form-control'
        
        # Añadir clase 'is-invalid' a los campos con errores
        if self.errors:
            for field_name in self.errors:
                if field_name in self.fields:
                    existing_classes = self.fields[field_name].widget.attrs.get('class', '')
                    self.fields[field_name].widget.attrs['class'] = f'{existing_classes} is-invalid'.strip()

        # Usar 'readonly' en lugar de 'disabled' asegura que el navegador sí envíe
        # el valor en la solicitud POST, evitando que el RUT se guarde en blanco.
        self.fields['rut'].widget.attrs['readonly'] = True
        self.fields['rut'].widget.attrs['class'] = self.fields['rut'].widget.attrs.get('class', '') + ' bg-light text-muted'

class RolForm(forms.ModelForm):
    class Meta:
        model = Rol
        fields = [
            'nombre', 'descripcion',
            'ver_resumen_general', 'ver_estadisticas_operativas', 'ver_documentacion', 'ver_escanear_qr', 'ver_inventario',
            'ver_salidas_terreno', 'ver_emergencias', 'ver_capacitaciones', 'ver_malla_curricular', 'ver_mantenimientos', 'ver_proyectos', 'ver_caja_chica',
            'ver_avisos', 'ver_inspectores', 'ver_novedades', 'editar_documentacion', 'editar_inventario', 'gestionar_inventario_todas_companias', 'editar_salidas_terreno',
            'ver_voluntarios', 'editar_voluntarios', 'ver_licencias_voluntarios', 'ver_rut_voluntarios', 'ver_voluntarios_inactivos', 'editar_licencias_voluntarios',
            'editar_emergencias', 'editar_capacitaciones', 'editar_malla_curricular', 'editar_mantenimientos', 'editar_proyectos', 'editar_caja_chica', 'editar_avisos', 'editar_inspectores', 'editar_novedades'
        ]
        widgets = {
            'nombre': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Ej: Capitán', 'list': 'roles-sugeridos'}),
            'descripcion': forms.Textarea(attrs={'class': 'form-control', 'rows': 3, 'placeholder': 'Descripción de las responsabilidades del rol'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Asegurar la clase form-check-input para que se rendericen como Switches
        permisos_fields = [
            'ver_resumen_general', 'ver_estadisticas_operativas', 'ver_documentacion', 'ver_escanear_qr', 'ver_inventario',
            'ver_salidas_terreno', 'ver_emergencias', 'ver_capacitaciones', 'ver_malla_curricular', 'ver_mantenimientos', 'ver_proyectos', 'ver_caja_chica',
            'ver_avisos', 'ver_inspectores', 'ver_novedades', 'editar_documentacion', 'editar_inventario', 'gestionar_inventario_todas_companias', 'editar_salidas_terreno',
            'ver_voluntarios', 'editar_voluntarios', 'ver_licencias_voluntarios', 'ver_rut_voluntarios', 'ver_voluntarios_inactivos', 'editar_licencias_voluntarios',
            'editar_emergencias', 'editar_capacitaciones', 'editar_malla_curricular', 'editar_mantenimientos', 'editar_proyectos', 'editar_caja_chica', 'editar_avisos', 'editar_inspectores', 'editar_novedades'
        ]
        for field in permisos_fields:
            self.fields[field].widget.attrs.update({'class': 'form-check-input'})

    def clean(self):
        cleaned_data = super().clean()
        if cleaned_data.get('editar_novedades') and not cleaned_data.get('ver_novedades'):
            self.add_error('editar_novedades', 'Activa también Ver Novedades para permitir su edición.')
        if cleaned_data.get('gestionar_inventario_todas_companias'):
            if not cleaned_data.get('editar_inventario'):
                self.add_error('gestionar_inventario_todas_companias', 'Activa también Editar Inventario para usar el alcance global.')
            if not cleaned_data.get('ver_inventario'):
                self.add_error('gestionar_inventario_todas_companias', 'Activa también Ver Inventario para usar el alcance global.')
        if cleaned_data.get('editar_malla_curricular') and not cleaned_data.get('ver_malla_curricular'):
            self.add_error('editar_malla_curricular', 'Activa también Ver Malla Curricular para permitir su edición.')
        if cleaned_data.get('editar_licencias_voluntarios') and not cleaned_data.get('ver_licencias_voluntarios'):
            self.add_error('editar_licencias_voluntarios', 'Activa también Ver licencias y permisos para permitir su administración.')
        permisos_voluntarios = (
            'editar_voluntarios', 'ver_licencias_voluntarios', 'editar_licencias_voluntarios',
            'ver_rut_voluntarios', 'ver_voluntarios_inactivos',
        )
        if any(cleaned_data.get(campo) for campo in permisos_voluntarios) and not cleaned_data.get('ver_voluntarios'):
            self.add_error('ver_voluntarios', 'Activa el acceso al módulo Voluntarios para usar sus permisos asociados.')
        return cleaned_data


class IntegrantePorNombreField(forms.ModelChoiceField):
    def prepare_value(self, value):
        if hasattr(value, 'nombre_operativo'):
            return value.nombre_operativo
        if value:
            integrante = self.queryset.filter(pk=value).first()
            if integrante:
                return integrante.nombre_operativo
        return value

    def to_python(self, value):
        if value in self.empty_values:
            if self.required:
                raise ValidationError(self.error_messages['required'], code='required')
            return None
        texto = str(value).strip().casefold()
        integrantes = list(self.queryset)
        for integrante in integrantes:
            if texto == integrante.nombre_operativo.casefold():
                return integrante
        por_nombre = [integrante for integrante in integrantes if integrante.get_full_name().strip().casefold() == texto]
        if len(por_nombre) == 1:
            return por_nombre[0]
        if len(por_nombre) > 1:
            raise ValidationError('Hay integrantes con ese mismo nombre. Usa la clave radial para distinguirlos.', code='ambiguous')
        por_clave = [integrante for integrante in integrantes if (integrante.clave_radial or '').strip().casefold() == texto]
        if len(por_clave) == 1:
            return por_clave[0]
        if len(por_clave) > 1:
            raise ValidationError('Hay integrantes con esa clave radial. Selecciona el nombre completo de la lista.', code='ambiguous')
        raise ValidationError('Selecciona o escribe el nombre de un integrante de la lista.', code='invalid_choice')


class LicenciaMedicaForm(forms.ModelForm):
    integrante = IntegrantePorNombreField(
        queryset=Usuario.objects.none(),
        label='Integrante',
        widget=forms.TextInput(attrs={
            'class': 'form-control',
            'placeholder': 'Escribe el nombre del integrante',
            'autocomplete': 'off',
            'data-integrante-autocomplete': 'true',
        }),
    )

    class Meta:
        model = LicenciaMedica
        fields = ['integrante', 'tipo', 'fecha_inicio', 'fecha_termino', 'archivo']
        widgets = {
            'integrante': forms.Select(attrs={'class': 'form-select'}),
            'tipo': forms.Select(attrs={'class': 'form-select'}),
            'fecha_inicio': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
            'fecha_termino': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
            'archivo': forms.FileInput(attrs={'class': 'form-control', 'accept': '.pdf,.doc,.docx,.xls,.xlsx,.ppt,.pptx,.png,.jpg,.jpeg,.txt,.csv,.zip,.rar'}),
        }

    def clean(self):
        cleaned_data = super().clean()
        inicio = cleaned_data.get('fecha_inicio')
        termino = cleaned_data.get('fecha_termino')
        if inicio and termino and termino < inicio:
            self.add_error('fecha_termino', 'La fecha de término no puede ser anterior al inicio.')
        return cleaned_data


class LicenciaVoluntarioForm(forms.ModelForm):
    class Meta:
        model = LicenciaMedica
        fields = ['tipo', 'fecha_inicio', 'fecha_termino', 'archivo']
        widgets = {
            'tipo': forms.Select(attrs={'class': 'form-select'}),
            'fecha_inicio': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
            'fecha_termino': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
            'archivo': forms.FileInput(attrs={'class': 'form-control', 'accept': '.pdf,.doc,.docx,.png,.jpg,.jpeg'}),
        }

    def clean(self):
        cleaned_data = super().clean()
        inicio, termino = cleaned_data.get('fecha_inicio'), cleaned_data.get('fecha_termino')
        if inicio and termino and termino < inicio:
            self.add_error('fecha_termino', 'La fecha Hasta no puede ser anterior a Desde.')
        return cleaned_data


class EstadoVoluntarioForm(forms.ModelForm):
    class Meta:
        from .models import EstadoVoluntario
        model = EstadoVoluntario
        fields = ['estado', 'fecha', 'motivo']
        widgets = {
            'estado': forms.Select(attrs={'class': 'form-select'}),
            'fecha': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
            'motivo': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Opcional; requerido para baja'}),
        }

    def clean(self):
        cleaned_data = super().clean()
        estado = cleaned_data.get('estado')
        fecha = cleaned_data.get('fecha')
        motivo = (cleaned_data.get('motivo') or '').strip()
        if estado == 'baja' and not motivo:
            self.add_error('motivo', 'Indica el motivo de la baja.')
        if fecha and fecha > timezone.localdate():
            self.add_error('fecha', 'La fecha del cambio no puede estar en el futuro.')
        return cleaned_data


class CargoVoluntarioForm(forms.ModelForm):
    class Meta:
        from .models import CargoVoluntario
        model = CargoVoluntario
        fields = ['cargo', 'fecha_inicio', 'fecha_termino']
        widgets = {
            'cargo': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Ej.: Capitán'}),
            'fecha_inicio': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
            'fecha_termino': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
        }

    def clean(self):
        cleaned_data = super().clean()
        inicio, termino = cleaned_data.get('fecha_inicio'), cleaned_data.get('fecha_termino')
        if inicio and termino and termino < inicio:
            self.add_error('fecha_termino', 'La fecha de término no puede ser anterior al inicio.')
        return cleaned_data

class CompaniaForm(forms.ModelForm):
    generar_inventario = forms.BooleanField(
        label="Añadir inventario base automáticamente",
        required=False,
        initial=True,
        help_text="Creará cascos, botas, mangueras, etc., por defecto para esta compañía."
    )

    class Meta:
        model = Compania
        fields = ['nombre', 'ubicacion', 'logo', 'generar_inventario']
        widgets = {
            'nombre': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Ej: Primera Compañía'}),
            'ubicacion': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Ej: Av. Principal 123, Ciudad'}),
            'logo': forms.FileInput(attrs={'class': 'form-control', 'accept': 'image/*'}),
        }




class ProyectoForm(forms.ModelForm):
    class Meta:
        model = Proyecto
        fields = ['nombre', 'descripcion', 'fecha_inicio', 'fecha_fin', 'presupuesto', 'responsable', 'tipo', 'prioridad']
        widgets = {
            'nombre': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Ej: Construcción de nuevo cuartel'}),
            'descripcion': forms.Textarea(attrs={'class': 'form-control', 'rows': 3, 'placeholder': 'Describa el proyecto y su alcance'}),
            'fecha_inicio': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
            'fecha_fin': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
            'presupuesto': forms.NumberInput(attrs={'class': 'form-control', 'placeholder': 'Ej: 5000000'}),
            'responsable': forms.Select(attrs={'class': 'form-select'}),
            'tipo': forms.RadioSelect(attrs={'class': 'form-check-input'}),
            'prioridad': forms.NumberInput(attrs={'class': 'form-range', 'type': 'range', 'min': '0', 'max': '100'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['responsable'].queryset = Usuario.objects.filter(compania__isnull=False).order_by('nombre')
        self.fields['responsable'].empty_label = "Seleccionar responsable"
        self.fields['responsable'].required = False # Hacemos que este campo no sea obligatorio
        
        if self.errors:
            for field_name in self.errors:
                if field_name in self.fields:
                    existing_classes = self.fields[field_name].widget.attrs.get('class', '')
                    self.fields[field_name].widget.attrs['class'] = f'{existing_classes} is-invalid'.strip()

class CajaChicaForm(forms.ModelForm):
    fecha = forms.DateTimeField(
        label='Fecha y hora',
        initial=lambda: timezone.localtime().replace(second=0, microsecond=0),
        input_formats=['%Y-%m-%dT%H:%M'],
        widget=forms.DateTimeInput(
            attrs={'class': 'form-control', 'type': 'datetime-local'},
            format='%Y-%m-%dT%H:%M',
        ),
    )

    class Meta:
        model = CajaChica
        fields = ['fecha', 'tipo', 'tipo_cuenta', 'monto', 'descripcion', 'documento_adjunto', 'compania']
        widgets = {
            'tipo': forms.Select(attrs={'class': 'form-select'}),
            'tipo_cuenta': forms.Select(attrs={'class': 'form-select'}),
            'monto': forms.NumberInput(attrs={'class': 'form-control', 'placeholder': 'Monto en CLP', 'step': '0.01'}),
            'descripcion': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Ej: Compra de artículos de limpieza'}),
            'documento_adjunto': forms.FileInput(attrs={'class': 'form-control'}),
            'compania': forms.Select(attrs={'class': 'form-select'}),
        }

    def __init__(self, *args, **kwargs):
        self.user = kwargs.pop('user', None)
        super().__init__(*args, **kwargs)
        self.fields['documento_adjunto'].required = False
        self.fields['tipo_cuenta'].required = True
        
        if self.user and not self.user.is_superuser:
            if 'compania' in self.fields:
                del self.fields['compania']
        elif 'compania' in self.fields:
            self.fields['compania'].queryset = Compania.objects.all()
            self.fields['compania'].empty_label = "Caja General (Visible por todos)"
            self.fields['compania'].required = False
            
        if self.errors:
            for field_name in self.errors:
                if field_name in self.fields:
                    existing_classes = self.fields[field_name].widget.attrs.get('class', '')
                    self.fields[field_name].widget.attrs['class'] = f'{existing_classes} is-invalid'.strip()

    def clean(self):
        cleaned_data = super().clean()
        if not cleaned_data.get('tipo_cuenta'):
            self.add_error('tipo_cuenta', 'Selecciona Caja propia o Cuenta bancaria para este movimiento.')
        return cleaned_data

class MultipleFileInput(forms.ClearableFileInput):
    allow_multiple_selected = True

class MultipleFileField(forms.FileField):
    def __init__(self, *args, max_files=None, **kwargs):
        self.max_files = max_files
        kwargs.setdefault("widget", MultipleFileInput())
        super().__init__(*args, **kwargs)

    def clean(self, data, initial=None):
        single_file_clean = super().clean
        if isinstance(data, (list, tuple)):
            if self.required and not data:
                raise ValidationError(self.error_messages['required'], code='required')
            if self.max_files is not None and len(data) > self.max_files:
                raise ValidationError(
                    f'Selecciona como máximo {self.max_files} archivos por carga.',
                    code='max_files',
                )
            result = [single_file_clean(d, initial) for d in data]
        else:
            if self.required and data is None:
                raise ValidationError(self.error_messages['required'], code='required')
            result = [single_file_clean(data, initial)]
        return result


class DevolucionInventarioForm(forms.Form):
    estado_retorno = forms.ChoiceField(
        label='Estado en que se devuelve',
        choices=Inventario.ESTADO_CHOICES,
        widget=forms.Select(attrs={'class': 'form-select'}),
    )
    ubicacion_retorno = forms.CharField(
        label='Ubicación de destino',
        max_length=150,
        initial='Bodega',
        widget=forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Ej: Bodega 1'}),
    )
    observaciones = forms.CharField(
        label='Observaciones',
        required=False,
        widget=forms.Textarea(attrs={'class': 'form-control', 'rows': 3, 'placeholder': 'Detalles de la devolución (opcional)'}),
    )
    acta = forms.FileField(
        label='Acta de entrega/devolución (opcional)',
        required=False,
        validators=[validar_extension_archivo],
        widget=forms.ClearableFileInput(attrs={'class': 'form-control', 'accept': '.pdf,.doc,.docx,.png,.jpg,.jpeg'}),
    )
    fotos = MultipleFileField(
        label='Registro fotográfico (opcional)',
        required=False,
        validators=[validar_extension_imagen],
        widget=MultipleFileInput(attrs={'class': 'form-control', 'accept': '.jpg,.jpeg,.png,.webp'}),
    )

    def clean_fotos(self):
        fotos = [foto for foto in (self.cleaned_data.get('fotos') or []) if foto]
        if len(fotos) > 10:
            raise forms.ValidationError('Puedes adjuntar hasta 10 fotografías por devolución.')
        if sum(foto.size for foto in fotos) > 25 * 1024 * 1024:
            raise forms.ValidationError('El tamaño total de las fotografías no puede superar 25 MB.')
        return fotos

class ArchivoProyectoForm(forms.Form):
    archivos = MultipleFileField(
        widget=MultipleFileInput(attrs={'class': 'form-control', 'name': 'archivos'}),
        required=False
    )

def etiqueta_ruta_carpeta(carpeta):
    nombres = [carpeta.nombre]
    padre = carpeta.padre
    while padre:
        nombres.append(padre.nombre)
        padre = padre.padre
    return ' / '.join(reversed(nombres))


class CarpetaForm(forms.ModelForm):
    class Meta:
        model = Carpeta
        fields = ['nombre', 'compania', 'es_privado', 'padre']
        widgets = {
            'nombre': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Nombre de la carpeta'}),
            'compania': forms.Select(attrs={'class': 'form-select'}),
            'es_privado': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'padre': forms.Select(attrs={'class': 'form-select'}),
        }

    def __init__(self, *args, **kwargs):
        self.user = kwargs.pop('user', None)
        super().__init__(*args, **kwargs)

        if 'padre' in self.fields:
            self.fields['padre'].queryset = Carpeta.objects.filter(es_de_inspector=False)
            self.fields['padre'].label = 'Carpeta principal (opcional)'
            self.fields['padre'].required = False
            self.fields['padre'].empty_label = 'Raíz (sin carpeta principal)'
            self.fields['padre'].label_from_instance = etiqueta_ruta_carpeta
        
        if self.user and not self.user.is_superuser:
            if 'compania' in self.fields:
                del self.fields['compania']
            if 'padre' in self.fields:
                if self.user.compania:
                    self.fields['padre'].queryset = self.fields['padre'].queryset.filter(
                        models.Q(compania=self.user.compania) | models.Q(compania__isnull=True)
                    )
                else:
                    self.fields['padre'].queryset = self.fields['padre'].queryset.filter(compania__isnull=True)
        elif 'compania' in self.fields:
            self.fields['compania'].queryset = Compania.objects.all()
            self.fields['compania'].empty_label = "General (Visible para todos)"
            self.fields['compania'].required = False

class DocumentoForm(forms.ModelForm):
    class Meta:
        model = Documento
        fields = ['nombre', 'descripcion', 'archivo', 'tipo', 'carpeta', 'compania', 'es_privado']
        widgets = {
            'nombre': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Nombre del documento'}),
            'descripcion': forms.Textarea(attrs={'class': 'form-control', 'rows': 3, 'placeholder': 'Descripción breve (opcional)'}),
            'archivo': forms.FileInput(attrs={'class': 'form-control'}),
            'tipo': forms.Select(attrs={'class': 'form-select'}),
            'carpeta': forms.Select(attrs={'class': 'form-select'}),
            'compania': forms.Select(attrs={'class': 'form-select'}),
            'es_privado': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
        }

    def __init__(self, *args, **kwargs):
        self.user = kwargs.pop('user', None)
        super().__init__(*args, **kwargs)
        
        # Ocultar el campo compañía a usuarios normales
        if self.user and not self.user.is_superuser:
            if 'compania' in self.fields:
                del self.fields['compania']
            
            # Filtrar carpetas a las de su compañía o generales
            if self.user.compania:
                self.fields['carpeta'].queryset = Carpeta.objects.filter(
                    models.Q(compania=self.user.compania) | models.Q(compania__isnull=True)
                )
            else:
                self.fields['carpeta'].queryset = Carpeta.objects.filter(compania__isnull=True)
        else:
            if 'compania' in self.fields:
                self.fields['compania'].queryset = Compania.objects.all()
                self.fields['compania'].empty_label = "General (Visible para todos)"
                self.fields['compania'].required = False
            self.fields['carpeta'].queryset = Carpeta.objects.all()

        self.fields['carpeta'].queryset = self.fields['carpeta'].queryset.filter(es_de_inspector=False)
        self.fields['carpeta'].label_from_instance = etiqueta_ruta_carpeta
        
        self.fields['carpeta'].empty_label = "Sin Carpeta (Raíz)"
        self.fields['carpeta'].required = False


class DocumentoLoteForm(forms.Form):
    archivos = MultipleFileField(
        label='Archivos',
        required=False,
        max_files=1000,
        validators=[validar_extension_archivo],
        widget=MultipleFileInput(attrs={
            'class': 'form-control',
            'accept': ','.join(extension for extension in (
                '.pdf', '.doc', '.docx', '.xls', '.xlsx', '.ppt', '.pptx',
                '.png', '.jpg', '.jpeg', '.txt', '.csv', '.zip', '.rar',
            )),
        }),
    )
    descripcion = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={'class': 'form-control', 'rows': 2, 'placeholder': 'Descripción compartida (opcional)'}),
    )
    tipo = forms.ChoiceField(
        choices=Documento.TIPO_DOCUMENTO_CHOICES,
        widget=forms.Select(attrs={'class': 'form-select'}),
    )
    carpeta = forms.ModelChoiceField(
        queryset=Carpeta.objects.none(),
        required=False,
        empty_label='Sin Carpeta (Raíz)',
        widget=forms.Select(attrs={'class': 'form-select'}),
    )
    compania = forms.ModelChoiceField(
        queryset=Compania.objects.none(),
        required=False,
        empty_label='General (Visible por todos)',
        widget=forms.Select(attrs={'class': 'form-select'}),
    )
    es_privado = forms.BooleanField(
        required=False,
        widget=forms.CheckboxInput(attrs={'class': 'form-check-input'}),
    )

    def clean_archivos(self):
        archivos = self.cleaned_data.get('archivos') or []
        if not archivos:
            raise ValidationError('Selecciona al menos un archivo o una carpeta.')
        return archivos

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        carpetas = Carpeta.objects.filter(es_de_inspector=False)
        if user and not user.is_superuser:
            if user.compania_id:
                carpetas = carpetas.filter(
                    models.Q(compania_id=user.compania_id) | models.Q(compania__isnull=True)
                )
            else:
                carpetas = carpetas.filter(compania__isnull=True)
            carpetas = carpetas.filter(
                models.Q(es_privado=False) | models.Q(creado_por=user)
            )
            self.fields.pop('compania')
        else:
            self.fields['compania'].queryset = Compania.objects.all()
        self.fields['carpeta'].queryset = carpetas.distinct()
        self.fields['carpeta'].label_from_instance = etiqueta_ruta_carpeta

class PerfilForm(forms.ModelForm):
    foto_perfil = forms.ImageField(
        label="Cambiar foto de perfil",
        required=False,
        widget=forms.FileInput(attrs={'class': 'form-control', 'accept': 'image/*'})
    )

    class Meta:
        model = Usuario
        fields = ['foto_perfil', 'nombre', 'apellido', 'email', 'clave_radial']
        widgets = {
            'nombre': forms.TextInput(attrs={'class': 'form-control'}),
            'apellido': forms.TextInput(attrs={'class': 'form-control'}),
            'email': forms.EmailInput(attrs={'class': 'form-control'}),
            'clave_radial': forms.TextInput(attrs={'class': 'form-control'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        if self.errors:
            for field_name in self.errors:
                if field_name in self.fields:
                    self.fields[field_name].widget.attrs['class'] += ' is-invalid'

class PasswordChangeForm(AuthPasswordChangeForm):
    old_password = forms.CharField(
        label="Contraseña actual",
        widget=forms.PasswordInput(attrs={'class': 'form-control', 'placeholder': 'Introduce tu contraseña actual'}),
    )
    new_password1 = forms.CharField(
        label="Nueva contraseña",
        widget=forms.PasswordInput(attrs={'class': 'form-control', 'placeholder': 'Introduce tu nueva contraseña'}),
    )
    new_password2 = forms.CharField(
        label="Confirmar nueva contraseña",
        widget=forms.PasswordInput(attrs={'class': 'form-control', 'placeholder': 'Confirma tu nueva contraseña'}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['old_password'].help_text = None

class SalidaTerrenoForm(forms.ModelForm):
    asistencia_unidades = forms.CharField(required=False, widget=forms.HiddenInput())
    unidades = forms.ModelMultipleChoiceField(
        queryset=Vehiculo.objects.none(),
        label="Unidades Involucradas",
        widget=forms.CheckboxSelectMultiple(attrs={'class': 'form-check-input'}),
    )

    class Meta:
        model = SalidaTerreno
        fields = ['motivo', 'direccion', 'fecha_hora_salida', 'fecha_hora_regreso', 'unidades', 'asistencia_unidades', 'kilometraje_salida', 'kilometraje_regreso', 'personal_a_cargo', 'descripcion']
        widgets = {
            'motivo': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Ej: 10-0-1 (Llamado estructural)'}),
            'direccion': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Calle Falsa 123, Comuna'}),
            'fecha_hora_salida': forms.DateTimeInput(attrs={'class': 'form-control', 'type': 'datetime-local'}),
            'fecha_hora_regreso': forms.DateTimeInput(attrs={'class': 'form-control', 'type': 'datetime-local'}),
            'kilometraje_salida': forms.NumberInput(attrs={'class': 'form-control', 'placeholder': 'Km al salir del cuartel', 'min': 0, 'required': True}),
            'kilometraje_regreso': forms.NumberInput(attrs={'class': 'form-control', 'placeholder': 'Km al regresar al cuartel', 'min': 0, 'required': True}),
            'personal_a_cargo': forms.Select(attrs={'class': 'form-select'}),
            'descripcion': forms.Textarea(attrs={'class': 'form-control', 'rows': 4, 'placeholder': 'Detalles del servicio, novedades, etc.'}),
        }
    
    def __init__(self, *args, **kwargs):
        user = kwargs.pop('user', None)
        super().__init__(*args, **kwargs)
        unidades = Vehiculo.objects.select_related('compania').order_by('compania__nombre', 'nombre')
        rol_nombre = getattr(getattr(user, 'rol', None), 'nombre', '') if user else ''
        rol_es_admin = rol_nombre.strip().casefold() in {'admin', 'administrador'}
        if user and not user.is_superuser and not rol_es_admin and user.compania_id:
            unidades = unidades.filter(compania_id=user.compania_id)
        self.fields['unidades'].queryset = unidades
        self.fields['unidades'].label_from_instance = lambda unidad: unidad.nombre
        self.fields['kilometraje_salida'].required = True
        self.fields['kilometraje_regreso'].required = True
        self.fields['personal_a_cargo'].queryset = Usuario.objects.miembros_activos().order_by('apellido', 'nombre')
        self.fields['personal_a_cargo'].empty_label = "Seleccionar responsable"
        self.fields['personal_a_cargo'].label_from_instance = lambda usuario: usuario.nombre_operativo
        if self.errors:
            for field_name in self.errors:
                if field_name in self.fields:
                    existing_classes = self.fields[field_name].widget.attrs.get('class', '')
                    self.fields[field_name].widget.attrs['class'] = f'{existing_classes} is-invalid'.strip()

    def clean_asistencia_unidades(self):
        raw_value = self.cleaned_data.get('asistencia_unidades') or '{}'
        try:
            asistencia = json.loads(raw_value)
        except (TypeError, ValueError):
            raise ValidationError('No se pudo leer la asistencia asignada a las unidades.')

        if not isinstance(asistencia, dict):
            raise ValidationError('La asistencia debe estar organizada por unidad.')

        normalizada = {}
        try:
            for unidad_id, usuarios_ids in asistencia.items():
                unidad_id = str(int(unidad_id))
                if not isinstance(usuarios_ids, list):
                    raise ValueError
                normalizada[unidad_id] = list(dict.fromkeys(int(usuario_id) for usuario_id in usuarios_ids))
        except (TypeError, ValueError):
            raise ValidationError('La lista de asistencia contiene datos inválidos.')
        return normalizada

    def clean(self):
        cleaned_data = super().clean()
        asistencia = cleaned_data.get('asistencia_unidades') or {}
        unidades = cleaned_data.get('unidades') or []
        unidades_ids = {str(unidad.pk) for unidad in unidades}
        if set(asistencia) - unidades_ids:
            self.add_error('asistencia_unidades', 'La asistencia incluye una unidad que no fue seleccionada.')

        todos_los_usuarios = [usuario_id for ids in asistencia.values() for usuario_id in ids]
        if len(todos_los_usuarios) != len(set(todos_los_usuarios)):
            self.add_error('asistencia_unidades', 'Un bombero no puede quedar asignado a más de un carro en la misma salida.')

        usuarios_ids = {usuario_id for ids in asistencia.values() for usuario_id in ids}
        usuarios_activos = set(
            Usuario.objects.miembros_activos().filter(pk__in=usuarios_ids).values_list('pk', flat=True)
        )
        if usuarios_ids - usuarios_activos:
            self.add_error('asistencia_unidades', 'La lista incluye usuarios inactivos o inexistentes.')
        return cleaned_data

    def save_unit_attendance(self, salida):
        asistencia = self.cleaned_data.get('asistencia_unidades') or {}
        unidades = list(salida.unidades.all())
        unidades_ids = [unidad.pk for unidad in unidades]
        SalidaTerrenoUnidad.objects.filter(salida=salida).exclude(unidad_id__in=unidades_ids).delete()

        for unidad in unidades:
            detalle, _ = SalidaTerrenoUnidad.objects.get_or_create(salida=salida, unidad=unidad)
            detalle.asistentes.set(asistencia.get(str(unidad.pk), []))

    def save_operational_record(self, salida, user=None):
        registro = RegistroOperativo.objects.filter(salida_terreno=salida).order_by('-creado_en', '-pk').first()
        motivo = (salida.motivo or '').casefold()
        if registro:
            tipo, codigo = registro.tipo, registro.codigo
        elif '10-27' in motivo or 'servicio especial' in motivo:
            tipo, codigo = 'servicio_especial', 'otro'
        elif '6-14' in motivo or 'combustible' in motivo:
            tipo, codigo = 'combustible_6_14', '6-14'
        elif '6-13' in motivo:
            tipo, codigo = 'se_dirige_6_13', '6-13'
        else:
            tipo, codigo = 'rodaje', ''
        unidades = list(salida.unidades.all().order_by('nombre'))
        inicio = timezone.localtime(salida.fecha_hora_salida) if timezone.is_aware(salida.fecha_hora_salida) else salida.fecha_hora_salida
        regreso = timezone.localtime(salida.fecha_hora_regreso) if salida.fecha_hora_regreso and timezone.is_aware(salida.fecha_hora_regreso) else salida.fecha_hora_regreso
        if not registro:
            registro = RegistroOperativo(salida_terreno=salida, creado_por=user or salida.creado_por)
            abonable_tipo = CatalogoAdministrable.objects.filter(categoria='tipo_operativo', codigo=tipo).values_list('abonable', flat=True).first()
            registro.abonable_al_registrar = True if abonable_tipo is None else abonable_tipo
        registro.tipo = tipo
        registro.codigo = codigo
        registro.fecha_inicio = inicio.date()
        registro.fecha_termino = regreso.date() if regreso else None
        registro.hora_despacho = inicio.time().replace(tzinfo=None)
        registro.hora_llegada = regreso.time().replace(tzinfo=None) if regreso else None
        registro.kilometraje_despacho = salida.kilometraje_salida
        registro.kilometraje_llegada = salida.kilometraje_regreso
        registro.direccion = salida.direccion or ''
        registro.vehiculo = unidades[0] if unidades else None
        registro.maquinista = salida.personal_a_cargo
        registro.informe = salida.descripcion or ''
        registro.save()
        if salida.abonable_al_registrar != registro.abonable_al_registrar:
            salida.abonable_al_registrar = registro.abonable_al_registrar
            salida.save(update_fields=['abonable_al_registrar'])
        unidad_ids = {unidad.pk for unidad in unidades}
        RegistroOperativoUnidad.objects.filter(registro=registro).exclude(unidad_id__in=unidad_ids).delete()
        asistencia_total = set()
        for unidad in unidades:
            detalle = RegistroOperativoUnidad.objects.get_or_create(registro=registro, unidad=unidad)[0]
            asistentes = list(SalidaTerrenoUnidad.objects.filter(salida=salida, unidad=unidad).values_list('asistentes__id', flat=True).exclude(asistentes__id__isnull=True))
            detalle.asistentes.set(asistentes)
            asistencia_total.update(asistentes)
        registro.unidades.set(unidades)
        registro.asistentes.set(asistencia_total)
        compania_ids = {unidad.compania_id for unidad in unidades if unidad.compania_id}
        convocados = set(Usuario.objects.filter(is_active=True, compania_id__in=compania_ids).values_list('pk', flat=True))
        convocados.update(asistencia_total)
        if salida.personal_a_cargo_id:
            convocados.add(salida.personal_a_cargo_id)
        ya_tiene_convocados = salida.convocados.exists()
        if not ya_tiene_convocados:
            salida.convocados.set(convocados)
        else:
            asistentes_snapshot = set(asistencia_total)
            if salida.personal_a_cargo_id:
                asistentes_snapshot.add(salida.personal_a_cargo_id)
            salida.convocados.add(*asistentes_snapshot)
        return registro

    def save(self, commit=True):
        salida = super().save(commit=False)
        unidades = list(self.cleaned_data.get('unidades', []))
        salida.unidades_involucradas = ', '.join(unidad.nombre for unidad in unidades)[:200]
        if commit:
            salida.save()
            self.save_m2m()
            self.save_unit_attendance(salida)
        return salida

class EmergenciaForm(forms.ModelForm):
    CODIGOS_HISTORICOS = {
        '10-0-2', '10-1', '10-2', '10-4-1', '10-4-2', '10-4-3', '10-4-4', '10-4-5',
    }

    unidades = forms.ModelMultipleChoiceField(
        queryset=Vehiculo.objects.none(),
        required=False,
        label='Unidades despachadas',
    )
    asistencia_unidades = forms.CharField(required=False, widget=forms.HiddenInput())
    fecha_termino = forms.DateField(required=False, widget=forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}))
    hora_despacho = forms.TimeField(required=False, widget=forms.TimeInput(attrs={'class': 'form-control', 'type': 'time'}))
    hora_llegada = forms.TimeField(required=False, widget=forms.TimeInput(attrs={'class': 'form-control', 'type': 'time'}))
    kilometraje_despacho = forms.IntegerField(required=False, min_value=0, widget=forms.NumberInput(attrs={'class': 'form-control', 'min': 0, 'step': 1}))
    kilometraje_llegada = forms.IntegerField(required=False, min_value=0, widget=forms.NumberInput(attrs={'class': 'form-control', 'min': 0, 'step': 1}))
    maquinista = forms.ModelChoiceField(queryset=Usuario.objects.none(), required=False, widget=forms.Select(attrs={'class': 'form-select'}))
    instituciones_apoyo = forms.MultipleChoiceField(
        label='Apoyo de otras instituciones', choices=RegistroOperativo.APOYO_CHOICES,
        required=False, widget=forms.CheckboxSelectMultiple,
    )
    apoyo_otro_cuerpo = forms.CharField(required=False, max_length=160, widget=forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Nombre del Cuerpo de Bomberos'}))
    apoyo_otros = forms.CharField(required=False, max_length=255, widget=forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Especifica la institución'}))
    novedades_unidad = forms.CharField(required=False, widget=forms.Textarea(attrs={'class': 'form-control', 'rows': 3, 'placeholder': 'Indica las novedades o “Sin novedad”'}))

    class Meta:
        model = Emergencia
        fields = ['tipo', 'direccion', 'fecha_hora_alarma', 'descripcion', 'unidades', 'asistencia_unidades', 'oficial_a_cargo', 'estado', 'documento_adjunto', 'instituciones_apoyo', 'apoyo_otro_cuerpo', 'apoyo_otros', 'novedades_unidad']
        widgets = {
            'tipo': forms.Select(attrs={'class': 'form-select'}),
            'direccion': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Calle Falsa 123, Comuna'}),
            'fecha_hora_alarma': forms.DateTimeInput(format='%Y-%m-%dT%H:%M', attrs={'class': 'form-control', 'type': 'datetime-local'}),
            'descripcion': forms.Textarea(attrs={'class': 'form-control', 'rows': 4, 'placeholder': 'Detalles del incidente, puntos de referencia, etc.'}),
            'oficial_a_cargo': forms.Select(attrs={'class': 'form-select'}),
            'estado': forms.Select(attrs={'class': 'form-select'}),
            'documento_adjunto': forms.FileInput(attrs={'class': 'form-control'}),
        }

    def __init__(self, *args, **kwargs):
        user = kwargs.pop('user', None)
        super().__init__(*args, **kwargs)
        tipo_actual = self.instance.tipo if self.instance.pk else None
        qs_tipos_catalogo = CatalogoAdministrable.objects.filter(categoria='tipo_emergencia')
        opciones_catalogo = list(qs_tipos_catalogo.filter(activo=True).order_by('orden', 'codigo').values_list('codigo', 'nombre'))
        self.fields['tipo'].choices = [
            choice for choice in Emergencia.TIPO_EMERGENCIA_CHOICES
            if choice[0] not in self.CODIGOS_HISTORICOS or choice[0] == tipo_actual
        ]
        if qs_tipos_catalogo.exists():
            self.fields['tipo'].choices = [choice for choice in opciones_catalogo if choice[0] not in self.CODIGOS_HISTORICOS or choice[0] == tipo_actual]
            if tipo_actual and all(code != tipo_actual for code, _ in self.fields['tipo'].choices):
                self.fields['tipo'].choices = list(self.fields['tipo'].choices) + [(tipo_actual, self.instance.get_tipo_display())]
            elif not self.instance.pk and any(code == 'otro' for code, _ in self.fields['tipo'].choices):
                self.initial['tipo'] = 'otro'
        unidades = Vehiculo.objects.select_related('compania').order_by('compania__nombre', 'nombre')
        self.fields['unidades'].queryset = unidades
        self.fields['unidades'].label_from_instance = lambda unidad: f"{unidad.nombre} — {unidad.compania.nombre}"
        oficiales_activos = Usuario.objects.miembros_activos().order_by('apellido', 'nombre')
        self.fields['oficial_a_cargo'].queryset = oficiales_activos
        if self.instance.pk and self.instance.oficial_a_cargo_id and not oficiales_activos.filter(pk=self.instance.oficial_a_cargo_id).exists():
            self.fields['oficial_a_cargo'].queryset = oficiales_activos | Usuario.objects.filter(pk=self.instance.oficial_a_cargo_id)
        self.fields['oficial_a_cargo'].empty_label = "Seleccionar oficial a cargo"
        self.fields['oficial_a_cargo'].label_from_instance = lambda usuario: usuario.nombre_operativo
        maquinistas = Usuario.objects.miembros_activos().filter(especialidades__slug='maquinista', especialidades__activa=True).order_by('clave_radial', 'apellido', 'nombre').distinct()
        self.fields['maquinista'].queryset = maquinistas
        self.fields['maquinista'].empty_label = 'Seleccionar maquinista'
        self.fields['maquinista'].label_from_instance = lambda usuario: usuario.nombre_operativo
        registro_operativo = RegistroOperativo.objects.filter(emergencia_id=self.instance.pk).select_related('maquinista').order_by('-creado_en', '-pk').first() if self.instance.pk else None
        alarma = self.instance.fecha_hora_alarma if self.instance.pk else None
        if registro_operativo:
            if registro_operativo.obac_voluntario_id and not self.fields['oficial_a_cargo'].queryset.filter(pk=registro_operativo.obac_voluntario_id).exists():
                self.fields['oficial_a_cargo'].queryset = self.fields['oficial_a_cargo'].queryset | Usuario.objects.filter(pk=registro_operativo.obac_voluntario_id)
            self.initial.setdefault('oficial_a_cargo', registro_operativo.obac_voluntario_id)
            fecha_termino = registro_operativo.fecha_termino
            if fecha_termino is None and alarma:
                local_alarma = timezone.localtime(alarma) if timezone.is_aware(alarma) else alarma
                fecha_termino = local_alarma.date()
                hora_despacho = registro_operativo.hora_despacho or local_alarma.time().replace(tzinfo=None)
                if registro_operativo.hora_llegada and registro_operativo.hora_llegada < hora_despacho:
                    fecha_termino += timedelta(days=1)
            self.initial.setdefault('fecha_termino', fecha_termino)
            self.initial.setdefault('hora_despacho', registro_operativo.hora_despacho)
            self.initial.setdefault('hora_llegada', registro_operativo.hora_llegada)
            self.initial.setdefault('kilometraje_despacho', registro_operativo.kilometraje_despacho)
            self.initial.setdefault('kilometraje_llegada', registro_operativo.kilometraje_llegada)
            self.initial.setdefault('maquinista', registro_operativo.maquinista_id)
            if registro_operativo.maquinista_id and not maquinistas.filter(pk=registro_operativo.maquinista_id).exists():
                self.fields['maquinista'].queryset = maquinistas | Usuario.objects.filter(pk=registro_operativo.maquinista_id)
        elif alarma:
            local_alarma = timezone.localtime(alarma) if timezone.is_aware(alarma) else alarma
            self.initial.setdefault('hora_despacho', local_alarma.time().replace(tzinfo=None))
            fecha_termino = local_alarma.date()
            if self.initial.get('hora_llegada') and self.initial.get('hora_despacho') and self.initial['hora_llegada'] < self.initial['hora_despacho']:
                fecha_termino += timedelta(days=1)
            self.initial.setdefault('fecha_termino', fecha_termino)
        self.fields['direccion'].required = False
        self.fields['fecha_hora_alarma'].required = False
        self.fields['descripcion'].required = False
        self.fields['documento_adjunto'].required = False

        if self.errors:
            for field_name in self.errors:
                if field_name in self.fields:
                    existing_classes = self.fields[field_name].widget.attrs.get('class', '')
                    self.fields[field_name].widget.attrs['class'] = f'{existing_classes} is-invalid'.strip()

    def clean_asistencia_unidades(self):
        raw_value = self.cleaned_data.get('asistencia_unidades') or '{}'
        try:
            asistencia = json.loads(raw_value)
        except (TypeError, ValueError):
            raise ValidationError('No se pudo leer la asistencia asignada a las unidades.')

        if not isinstance(asistencia, dict):
            raise ValidationError('La asistencia debe estar organizada por unidad.')

        normalizada = {}
        try:
            for unidad_id, usuarios_ids in asistencia.items():
                unidad_id = str(int(unidad_id))
                if not isinstance(usuarios_ids, list):
                    raise ValueError
                normalizada[unidad_id] = list(dict.fromkeys(int(usuario_id) for usuario_id in usuarios_ids))
        except (TypeError, ValueError):
            raise ValidationError('La lista de asistencia contiene datos inválidos.')
        return normalizada

    def clean(self):
        cleaned_data = super().clean()
        asistencia = cleaned_data.get('asistencia_unidades') or {}
        unidades = cleaned_data.get('unidades') or []
        unidades_ids = {str(unidad.pk) for unidad in unidades}
        if set(asistencia) - unidades_ids:
            self.add_error('asistencia_unidades', 'La asistencia incluye una unidad que no fue seleccionada.')

        todos_los_usuarios = [usuario_id for ids in asistencia.values() for usuario_id in ids]
        if len(todos_los_usuarios) != len(set(todos_los_usuarios)):
            self.add_error('asistencia_unidades', 'Un bombero no puede quedar asignado a más de un carro en la emergencia.')

        usuarios_ids = set(todos_los_usuarios)
        usuarios_activos = set(
            Usuario.objects.miembros_activos().filter(pk__in=usuarios_ids).values_list('pk', flat=True)
        )
        if usuarios_ids - usuarios_activos:
            self.add_error('asistencia_unidades', 'La lista incluye usuarios inactivos o inexistentes.')
        apoyos = set(cleaned_data.get('instituciones_apoyo') or [])
        if 'otro_cuerpo' in apoyos and not cleaned_data.get('apoyo_otro_cuerpo'):
            self.add_error('apoyo_otro_cuerpo', 'Indica el nombre del Cuerpo de Bomberos.')
        if 'otros' in apoyos and not cleaned_data.get('apoyo_otros'):
            self.add_error('apoyo_otros', 'Describe la institución de apoyo.')
        se_guarda_completo = 'guardar_completo' in self.data or (
            'guardar_incompleto' not in self.data
            and (not self.instance.pk or self.instance.registro_completado)
        )
        if se_guarda_completo:
            for campo, etiqueta in (
                ('fecha_hora_alarma', 'fecha y hora de alarma'),
                ('hora_despacho', 'hora de despacho'),
                ('hora_llegada', 'hora de llegada'),
                ('maquinista', 'maquinista'),
            ):
                if not cleaned_data.get(campo):
                    self.add_error(campo, f'Para finalizar, registra {etiqueta}.')
            if cleaned_data.get('fecha_hora_alarma') and cleaned_data.get('hora_despacho') and cleaned_data.get('hora_llegada'):
                desde = (cleaned_data['fecha_hora_alarma'].date(), cleaned_data['hora_despacho'])
                fecha_termino = cleaned_data.get('fecha_termino') or desde[0]
                hasta = (fecha_termino, cleaned_data['hora_llegada'])
                if hasta <= desde:
                    self.add_error('hora_llegada', 'La llegada debe ser posterior al despacho; indica la fecha de llegada si cruzó medianoche.')
            kilometraje_despacho = cleaned_data.get('kilometraje_despacho')
            kilometraje_llegada = cleaned_data.get('kilometraje_llegada')
            if kilometraje_despacho is not None and kilometraje_llegada is not None and kilometraje_llegada < kilometraje_despacho:
                self.add_error('kilometraje_llegada', 'El kilometraje de llegada no puede ser menor que el de despacho.')
        return cleaned_data

    def save_unit_attendance(self, emergencia):
        asistencia = self.cleaned_data.get('asistencia_unidades') or {}
        unidades = list(self.cleaned_data.get('unidades') or [])
        unidades_ids = [unidad.pk for unidad in unidades]
        EmergenciaUnidad.objects.filter(emergencia=emergencia).exclude(unidad_id__in=unidades_ids).delete()
        emergencia.unidades_despachadas = ', '.join(unidad.nombre for unidad in unidades)[:100]
        emergencia.save(update_fields=['unidades_despachadas'])

        for unidad in unidades:
            detalle, _ = EmergenciaUnidad.objects.get_or_create(emergencia=emergencia, unidad=unidad)
            detalle.asistentes.set(asistencia.get(str(unidad.pk), []))

    def save(self, commit=True):
        emergencia = super().save(commit=False)
        unidades = list(self.cleaned_data.get('unidades') or [])
        emergencia.unidades_despachadas = ', '.join(unidad.nombre for unidad in unidades)[:100]
        if commit:
            emergencia.save()
            self.save_m2m()
            self.save_unit_attendance(emergencia)
        return emergencia

    def save_operational_record(self, emergencia, user=None):
        registro = RegistroOperativo.objects.filter(emergencia=emergencia).order_by('-creado_en', '-pk').first()
        fecha_alarma = emergencia.fecha_hora_alarma
        local_alarma = timezone.localtime(fecha_alarma) if fecha_alarma and timezone.is_aware(fecha_alarma) else fecha_alarma
        unidades = list(self.cleaned_data.get('unidades') or [])
        tipo = 'emergencia_vehicular' if emergencia.tipo.startswith('10-4') else 'emergencia'
        if not registro:
            registro = RegistroOperativo(emergencia=emergencia, creado_por=user or emergencia.creado_por)
        registro.tipo = tipo
        registro.codigo = emergencia.tipo
        registro.fecha_inicio = local_alarma.date() if local_alarma else timezone.localdate()
        registro.fecha_termino = self.cleaned_data.get('fecha_termino') or registro.fecha_inicio
        registro.hora_despacho = self.cleaned_data.get('hora_despacho') or (local_alarma.time().replace(tzinfo=None) if local_alarma else None)
        registro.hora_llegada = self.cleaned_data.get('hora_llegada')
        registro.kilometraje_despacho = self.cleaned_data.get('kilometraje_despacho')
        registro.kilometraje_llegada = self.cleaned_data.get('kilometraje_llegada')
        registro.direccion = emergencia.direccion or ''
        registro.vehiculo = unidades[0] if unidades else None
        registro.maquinista = self.cleaned_data.get('maquinista')
        registro.obac = emergencia.oficial_a_cargo.get_full_name() if emergencia.oficial_a_cargo_id else ''
        registro.obac_voluntario = emergencia.oficial_a_cargo
        registro.informe = emergencia.descripcion or ''
        registro.instituciones_apoyo = self.cleaned_data.get('instituciones_apoyo') or []
        registro.apoyo_otro_cuerpo = (self.cleaned_data.get('apoyo_otro_cuerpo') or '').strip()
        registro.apoyo_otros = (self.cleaned_data.get('apoyo_otros') or '').strip()
        registro.novedades_unidad = (self.cleaned_data.get('novedades_unidad') or '').strip()
        registro.save()
        asistencia = self.cleaned_data.get('asistencia_unidades') or {}
        unidad_ids = {unidad.pk for unidad in unidades}
        RegistroOperativoUnidad.objects.filter(registro=registro).exclude(unidad_id__in=unidad_ids).delete()
        asistencia_total = set()
        for unidad in unidades:
            detalle = RegistroOperativoUnidad.objects.get_or_create(registro=registro, unidad=unidad)[0]
            ids = asistencia.get(str(unidad.pk), [])
            detalle.asistentes.set(ids)
            asistencia_total.update(ids)
        registro.unidades.set(unidades)
        registro.asistentes.set(asistencia_total)
        return registro

class ReunionForm(forms.ModelForm):
    class Meta:
        model = Capacitacion
        fields = ['nombre', 'fecha_inicio', 'descripcion', 'asistentes', 'companias_invitadas', 'documento_adjunto']
        widgets = {
            'nombre': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Nombre de la reunión'}),
            'fecha_inicio': forms.DateTimeInput(format='%Y-%m-%dT%H:%M', attrs={'class': 'form-control', 'type': 'datetime-local'}),
            'descripcion': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
            'asistentes': forms.SelectMultiple(attrs={'class': 'form-select select2-multiple', 'data-placeholder': 'Seleccionar asistentes...'}),
            'companias_invitadas': forms.CheckboxSelectMultiple(attrs={'class': 'form-check-input comp-filter-cb'}),
            'documento_adjunto': forms.FileInput(attrs={'class': 'form-control'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['asistentes'].queryset = Usuario.objects.miembros_activos().order_by('apellido', 'nombre')
        self.fields['asistentes'].label_from_instance = lambda usuario: usuario.nombre_operativo
        
    def save(self, commit=True):
        instance = super().save(commit=False)
        instance.tipo_actividad = 'Reunión'
        instance.malla = 'Otros'
        instance.lugar = 'No especificado'
        instance.instructor = 'No especificado'
        if commit:
            instance.save()
            self.save_m2m()
        return instance

class CapacitacionForm(forms.ModelForm):
    facilitador_seleccionado = forms.ChoiceField(
        label='Instructor o entidad externa', required=False,
        widget=forms.Select(attrs={'class': 'form-select'}),
    )
    facilitador_otro = forms.CharField(
        label='Especifica instructor o entidad', required=False, max_length=150,
        widget=forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Escribe el nombre'}),
    )
    enviar_invitacion = forms.BooleanField(
        label="Enviar invitación como notificación",
        required=False,
        initial=False,
        widget=forms.CheckboxInput(attrs={'class': 'form-check-input'})
    )
    audiencia = forms.ChoiceField(
        label="¿A quién invitar?",
        choices=[
            ('general', 'General (Todos los miembros activos)'),
            ('especificos', 'Solo a los asistentes seleccionados abajo')
        ],
        initial='general',
        widget=forms.RadioSelect(attrs={'class': 'form-check-input'}),
        required=False
    )

    class Meta:
        model = Capacitacion
        fields = ['nombre', 'tipo_actividad', 'clave_citacion_curso', 'malla', 'curso_malla', 'descripcion', 'fecha_inicio', 'fecha_fin', 'lugar', 'cupos', 'companias_invitadas', 'asistentes']
        widgets = {
            'nombre': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Ej: Curso de Rescate Vehicular Nivel I'}),
            'tipo_actividad': forms.Select(attrs={'class': 'form-select'}),
            'clave_citacion_curso': forms.Select(attrs={'class': 'form-select'}),
            'malla': forms.Select(attrs={'class': 'form-select'}),
            'curso_malla': forms.Select(attrs={'class': 'form-select'}),
            'descripcion': forms.Textarea(attrs={'class': 'form-control', 'rows': 3, 'placeholder': 'Objetivos, temas a tratar, etc.'}),
            'fecha_inicio': forms.DateTimeInput(format='%Y-%m-%dT%H:%M', attrs={'class': 'form-control', 'type': 'datetime-local'}),
            'fecha_fin': forms.DateTimeInput(format='%Y-%m-%dT%H:%M', attrs={'class': 'form-control', 'type': 'datetime-local'}),
            'lugar': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Ej: Cuartel General, Campo de entrenamiento'}),
            'cupos': forms.NumberInput(attrs={'class': 'form-control'}),
            'asistentes': forms.CheckboxSelectMultiple(attrs={'class': 'form-check-input'}),
            'companias_invitadas': forms.CheckboxSelectMultiple(attrs={'class': 'form-check-input comp-filter-cb'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['asistentes'].queryset = Usuario.objects.miembros_activos().order_by('apellido', 'nombre')
        self.fields['asistentes'].label_from_instance = lambda usuario: usuario.nombre_operativo
        self.fields['asistentes'].required = False
        self.fields['companias_invitadas'].queryset = Compania.objects.all().order_by('nombre')
        self.fields['companias_invitadas'].required = False
        self.fields['fecha_fin'].required = False
        self.fields['cupos'].required = False
        self.fields['nombre'].required = False
        cursos_malla = CursoMalla.objects.filter(activo=True)
        if self.instance.pk and self.instance.curso_malla_id:
            cursos_malla = CursoMalla.objects.filter(Q(activo=True) | Q(pk=self.instance.curso_malla_id))
        self.fields['curso_malla'].queryset = cursos_malla.order_by('nivel', 'orden', 'nombre')
        self.fields['curso_malla'].required = False
        self.fields['curso_malla'].empty_label = 'No vincular a un curso oficial'
        self.fields['clave_citacion_curso'].required = False
        qs_claves_citacion = CatalogoAdministrable.objects.filter(categoria='clave_citacion')
        claves_citacion = list(qs_claves_citacion.filter(activo=True).order_by('orden', 'codigo').values_list('codigo', 'nombre'))
        self.fields['clave_citacion_curso'].choices = [('', 'Seleccionar citación o curso')] + (claves_citacion if qs_claves_citacion.exists() else Capacitacion.CLAVES_CITACION_CURSO)
        if self.instance.pk and self.instance.clave_citacion_curso and all(code != self.instance.clave_citacion_curso for code, _ in self.fields['clave_citacion_curso'].choices):
            self.fields['clave_citacion_curso'].choices = list(self.fields['clave_citacion_curso'].choices) + [(self.instance.clave_citacion_curso, f'{self.instance.clave_citacion_curso} (histórica)')]
        qs_tipos_actividad = CatalogoAdministrable.objects.filter(categoria='tipo_actividad')
        tipos_actividad = list(qs_tipos_actividad.filter(activo=True).order_by('orden', 'codigo').values_list('codigo', 'nombre'))
        if qs_tipos_actividad.exists():
            self.fields['tipo_actividad'].choices = tipos_actividad
            tipo_actual = getattr(self.instance, 'tipo_actividad', '') if self.instance.pk else ''
            if tipo_actual and all(code != tipo_actual for code, _ in tipos_actividad):
                self.fields['tipo_actividad'].choices = tipos_actividad + [(tipo_actual, f'{tipo_actual} (histórico)')]
        facilitadores = FacilitadorCapacitacion.objects.filter(activo=True)
        if self.instance.pk and self.instance.facilitador_id:
            facilitadores = FacilitadorCapacitacion.objects.filter(Q(activo=True) | Q(pk=self.instance.facilitador_id)).distinct()
        opciones_facilitador = [('', 'Seleccionar instructor o entidad')] + [
            (str(item.pk), f'{item.nombre} ({item.get_tipo_display()})')
            for item in facilitadores.order_by('tipo', 'nombre')
        ] + [('__otro__', 'Otro')]
        self.fields['facilitador_seleccionado'].choices = opciones_facilitador
        if self.instance.pk:
            if self.instance.facilitador_id:
                self.initial['facilitador_seleccionado'] = str(self.instance.facilitador_id)
            elif self.instance.instructor and self.instance.instructor != 'No especificado':
                self.initial['facilitador_seleccionado'] = '__otro__'
                self.initial['facilitador_otro'] = self.instance.instructor

        tipo_actividad = self.data.get('tipo_actividad') if self.is_bound else getattr(self.instance, 'tipo_actividad', 'Curso')
        if tipo_actividad == 'Curso' and not self.instance.pk:
            self.fields['clave_citacion_curso'].required = True
        if tipo_actividad == 'Reunión':
            for field_name in ('malla', 'lugar', 'facilitador_seleccionado', 'facilitador_otro'):
                self.fields[field_name].required = False

        # Agregar clases a los radios
        for _, radio in self.fields['audiencia'].choices:
            pass  # Radios se manejan en la plantilla
        for field_name, field in self.fields.items():
            if self.errors.get(field_name):
                field.widget.attrs['class'] = f"{field.widget.attrs.get('class', '')} is-invalid".strip()

    def clean(self):
        cleaned_data = super().clean()
        tipo_actividad = cleaned_data.get('tipo_actividad')
        seleccionado = cleaned_data.get('facilitador_seleccionado')
        otro = (cleaned_data.get('facilitador_otro') or '').strip()
        if tipo_actividad == 'Curso' and not seleccionado:
            self.add_error('facilitador_seleccionado', 'Selecciona un instructor o entidad, o elige “Otro”.')
        if not cleaned_data.get('nombre'):
            curso_oficial = cleaned_data.get('curso_malla')
            if tipo_actividad == 'Curso' and curso_oficial:
                cleaned_data['nombre'] = curso_oficial.nombre
            else:
                self.add_error('nombre', 'Ingresa el nombre de la actividad.')
        if seleccionado == '__otro__' and tipo_actividad != 'Reunión' and not otro:
            self.add_error('facilitador_otro', 'Escribe el nombre del instructor o entidad externa.')
        if tipo_actividad != 'Curso' and cleaned_data.get('curso_malla'):
            self.add_error('curso_malla', 'Solo puedes vincular un curso oficial cuando el tipo es “Curso”.')
        return cleaned_data

    def save(self, commit=True):
        instance = super().save(commit=False)
        facilitador_seleccionado = self.cleaned_data.get('facilitador_seleccionado')
        if facilitador_seleccionado == '__otro__':
            instance.facilitador = None
            instance.instructor = (self.cleaned_data.get('facilitador_otro') or '').strip() or 'No especificado'
        elif facilitador_seleccionado:
            instance.facilitador = FacilitadorCapacitacion.objects.get(pk=facilitador_seleccionado)
            instance.instructor = instance.facilitador.nombre
        elif instance.tipo_actividad != 'Reunión':
            instance.facilitador = None
            instance.instructor = 'No especificado'
        if instance.curso_malla_id and instance.tipo_actividad == 'Curso':
            instance.malla = instance.curso_malla.nivel
            if not instance.nombre.strip():
                instance.nombre = instance.curso_malla.nombre
        else:
            instance.curso_malla = None
        if instance.tipo_actividad == 'Reunión':
            instance.malla = 'Otros'
            instance.lugar = 'No especificado'
            instance.instructor = 'No especificado'
            instance.facilitador = None
            instance.fecha_fin = None
            instance.cupos = None
        if commit:
            instance.save()
            self.save_m2m()
        return instance

class MantenimientoForm(forms.ModelForm):
    caja_descuento = forms.ChoiceField(
        label="Cuenta de Origen",
        required=False,
        widget=forms.Select(attrs={'class': 'form-select'})
    )
    tipo_cuenta = forms.ChoiceField(
        label="Tipo de cuenta",
        required=False,
        choices=[('', 'Seleccionar tipo de cuenta...')] + CajaChica.TIPO_CUENTA_CHOICES + [('no_aplica', 'No aplica')],
        widget=forms.Select(attrs={'class': 'form-select'})
    )

    class Meta:
        model = Mantenimiento
        fields = ['fecha', 'fecha_resolucion', 'vehiculo', 'costo', 'tipo', 'responsable', 'descripcion']
        widgets = {
            'fecha': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
            'fecha_resolucion': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
            'vehiculo': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Ej: Toyota - ABC123'}),
            'costo': forms.NumberInput(attrs={'class': 'form-control', 'placeholder': 'Ingresa el monto total', 'step': '0.01'}),
            'tipo': forms.RadioSelect(attrs={'class': 'form-check-input'}),
            'responsable': forms.Select(attrs={'class': 'form-select'}),
            'descripcion': forms.Textarea(attrs={'class': 'form-control', 'rows': 3, 'placeholder': 'Describe detalladamente el mantenimiento realizado...'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        
        if not self.instance.pk:
            opciones_caja = [('', 'Seleccionar caja a descontar...')]
            opciones_caja.append(('sin_costo', 'Sin costo / No aplica'))
            opciones_caja.append(('general', 'Caja General (Global)'))
            for c in Compania.objects.all():
                opciones_caja.append((str(c.id), f'Caja {c.nombre}'))
            self.fields['caja_descuento'].choices = opciones_caja
        elif 'caja_descuento' in self.fields:
            del self.fields['caja_descuento']
            del self.fields['tipo_cuenta']

        self.fields['responsable'].queryset = Usuario.objects.miembros_activos().order_by('nombre')
        self.fields['responsable'].empty_label = "Seleccionar responsable"
        self.fields['responsable'].required = True

        if self.errors:
            for field_name in self.errors:
                if field_name in self.fields:
                    # Para RadioSelect, el error se maneja mejor en la plantilla
                    if not isinstance(self.fields[field_name].widget, forms.RadioSelect):
                        existing_classes = self.fields[field_name].widget.attrs.get('class', '')
                        self.fields[field_name].widget.attrs['class'] = f'{existing_classes} is-invalid'.strip()

    def clean(self):
        cleaned_data = super().clean()
        costo = cleaned_data.get('costo')
        responsable = cleaned_data.get('responsable')
        caja_descuento = cleaned_data.get('caja_descuento')

        if not self.instance.pk and costo and costo > 0:
            tipo_cuenta = cleaned_data.get('tipo_cuenta')
            if not caja_descuento and tipo_cuenta != 'no_aplica':
                self.add_error('caja_descuento', 'Debe seleccionar una Cuenta de Origen para descontar los fondos.')
                self.add_error('costo', 'Falta seleccionar la Cuenta de Origen (verifique que el campo exista en el formulario HTML).')
            elif caja_descuento != 'sin_costo' and tipo_cuenta != 'no_aplica':
                if not tipo_cuenta:
                    self.add_error('tipo_cuenta', 'Selecciona Caja propia o Cuenta bancaria.')
                if tipo_cuenta:
                    compania_q = Compania.objects.filter(id=int(caja_descuento)).first() if caja_descuento != 'general' else None
                    saldo_dict = CajaChica.objects.filter(compania=compania_q, tipo_cuenta=tipo_cuenta).aggregate(
                        saldo=Sum(Case(When(tipo='Ingreso', then=F('monto')), When(tipo='Egreso', then=-F('monto')), output_field=DecimalField()))
                    )
                    saldo = saldo_dict['saldo'] or 0
                    if saldo < costo:
                        nombre_caja = f"la Caja {compania_q.nombre}" if compania_q else "la Caja General"
                        nombre_cuenta = dict(CajaChica.TIPO_CUENTA_CHOICES).get(tipo_cuenta, 'cuenta seleccionada')
                        self.add_error('costo', f'Fondos insuficientes en {nombre_caja} ({nombre_cuenta}). Saldo disponible: ${saldo:,.0f}')
        
        return cleaned_data

class ArchivoMantenimientoForm(forms.Form):
    archivos = MultipleFileField(
        label="Documentos adjuntos",
        widget=MultipleFileInput(attrs={
            'class': 'form-control', 
            'id': 'file-upload' # Coincide con el label del HTML
        }),
        required=False
    )

class InventarioForm(forms.ModelForm):
    cantidad = forms.IntegerField(min_value=1, initial=1, label="Cantidad a registrar", widget=forms.NumberInput(attrs={'class': 'form-control'}))
    valor = forms.CharField(
        label="Valor ($)",
        required=False,
        widget=forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Ej: 50.000 o 50000', 'inputmode': 'numeric'})
    )

    class Meta:
        model = Inventario
        # La compañía se determina en la vista según la compañía activa o la del usuario.
        fields = ['nombre', 'ubicacion', 'estado', 'fecha_adquisicion', 'valor']
        widgets = {
            'nombre': forms.TextInput(attrs={'class': 'form-control', 'list': 'datalist-items', 'placeholder': 'Ej: Casco de bombero, Motosierra...'}),
            'ubicacion': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Ej: Bodega 1, Carro B-2'}),
            'estado': forms.Select(attrs={'class': 'form-select'}),
            'fecha_adquisicion': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
        }

    def clean_valor(self):
        val = self.cleaned_data.get('valor')
        if val:
            val = str(val).replace('.', '').replace(',', '')
            if val.isdigit():
                return int(val)
            else:
                raise forms.ValidationError("Ingrese un valor numérico válido.")
        return None

    def __init__(self, *args, **kwargs):
        self.user = kwargs.pop('user', None)
        super().__init__(*args, **kwargs)
        self.fields['fecha_adquisicion'].required = False
        
        if self.errors:
            for field_name in self.errors:
                if field_name in self.fields:
                    existing_classes = self.fields[field_name].widget.attrs.get('class', '')
                    self.fields[field_name].widget.attrs['class'] = f'{existing_classes} is-invalid'.strip()

class VehiculoForm(forms.ModelForm):
    marca = forms.CharField(
        label="Marca",
        max_length=80,
        widget=forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Ej: Mercedes-Benz'})
    )
    modelo = forms.CharField(
        label="Modelo",
        max_length=80,
        widget=forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Ej: Atego 1726'})
    )
    anio_fabricacion = forms.IntegerField(
        label="Año de fabricación",
        required=True,
        min_value=1900,
        widget=forms.NumberInput(attrs={'class': 'form-control', 'min': 1900, 'inputmode': 'numeric'})
    )
    anio_puesta_servicio = forms.IntegerField(
        label="Año de puesta en servicio en la institución",
        required=True,
        min_value=1900,
        widget=forms.NumberInput(attrs={'class': 'form-control', 'min': 1900, 'inputmode': 'numeric'})
    )

    class Meta:
        model = Vehiculo
        fields = ['nombre', 'compania', 'patente', 'descripcion', 'marca', 'modelo', 'anio_fabricacion', 'anio_puesta_servicio', 'estado', 'responsable_documentacion']
        widgets = {
            'nombre': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Ej: B-1, RX-2'}),
            'compania': forms.Select(attrs={'class': 'form-select'}),
            'patente': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Ej: AB-CD-12'}),
            'descripcion': forms.Textarea(attrs={'class': 'form-control', 'rows': 3, 'placeholder': 'Descripción del vehículo (marca, función, etc.)'}),
            'estado': forms.Select(attrs={'class': 'form-select'}),
            'responsable_documentacion': forms.Select(attrs={'class': 'form-select'}),
        }

    def __init__(self, *args, **kwargs):
        self.user = kwargs.pop('user', None)
        super().__init__(*args, **kwargs)
        current_year = timezone.localdate().year
        for field_name in ('anio_fabricacion', 'anio_puesta_servicio'):
            self.fields[field_name].max_value = current_year
            self.fields[field_name].widget.attrs['max'] = current_year
        if self.user and not puede_gestionar_inventario_global(self.user):
            if 'compania' in self.fields:
                del self.fields['compania']
        self.fields['responsable_documentacion'].label = 'Responsable de documentación (recibe avisos)'
        self.fields['responsable_documentacion'].required = False
        compania_id = self.instance.compania_id if self.instance and self.instance.pk else None
        if self.data.get('compania'):
            compania_id = self.data.get('compania')
        if not compania_id and self.user:
            compania_id = self.user.compania_id
        responsables = Usuario.objects.miembros_activos().order_by('apellido', 'nombre')
        if compania_id:
            responsables = responsables.filter(compania_id=compania_id)
        else:
            responsables = responsables.none()
        self.fields['responsable_documentacion'].queryset = responsables

    def clean(self):
        cleaned_data = super().clean()
        anio_fabricacion = cleaned_data.get('anio_fabricacion')
        anio_puesta_servicio = cleaned_data.get('anio_puesta_servicio')
        if anio_fabricacion and anio_puesta_servicio and anio_puesta_servicio < anio_fabricacion:
            self.add_error('anio_puesta_servicio', 'El año de puesta en servicio no puede ser anterior al año de fabricación.')
        return cleaned_data


class VehiculoHojaVidaForm(forms.ModelForm):
    class Meta:
        model = Vehiculo
        fields = [
            'combustible', 'capacidad_estanque_litros', 'capacidad_estanque_agua_litros',
            'capacidad_bomba', 'capacidad_bomba_unidad', 'horometro',
            'neumaticos_estado', 'neumaticos_ultimo_cambio', 'bateria_fecha_instalacion',
        ]
        widgets = {
            'combustible': forms.Select(attrs={'class': 'form-select'}),
            'capacidad_estanque_litros': forms.NumberInput(attrs={'class': 'form-control', 'min': '0', 'step': '0.01', 'placeholder': 'Litros'}),
            'capacidad_estanque_agua_litros': forms.NumberInput(attrs={'class': 'form-control', 'min': '0', 'step': '0.01', 'placeholder': 'Litros'}),
            'capacidad_bomba': forms.NumberInput(attrs={'class': 'form-control', 'min': '0', 'step': '0.01', 'placeholder': 'Capacidad'}),
            'capacidad_bomba_unidad': forms.Select(attrs={'class': 'form-select'}),
            'horometro': forms.NumberInput(attrs={'class': 'form-control', 'min': '0', 'step': '0.1', 'placeholder': 'Horas'}),
            'neumaticos_estado': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Estado general de los neumáticos'}),
            'neumaticos_ultimo_cambio': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
            'bateria_fecha_instalacion': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
        }


class VehiculoDocumentacionForm(forms.ModelForm):
    class Meta:
        model = Vehiculo
        fields = [
            'revision_tecnica_vencimiento', 'revision_tecnica_archivo',
            'permiso_circulacion_vencimiento', 'permiso_circulacion_archivo',
            'soap_vencimiento', 'seguro_numero_poliza', 'seguro_vencimiento',
            'responsable_documentacion',
        ]
        widgets = {
            'revision_tecnica_vencimiento': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
            'revision_tecnica_archivo': forms.ClearableFileInput(attrs={'class': 'form-control', 'accept': '.pdf,.jpg,.jpeg,.png,.doc,.docx'}),
            'permiso_circulacion_vencimiento': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
            'permiso_circulacion_archivo': forms.ClearableFileInput(attrs={'class': 'form-control', 'accept': '.pdf,.jpg,.jpeg,.png,.doc,.docx'}),
            'soap_vencimiento': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
            'seguro_numero_poliza': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Número de póliza'}),
            'seguro_vencimiento': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
            'responsable_documentacion': forms.Select(attrs={'class': 'form-select'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['responsable_documentacion'].label = 'Persona responsable que recibirá las notificaciones'
        self.fields['responsable_documentacion'].required = True
        if self.instance and self.instance.compania_id:
            self.fields['responsable_documentacion'].queryset = Usuario.objects.miembros_activos().filter(
                compania_id=self.instance.compania_id
            ).order_by('apellido', 'nombre')
        else:
            self.fields['responsable_documentacion'].queryset = Usuario.objects.none()
        for name in ('revision_tecnica_archivo', 'permiso_circulacion_archivo'):
            widget = self.fields[name].widget
            widget.initial_text = 'Archivo guardado'
            widget.input_text = 'Subir archivo nuevo'
            widget.clear_checkbox_label = 'Quitar archivo actual'


class RondaVehiculoForm(forms.ModelForm):
    class Meta:
        model = RondaVehiculo
        fields = ['tipo_hallazgo', 'detalle', 'estado_operativo']
        widgets = {
            'tipo_hallazgo': forms.Select(attrs={'class': 'form-select'}),
            'detalle': forms.Textarea(attrs={
                'class': 'form-control',
                'rows': 3,
                'placeholder': 'Describe la falla, observación o confirma que no hubo novedades.',
            }),
            'estado_operativo': forms.Select(attrs={'class': 'form-select'}),
        }

class InventarioEditForm(forms.ModelForm):
    valor = forms.CharField(
        label="Valor ($)",
        required=False,
        widget=forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Ej: 50.000', 'inputmode': 'numeric'})
    )

    class Meta:
        model = Inventario
        fields = ['nombre', 'compania', 'asignado_a', 'asignado_a_vehiculo', 'ubicacion', 'estado', 'fecha_adquisicion', 'valor']
        widgets = {
            'nombre': forms.TextInput(attrs={'class': 'form-control', 'list': 'datalist-items', 'placeholder': 'Ej: Casco de bombero, Motosierra...'}),
            'compania': forms.Select(attrs={'class': 'form-select'}),
            'asignado_a': forms.Select(attrs={'class': 'form-select'}),
            'asignado_a_vehiculo': forms.Select(attrs={'class': 'form-select'}),
            'ubicacion': forms.TextInput(attrs={'class': 'form-control'}),
            'estado': forms.Select(attrs={'class': 'form-select'}),
            'fecha_adquisicion': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
        }
        
    def clean_valor(self):
        val = self.cleaned_data.get('valor')
        if val:
            val = str(val).replace('.', '').replace(',', '')
            if val.isdigit():
                return int(val)
            else:
                raise forms.ValidationError("Ingrese un valor numérico válido.")
        return None

    def __init__(self, *args, **kwargs):
        self.user = kwargs.pop('user', None)
        super().__init__(*args, **kwargs)
        
        # Para roles globales, los usuarios y vehículos corresponden a la compañía elegida.
        compania_id = self.instance.compania_id if self.instance and self.instance.pk else None
        if self.user and puede_gestionar_inventario_global(self.user):
            compania_id = self.data.get('compania') or compania_id

        if compania_id:
            self.fields['asignado_a'].queryset = Usuario.objects.miembros_activos().filter(compania_id=compania_id).order_by('nombre')
            self.fields['asignado_a_vehiculo'].queryset = Vehiculo.objects.filter(compania_id=compania_id).order_by('nombre')
        else:
            self.fields['asignado_a'].queryset = Usuario.objects.miembros_activos().order_by('nombre')
            self.fields['asignado_a_vehiculo'].queryset = Vehiculo.objects.filter().order_by('nombre')
            
        self.fields['asignado_a'].empty_label = "Sin asignar / Bodega"
        self.fields['asignado_a'].required = False
        self.fields['asignado_a_vehiculo'].empty_label = "Sin asignar / Bodega"
        self.fields['asignado_a_vehiculo'].required = False
        self.fields['fecha_adquisicion'].required = False
        
        if self.user and not puede_gestionar_inventario_global(self.user):
            if 'compania' in self.fields:
                del self.fields['compania']
        elif 'compania' in self.fields:
            self.fields['compania'].queryset = Compania.objects.all()
            self.fields['compania'].empty_label = "Seleccionar compañía"

    def clean(self):
        cleaned_data = super().clean()
        asignado_a = cleaned_data.get('asignado_a')
        asignado_a_vehiculo = cleaned_data.get('asignado_a_vehiculo')
        compania = cleaned_data.get('compania') or getattr(self.instance, 'compania', None)

        if asignado_a and asignado_a_vehiculo:
            raise forms.ValidationError("Un ítem no puede estar asignado a un voluntario y a un carro al mismo tiempo.")
        if asignado_a and asignado_a.compania_id != getattr(compania, 'id', None):
            self.add_error('asignado_a', 'El usuario debe pertenecer a la misma compañía que el ítem.')
        if asignado_a_vehiculo and asignado_a_vehiculo.compania_id != getattr(compania, 'id', None):
            self.add_error('asignado_a_vehiculo', 'El carro debe pertenecer a la misma compañía que el ítem.')
        return cleaned_data

class InventarioGroupEditForm(forms.Form):
    cantidad = forms.IntegerField(
        label="Nueva Cantidad",
        min_value=1,
        widget=forms.NumberInput(attrs={'class': 'form-control', 'min': '1', 'step': '1'})
    )
    nombre = forms.CharField(
        label="Nuevo Nombre del Ítem",
        widget=forms.TextInput(attrs={'class': 'form-control', 'list': 'datalist-items'})
    )
    compania = forms.ModelChoiceField(
        queryset=Compania.objects.all(),
        label="Nueva Compañía",
        widget=forms.Select(attrs={'class': 'form-select'}),
        empty_label="Sin cambiar"
    )
    ubicacion = forms.CharField(
        label="Nueva Ubicación",
        widget=forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Ej: Bodega 2, Carro B-1'})
    )
    estado = forms.ChoiceField(
        label="Nuevo Estado",
        choices=Inventario.ESTADO_CHOICES,
        widget=forms.Select(attrs={'class': 'form-select'})
    )
    fecha_adquisicion = forms.DateField(
        label="Nueva Fecha de Adquisición",
        required=False,
        widget=forms.DateInput(attrs={'class': 'form-control', 'type': 'date'})
    )
    valor = forms.CharField(
        label="Nuevo Valor ($)",
        required=False,
        widget=forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Ej: 50.000', 'inputmode': 'numeric'})
    )

    def __init__(self, *args, **kwargs):
        user = kwargs.pop('user', None)
        super().__init__(*args, **kwargs)
        self.fields['compania'].required = False
        if user and not puede_gestionar_inventario_global(user):
            if user.compania_id:
                self.fields['compania'].queryset = Compania.objects.filter(pk=user.compania_id)
            else:
                self.fields['compania'].queryset = Compania.objects.none()

    def clean_valor(self):
        val = self.cleaned_data.get('valor')
        if val:
            val = str(val).replace('.', '').replace(',', '')
            if val.isdigit():
                return int(val)
            else:
                raise forms.ValidationError("Ingrese un valor numérico válido.")
        return None

class ReporteErrorForm(forms.Form):
    nombre = forms.CharField(
        label="Nombre del error",
        max_length=120,
        widget=forms.TextInput(attrs={
            'class': 'form-control',
            'placeholder': 'Ej.: No carga el inventario',
            'autocomplete': 'off',
        }),
    )
    descripcion = forms.CharField(
        label="Descripción del error",
        max_length=5000,
        widget=forms.Textarea(attrs={
            'class': 'form-control',
            'rows': 5,
            'placeholder': 'Describe qué ocurrió y qué pasos permiten reproducirlo.',
        }),
    )


class AvisoForm(forms.ModelForm):
    enviar_correo = forms.BooleanField(
        required=False,
        initial=False,
        label='Enviar también por correo',
        help_text='La campanita y el tablón se actualizan siempre. Marca esta opción para enviar una copia por email.',
        widget=forms.CheckboxInput(attrs={'class': 'form-check-input'}),
    )
    usuarios = forms.ModelMultipleChoiceField(
        queryset=Usuario.objects.none(),
        widget=forms.CheckboxSelectMultiple(attrs={'class': 'form-check-input'}),
        label="Seleccionar Destinatarios"
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['usuarios'].queryset = Usuario.objects.filter(is_active=True).exclude(
            clave_radial__iexact='programador'
        ).select_related('compania').order_by(
            'compania__nombre', 'apellido', 'nombre'
        )
        self.fields['usuarios'].label_from_instance = lambda usuario: usuario.nombre_operativo or 'Usuario sin nombre'

    class Meta:
        model = Aviso
        fields = ['categoria', 'titulo', 'mensaje']
        widgets = {
            'categoria': forms.Select(attrs={'class': 'form-select'}),
            'titulo': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Ej: Reunión Extraordinaria o Aviso Importante'}),
            'mensaje': forms.Textarea(attrs={'class': 'form-control', 'rows': 4, 'placeholder': 'Escribe el mensaje del aviso...'}),
        }

class PasswordResetRequestForm(forms.Form):
    email = forms.EmailField(
        widget=forms.EmailInput(attrs={'class': 'form-control', 'placeholder': 'Ingresa tu correo electrónico'})
    )

class PasswordResetVerifyForm(forms.Form):
    codigo = forms.CharField(
        max_length=6, 
        widget=forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Código de 6 dígitos', 'autocomplete': 'off'})
    )

class PasswordResetNewPasswordForm(forms.Form):
    password = forms.CharField(widget=forms.PasswordInput(attrs={'class': 'form-control', 'placeholder': 'Nueva contraseña'}))
    password_confirm = forms.CharField(widget=forms.PasswordInput(attrs={'class': 'form-control', 'placeholder': 'Confirmar nueva contraseña'}))

    def clean(self):
        cleaned_data = super().clean()
        p1 = cleaned_data.get('password')
        p2 = cleaned_data.get('password_confirm')
        if p1 and p2 and p1 != p2:
            self.add_error('password_confirm', 'Las contraseñas no coinciden.')
        return cleaned_data
class InspectorDocumentoForm(DocumentoForm):
    class Meta(DocumentoForm.Meta):
        fields = ['nombre', 'descripcion', 'archivo', 'tipo', 'carpeta', 'es_privado']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if 'compania' in self.fields:
            del self.fields['compania']
        if 'carpeta' in self.fields:
            self.fields['carpeta'].queryset = Carpeta.objects.filter(es_de_inspector=True)

class InspectorCarpetaForm(CarpetaForm):
    class Meta(CarpetaForm.Meta):
        fields = ['nombre', 'es_privado']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if 'compania' in self.fields:
            del self.fields['compania']
        if 'padre' in self.fields:
            self.fields['padre'].queryset = Carpeta.objects.filter(es_de_inspector=True)
