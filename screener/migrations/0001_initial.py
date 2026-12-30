import django.db.models.deletion  # noqa: F401
from django.db import migrations, models

import screener.defaults


def cargar_seguimiento(apps, schema_editor):
    AccionSeguimiento = apps.get_model("screener", "AccionSeguimiento")
    for ticker, minimo, maximo, nota in screener.defaults.WATCHLIST_INICIAL:
        AccionSeguimiento.objects.get_or_create(
            ticker=ticker,
            defaults={"entrada_min": minimo, "entrada_max": maximo, "nota": nota},
        )


class Migration(migrations.Migration):

    initial = True

    dependencies = []

    operations = [
        migrations.CreateModel(
            name="AccionSeguimiento",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("ticker", models.CharField(max_length=12, unique=True)),
                ("entrada_min", models.DecimalField(blank=True, decimal_places=2, max_digits=12, null=True)),
                ("entrada_max", models.DecimalField(blank=True, decimal_places=2, max_digits=12, null=True)),
                ("nota", models.CharField(blank=True, max_length=200)),
                ("creado", models.DateTimeField(auto_now_add=True)),
            ],
            options={"verbose_name": "Acción en seguimiento", "ordering": ["ticker"]},
        ),
        migrations.CreateModel(
            name="CacheDatos",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("clave", models.CharField(max_length=200, unique=True)),
                ("contenido", models.JSONField()),
                ("guardado", models.DateTimeField(auto_now=True)),
            ],
            options={"verbose_name": "Caché de datos del screener"},
        ),
        migrations.CreateModel(
            name="ConfiguracionScreener",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("umbrales", models.JSONField(default=screener.defaults.umbrales_por_defecto)),
                ("enviar_correo", models.BooleanField(default=True)),
                ("actualizado", models.DateTimeField(auto_now=True)),
            ],
            options={"verbose_name": "Configuración del screener"},
        ),
        migrations.CreateModel(
            name="CorridaScreener",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("fecha", models.DateField()),
                ("iniciada", models.DateTimeField(auto_now_add=True)),
                ("terminada", models.DateTimeField(blank=True, null=True)),
                ("estado", models.CharField(choices=[("en_curso", "En curso"), ("ok", "Terminada"), ("error", "Falló")], default="en_curso", max_length=10)),
                ("origen", models.CharField(default="manual", max_length=20)),
                ("total_universo", models.IntegerField(default=0)),
                ("analizadas", models.IntegerField(default=0)),
                ("omitidas", models.IntegerField(default=0)),
                ("pasan_todo", models.IntegerField(default=0)),
                ("resultado", models.JSONField(blank=True, default=dict)),
                ("umbrales_usados", models.JSONField(blank=True, default=dict)),
                ("correo_estado", models.CharField(blank=True, max_length=200)),
                ("error", models.TextField(blank=True)),
                ("duracion_segundos", models.FloatField(blank=True, null=True)),
            ],
            options={"verbose_name": "Corrida del screener", "ordering": ["-iniciada"]},
        ),
        migrations.RunPython(cargar_seguimiento, migrations.RunPython.noop),
    ]
