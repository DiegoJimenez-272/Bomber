from django.db import migrations, models


SUBTIPOS_SERVICIO = {
    'Reunión de Superintendencia': 'reunion_superintendencia',
    'Reunión de Comandancia': 'reunion_comandancia',
    'Actividad solicitada por otra entidad': 'actividad_entidad',
    'Simulacro': 'simulacro',
    'Otro': 'otro',
}
ETIQUETAS_SUBTIPO = {codigo: etiqueta for etiqueta, codigo in SUBTIPOS_SERVICIO.items()}


def restaurar_subtipos(apps, schema_editor):
    Registro = apps.get_model('usuarios', 'RegistroOperativo')
    SalidaTerreno = apps.get_model('usuarios', 'SalidaTerreno')
    alias = schema_editor.connection.alias
    prefijo_migracion = 'Tipo de servicio registrado anteriormente: '

    for registro in Registro.objects.using(alias).filter(tipo='servicio_especial').iterator():
        informe = (registro.informe or '').strip()
        lineas = informe.splitlines()
        nota = next((linea for linea in lineas if linea.startswith(prefijo_migracion)), None)
        detalle = nota[len(prefijo_migracion):].strip() if nota else ''
        if nota:
            codigo_anterior = SUBTIPOS_SERVICIO.get(detalle, detalle)
            if registro.codigo == '10-27' and codigo_anterior:
                registro.codigo = codigo_anterior
            lineas.remove(nota)
            registro.informe = '\n'.join(lineas).strip()
            registro.save(using=alias, update_fields=['codigo', 'informe'])

        if registro.salida_terreno_id:
            salida = SalidaTerreno.objects.using(alias).filter(pk=registro.salida_terreno_id).first()
            if salida:
                tipo_detalle = detalle or ETIQUETAS_SUBTIPO.get(registro.codigo, registro.codigo or 'Servicio Especial')
                salida.motivo = f'Servicio Especial (10-27) — {tipo_detalle}'[:255]
                salida.save(using=alias, update_fields=['motivo'])

    for salida in SalidaTerreno.objects.using(alias).filter(motivo__istartswith='Servicio especial').iterator():
        if salida.motivo.startswith('Servicio Especial (10-27)'):
            continue
        resto = salida.motivo[len('Servicio especial'):]
        salida.motivo = f'Servicio Especial (10-27){resto}'[:255]
        salida.save(using=alias, update_fields=['motivo'])


class Migration(migrations.Migration):
    dependencies = [('usuarios', '0074_servicio_especial_clave_10_27')]

    operations = [
        migrations.RunPython(restaurar_subtipos, migrations.RunPython.noop),
        migrations.AlterField(
            model_name='registrooperativo',
            name='tipo',
            field=models.CharField(choices=[
                ('emergencia', 'Emergencia'),
                ('emergencia_vehicular', 'Emergencia vehicular (10-4)'),
                ('servicio_especial', 'Servicio Especial (10-27)'),
                ('practica_maquinista', 'Práctica de aspirante a maquinista (6-18)'),
                ('rodaje', 'Rodaje'),
                ('se_dirige_6_13', 'Se dirige a (6-13)'),
                ('rodaje_6_13', 'Registro histórico: Se dirige a (6-13) — Rodaje'),
                ('combustible_6_14', 'Carga de combustible (6-14)'),
                ('ronda_maquinistas', 'Ronda de maquinistas'),
                ('llegada_cuartel', 'Voluntarios llegados al cuartel'),
            ], max_length=32),
        ),
    ]
