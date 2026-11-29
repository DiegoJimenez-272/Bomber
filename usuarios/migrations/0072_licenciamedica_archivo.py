from django.db import migrations, models
import usuarios.validators


class Migration(migrations.Migration):
    dependencies = [
        ('usuarios', '0071_habilitar_novedades_roles_administradores'),
    ]

    operations = [
        migrations.AddField(
            model_name='licenciamedica',
            name='archivo',
            field=models.FileField(
                blank=True,
                null=True,
                upload_to=usuarios.validators.SecureFilePath('novedades/licencias_medicas/'),
                validators=[usuarios.validators.validar_extension_archivo],
                verbose_name='Documento adjunto',
            ),
        ),
    ]
