from django.db import migrations, models


def poblar_catalogos(apps, schema_editor):
    Catalogo = apps.get_model('usuarios', 'CatalogoAdministrable')
    Emergencia = apps.get_model('usuarios', 'Emergencia')
    Capacitacion = apps.get_model('usuarios', 'Capacitacion')
    alias = schema_editor.connection.alias

    emergencias = list(Emergencia._meta.get_field('tipo').choices)
    nombres_familia = {
        '10-0': 'Incendio estructural', '10-1': 'Incendio vehicular',
        '10-2': 'Pastizal y agrícola', '10-3': 'Rescate de persona',
        '10-4': 'Rescate vehicular', '10-5': 'Materiales peligrosos',
        '10-6': 'Emanación de gas', '10-7': 'Riesgo eléctrico',
        '10-8': 'Llamado no clasificado', '10-9': 'Otros servicios',
        '10-10': 'Rebrote de fuego', 'otros': 'Otros llamados',
    }
    codigos_vistos = set()
    for orden, (codigo, nombre) in enumerate(emergencias):
        if codigo.casefold() in codigos_vistos:
            continue
        codigos_vistos.add(codigo.casefold())
        partes = codigo.split('-')
        familia = '-'.join(partes[:2]) if len(partes) >= 3 else codigo
        if familia not in nombres_familia:
            familia = 'otros'
        Catalogo.objects.using(alias).update_or_create(
            categoria='tipo_emergencia', codigo=codigo,
            defaults={'nombre': nombre, 'orden': orden, 'activo': True},
        )
        Catalogo.objects.using(alias).update_or_create(
            categoria='clave_emergencia', codigo=codigo,
            defaults={
                'nombre': nombre.split('—', 1)[-1].strip(),
                'familia_codigo': familia,
                'familia_nombre': nombres_familia[familia],
                'orden': orden,
                'activo': True,
            },
        )

    for orden, (codigo, nombre) in enumerate(Capacitacion._meta.get_field('tipo_actividad').choices):
        Catalogo.objects.using(alias).update_or_create(
            categoria='tipo_actividad', codigo=codigo,
            defaults={'nombre': nombre, 'orden': orden, 'activo': True},
        )
    for orden, numero in enumerate(range(20, 31)):
        codigo = f'10-{numero}'
        Catalogo.objects.using(alias).update_or_create(
            categoria='clave_citacion', codigo=codigo,
            defaults={'nombre': codigo, 'orden': orden, 'activo': True},
        )


class Migration(migrations.Migration):
    dependencies = [('usuarios', '0068_citaciones_cursos_facilitadores')]

    operations = [
        migrations.CreateModel(
            name='CatalogoAdministrable',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('categoria', models.CharField(choices=[('tipo_emergencia', 'Tipos de emergencia'), ('clave_emergencia', 'Claves de emergencia'), ('tipo_actividad', 'Tipos de actividad'), ('clave_citacion', 'Claves de citación y cursos')], max_length=32)),
                ('codigo', models.CharField(max_length=50)),
                ('nombre', models.CharField(max_length=220)),
                ('familia_codigo', models.CharField(blank=True, default='', max_length=20)),
                ('familia_nombre', models.CharField(blank=True, default='', max_length=100)),
                ('activo', models.BooleanField(default=True)),
                ('orden', models.PositiveSmallIntegerField(default=0)),
            ],
            options={'verbose_name': 'Elemento de catálogo operativo', 'verbose_name_plural': 'Catálogos operativos', 'ordering': ['categoria', 'orden', 'codigo']},
        ),
        migrations.AddConstraint(
            model_name='catalogoadministrable',
            constraint=models.UniqueConstraint(fields=('categoria', 'codigo'), name='unique_catalogo_admin_categoria_codigo'),
        ),
        migrations.AddField(
            model_name='cursomalla', name='activo',
            field=models.BooleanField(default=True, verbose_name='Activo'),
        ),
        migrations.RunPython(poblar_catalogos, migrations.RunPython.noop),
    ]
