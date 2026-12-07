from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ('usuarios', '0073_voluntarios_historial_y_permisos'),
    ]

    operations = [
        migrations.AddField(
            model_name='aviso',
            name='categoria',
            field=models.CharField(
                choices=[
                    ('comunicado', 'Comunicado'),
                    ('orden_dia', 'Orden del día'),
                    ('citacion', 'Citación'),
                    ('vehiculo', 'Estado de carro'),
                    ('recordatorio', 'Recordatorio'),
                    ('otro', 'Otro'),
                ],
                db_index=True,
                default='comunicado',
                max_length=20,
            ),
        ),
    ]
