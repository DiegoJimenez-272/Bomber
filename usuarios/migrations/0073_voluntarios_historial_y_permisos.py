from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [('usuarios', '0072_licenciamedica_archivo')]

    operations = [
        migrations.AddField(model_name='rol', name='ver_voluntarios', field=models.BooleanField(default=False, verbose_name='Voluntarios')),
        migrations.AddField(model_name='rol', name='editar_voluntarios', field=models.BooleanField(default=False, verbose_name='Administrar historial de voluntarios')),
        migrations.AddField(model_name='rol', name='ver_licencias_voluntarios', field=models.BooleanField(default=False, verbose_name='Licencias y permisos de voluntarios')),
        migrations.AddField(model_name='rol', name='ver_rut_voluntarios', field=models.BooleanField(default=False, verbose_name='Ver RUT en Voluntarios')),
        migrations.AddField(model_name='rol', name='ver_voluntarios_inactivos', field=models.BooleanField(default=False, verbose_name='Ver voluntarios inactivos')),
        migrations.AddField(model_name='rol', name='editar_licencias_voluntarios', field=models.BooleanField(default=False, verbose_name='Administrar licencias y permisos')),
        migrations.CreateModel(
            name='EstadoVoluntario',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('estado', models.CharField(choices=[('aspirante', 'Aspirante'), ('voluntario', 'Voluntario'), ('baja', 'Baja')], max_length=20)),
                ('fecha', models.DateField()),
                ('motivo', models.CharField(blank=True, default='', max_length=255)),
                ('creado_en', models.DateTimeField(auto_now_add=True)),
                ('registrado_por', models.ForeignKey(null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='estados_voluntarios_registrados', to=settings.AUTH_USER_MODEL)),
                ('voluntario', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='historial_estados', to=settings.AUTH_USER_MODEL)),
            ],
            options={'ordering': ['fecha', 'creado_en', 'id'], 'verbose_name': 'Cambio de estado de voluntario', 'verbose_name_plural': 'Historial de estados de voluntarios'},
        ),
        migrations.CreateModel(
            name='CargoVoluntario',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('cargo', models.CharField(max_length=100)),
                ('fecha_inicio', models.DateField()),
                ('fecha_termino', models.DateField(blank=True, null=True)),
                ('creado_en', models.DateTimeField(auto_now_add=True)),
                ('registrado_por', models.ForeignKey(null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='cargos_voluntarios_registrados', to=settings.AUTH_USER_MODEL)),
                ('voluntario', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='historial_cargos', to=settings.AUTH_USER_MODEL)),
            ],
            options={'ordering': ['-fecha_inicio', 'cargo'], 'verbose_name': 'Cargo de voluntario', 'verbose_name_plural': 'Historial de cargos de voluntarios'},
        ),
        migrations.AddField(model_name='licenciamedica', name='tipo', field=models.CharField(choices=[('licencia_medica', 'Licencia médica'), ('permiso_trabajo', 'Permiso por trabajo'), ('permiso_estudio', 'Permiso por estudio'), ('permiso_viaje', 'Permiso por viaje'), ('otro', 'Otro permiso')], default='licencia_medica', max_length=24, verbose_name='Tipo')),
    ]
