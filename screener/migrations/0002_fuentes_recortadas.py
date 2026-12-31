# Sólo crea la tabla nueva del screener; no toca ninguna otra tabla.
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("screener", "0001_initial"),
    ]

    operations = [
        migrations.CreateModel(
            name="FuenteDatos",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("fuente", models.CharField(max_length=20)),
                ("clave", models.CharField(max_length=120)),
                ("contenido", models.JSONField()),
                ("version", models.CharField(blank=True, max_length=40)),
                ("consultado", models.DateTimeField()),
                ("ultimo_intento", models.DateTimeField(blank=True, null=True)),
                ("ultimo_error", models.CharField(blank=True, max_length=300)),
                ("tamano", models.IntegerField(default=0)),
            ],
            options={
                "verbose_name": "Fuente de datos del screener",
                "constraints": [models.UniqueConstraint(fields=("fuente", "clave"), name="screener_fuente_clave_unica")],
            },
        ),
    ]
