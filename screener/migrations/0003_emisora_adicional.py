# Sólo crea la tabla nueva del screener; no toca ninguna otra tabla.
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("screener", "0002_fuentes_recortadas"),
    ]

    operations = [
        migrations.CreateModel(
            name="EmisoraAdicional",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("ticker", models.CharField(max_length=20, unique=True)),
                ("mercado", models.CharField(choices=[("EEUU", "EE. UU."), ("BMV", "BMV")], max_length=4)),
                ("nota", models.CharField(blank=True, max_length=200)),
                ("creado", models.DateTimeField(auto_now_add=True)),
            ],
            options={
                "verbose_name": "Emisora adicional del universo",
                "ordering": ["mercado", "ticker"],
            },
        ),
    ]
