from django.db import migrations


TIPOS_SERVICIO_ANTERIORES = {
    'reunion_superintendencia': 'Reunión de Superintendencia',
    'reunion_comandancia': 'Reunión de Comandancia',
    'actividad_entidad': 'Actividad solicitada por otra entidad',
    'simulacro': 'Simulacro',
    'otro': 'Otro',
}


def normalizar_clave_servicio_especial(apps, schema_editor):
    Registro = apps.get_model('usuarios', 'RegistroOperativo')
    SalidaTerreno = apps.get_model('usuarios', 'SalidaTerreno')
    alias = schema_editor.connection.alias

    registros = Registro.objects.using(alias).filter(tipo='servicio_especial').exclude(codigo='10-27')
    for registro in registros.iterator():
        codigo_anterior = (registro.codigo or '').strip()
        detalle_anterior = TIPOS_SERVICIO_ANTERIORES.get(codigo_anterior, codigo_anterior)
        informe = (registro.informe or '').strip()
        if detalle_anterior:
            nota = f'Tipo de servicio registrado anteriormente: {detalle_anterior}'
            if nota.casefold() not in informe.casefold():
                informe = '\n'.join(filter(None, [nota, informe]))
        registro.codigo = '10-27'
        registro.informe = informe
        registro.save(using=alias, update_fields=['codigo', 'informe'])

        if registro.salida_terreno_id:
            salida = SalidaTerreno.objects.using(alias).filter(pk=registro.salida_terreno_id).first()
            if salida:
                motivo = 'Servicio especial — 10-27'
                if detalle_anterior:
                    motivo += f' ({detalle_anterior})'
                salida.motivo = motivo[:255]
                salida.save(using=alias, update_fields=['motivo'])


class Migration(migrations.Migration):
    dependencies = [('usuarios', '0073_voluntarios_historial_y_permisos')]

    operations = [
        migrations.RunPython(normalizar_clave_servicio_especial, migrations.RunPython.noop),
    ]
