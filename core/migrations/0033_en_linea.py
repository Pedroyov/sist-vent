from django.db import migrations


def apagar(apps, schema_editor):
    """La función nueva empieza apagada en los sistemas que ya estaban en uso."""
    for a in apps.get_model("core", "Ajustes").objects.all():
        if "en_linea" not in (a.funciones_inactivas or []):
            a.funciones_inactivas = list(a.funciones_inactivas or []) + ["en_linea"]
            a.save(update_fields=["funciones_inactivas"])


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0032_plan"),
    ]

    operations = [
        migrations.RunPython(apagar, migrations.RunPython.noop),
    ]
