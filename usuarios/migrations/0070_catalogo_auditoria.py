from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ('usuarios', '0069_catalogos_administrables'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='CatalogoAuditoria',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('entidad', models.CharField(max_length=50)),
                ('objeto_id', models.PositiveBigIntegerField()),
                ('objeto_nombre', models.CharField(max_length=220)),
                ('accion', models.CharField(choices=[('crear', 'Creación'), ('editar', 'Edición'), ('desactivar', 'Desactivación'), ('reactivar', 'Reactivación')], max_length=20)),
                ('cambios', models.JSONField(blank=True, default=dict)),
                ('fecha', models.DateTimeField(auto_now_add=True)),
                ('usuario', models.ForeignKey(null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='cambios_catalogos', to=settings.AUTH_USER_MODEL)),
            ],
            options={'verbose_name': 'Cambio de catálogo', 'verbose_name_plural': 'Historial de cambios de catálogos', 'ordering': ['-fecha']},
        ),
    ]
