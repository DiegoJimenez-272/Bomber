from django.db import migrations


def habilitar_novedades_en_roles_administradores(apps, schema_editor):
    Rol = apps.get_model('usuarios', 'Rol')
    Rol.objects.using(schema_editor.connection.alias).filter(nombre__icontains='admin').update(
        ver_novedades=True,
        editar_novedades=True,
    )


class Migration(migrations.Migration):
    dependencies = [
        ('usuarios', '0070_catalogo_auditoria'),
    ]

    operations = [
        migrations.RunPython(
            habilitar_novedades_en_roles_administradores,
            migrations.RunPython.noop,
        ),
    ]
