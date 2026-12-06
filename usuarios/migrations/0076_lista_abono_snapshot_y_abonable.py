from django.conf import settings
from django.db import migrations, models


TIPOS_OPERATIVOS_ABONABLES = [
    ('servicio_especial', 'Servicio Especial (10-27)'),
    ('practica_maquinista', 'Práctica de aspirante a maquinista (6-18)'),
    ('rodaje', 'Rodaje'),
    ('se_dirige_6_13', 'Se dirige a (6-13)'),
    ('rodaje_6_13', 'Registro histórico: Se dirige a (6-13) — Rodaje'),
    ('combustible_6_14', 'Carga de combustible (6-14)'),
]


def crear_catalogo_operativo(apps, schema_editor):
    Catalogo = apps.get_model('usuarios', 'CatalogoAdministrable')
    db = schema_editor.connection.alias
    for orden, (codigo, nombre) in enumerate(TIPOS_OPERATIVOS_ABONABLES, start=1):
        Catalogo.objects.using(db).get_or_create(
            categoria='tipo_operativo', codigo=codigo,
            defaults={'nombre': nombre, 'orden': orden, 'activo': True, 'abonable': True},
        )


def reconstruir_convocatorias_historicas(apps, schema_editor):
    """Fija una sola vez la nómina aproximada para registros antiguos."""
    db = schema_editor.connection.alias
    Usuario = apps.get_model('usuarios', 'Usuario')
    Capacitacion = apps.get_model('usuarios', 'Capacitacion')
    Emergencia = apps.get_model('usuarios', 'Emergencia')
    EmergenciaUnidad = apps.get_model('usuarios', 'EmergenciaUnidad')
    SalidaTerreno = apps.get_model('usuarios', 'SalidaTerreno')
    SalidaTerrenoUnidad = apps.get_model('usuarios', 'SalidaTerrenoUnidad')

    def guardar_nominacion(registro, compania_ids, asistentes):
        ids = set(asistentes)
        if compania_ids:
            ids.update(Usuario.objects.using(db).filter(
                is_active=True, compania_id__in=compania_ids,
            ).values_list('pk', flat=True))
        if ids:
            registro.convocados.add(*ids)

    for actividad in Capacitacion.objects.using(db).iterator():
        companias = set(actividad.companias_invitadas.values_list('pk', flat=True))
        asistentes = set(actividad.asistentes.values_list('pk', flat=True))
        guardar_nominacion(actividad, companias, asistentes)

    for emergencia in Emergencia.objects.using(db).iterator():
        detalles = EmergenciaUnidad.objects.using(db).filter(emergencia_id=emergencia.pk).select_related('unidad')
        companias = set(detalles.exclude(unidad__compania_id__isnull=True).values_list('unidad__compania_id', flat=True))
        asistentes = set(emergencia.asistentes.values_list('pk', flat=True))
        for detalle in detalles:
            asistentes.update(detalle.asistentes.values_list('pk', flat=True))
        if asistentes:
            companias.update(Usuario.objects.using(db).filter(pk__in=asistentes).exclude(compania_id__isnull=True).values_list('compania_id', flat=True))
        guardar_nominacion(emergencia, companias, asistentes)

    for salida in SalidaTerreno.objects.using(db).iterator():
        detalles = SalidaTerrenoUnidad.objects.using(db).filter(salida_id=salida.pk).select_related('unidad')
        companias = set(detalles.exclude(unidad__compania_id__isnull=True).values_list('unidad__compania_id', flat=True))
        asistentes = set()
        for detalle in detalles:
            asistentes.update(detalle.asistentes.values_list('pk', flat=True))
        if salida.personal_a_cargo_id:
            asistentes.add(salida.personal_a_cargo_id)
        registro = salida.registros_operativos.order_by('-creado_en', '-pk').first()
        if registro:
            if registro.maquinista_id:
                asistentes.add(registro.maquinista_id)
            asistentes.update(registro.asistentes.values_list('pk', flat=True))
        if asistentes:
            companias.update(Usuario.objects.using(db).filter(pk__in=asistentes).exclude(compania_id__isnull=True).values_list('compania_id', flat=True))
        guardar_nominacion(salida, companias, asistentes)


class Migration(migrations.Migration):
    dependencies = [
        ('usuarios', '0075_restaurar_subtipos_servicio_especial'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name='catalogoadministrable', name='abonable',
            field=models.BooleanField(default=True, verbose_name='Abonable'),
        ),
        migrations.AlterField(
            model_name='catalogoadministrable', name='categoria',
            field=models.CharField(choices=[('tipo_emergencia', 'Tipos de emergencia'), ('clave_emergencia', 'Claves de emergencia'), ('tipo_actividad', 'Tipos de actividad'), ('clave_citacion', 'Claves de citación y cursos'), ('tipo_operativo', 'Tipos de actividad operativa')], max_length=32),
        ),
        migrations.AddField(
            model_name='cursomalla', name='abonable',
            field=models.BooleanField(default=True, verbose_name='Abonable'),
        ),
        migrations.AddField(
            model_name='capacitacion', name='abonable_al_registrar',
            field=models.BooleanField(default=True, verbose_name='Abonable al registrar'),
        ),
        migrations.AddField(
            model_name='registrooperativo', name='abonable_al_registrar',
            field=models.BooleanField(default=True, verbose_name='Abonable al registrar'),
        ),
        migrations.AddField(
            model_name='salidaterreno', name='abonable_al_registrar',
            field=models.BooleanField(default=True, verbose_name='Abonable al registrar'),
        ),
        migrations.AddField(
            model_name='salidaterreno', name='convocados',
            field=models.ManyToManyField(blank=True, related_name='salidas_convocadas', to=settings.AUTH_USER_MODEL),
        ),
        migrations.AddField(
            model_name='capacitacion', name='convocados',
            field=models.ManyToManyField(blank=True, related_name='capacitaciones_convocadas', to=settings.AUTH_USER_MODEL),
        ),
        migrations.AddField(
            model_name='emergencia', name='convocados',
            field=models.ManyToManyField(blank=True, related_name='emergencias_convocadas', to=settings.AUTH_USER_MODEL),
        ),
        migrations.RunPython(crear_catalogo_operativo, migrations.RunPython.noop),
        migrations.RunPython(reconstruir_convocatorias_historicas, migrations.RunPython.noop),
    ]
