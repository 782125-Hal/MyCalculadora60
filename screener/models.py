"""
Modelos del screener. Todas las tablas son nuevas (prefijo screener_) y no
tocan las tablas de préstamos ni de inversiones.
"""
from django.db import models

from .defaults import umbrales_por_defecto


class ConfiguracionScreener(models.Model):
    """Fila única (pk=1) con los umbrales editables y el envío de correo."""
    umbrales = models.JSONField(default=umbrales_por_defecto)
    enviar_correo = models.BooleanField(default=True)
    actualizado = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Configuración del screener"

    @classmethod
    def obtener(cls):
        config, _ = cls.objects.get_or_create(pk=1)
        # Un umbral nuevo en el código toma su valor por defecto sin migración.
        faltantes = {k: v for k, v in umbrales_por_defecto().items() if k not in config.umbrales}
        if faltantes:
            config.umbrales.update(faltantes)
            config.save(update_fields=["umbrales"])
        return config

    def valor(self, clave):
        return self.umbrales.get(clave, umbrales_por_defecto()[clave])


class AccionSeguimiento(models.Model):
    ticker = models.CharField(max_length=12, unique=True)
    entrada_min = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    entrada_max = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    nota = models.CharField(max_length=200, blank=True)
    creado = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["ticker"]
        verbose_name = "Acción en seguimiento"

    def __str__(self):
        return self.ticker


class CorridaScreener(models.Model):
    ESTADO_EN_CURSO = "en_curso"
    ESTADO_OK = "ok"
    ESTADO_ERROR = "error"
    ESTADOS = [
        (ESTADO_EN_CURSO, "En curso"),
        (ESTADO_OK, "Terminada"),
        (ESTADO_ERROR, "Falló"),
    ]

    fecha = models.DateField()
    iniciada = models.DateTimeField(auto_now_add=True)
    terminada = models.DateTimeField(null=True, blank=True)
    estado = models.CharField(max_length=10, choices=ESTADOS, default=ESTADO_EN_CURSO)
    origen = models.CharField(max_length=20, default="manual")
    total_universo = models.IntegerField(default=0)
    analizadas = models.IntegerField(default=0)
    omitidas = models.IntegerField(default=0)
    pasan_todo = models.IntegerField(default=0)
    # Resultado completo del día: ranking, seguimiento, alerta VOO, huecos de datos.
    resultado = models.JSONField(default=dict, blank=True)
    umbrales_usados = models.JSONField(default=dict, blank=True)
    correo_estado = models.CharField(max_length=200, blank=True)
    error = models.TextField(blank=True)
    duracion_segundos = models.FloatField(null=True, blank=True)

    class Meta:
        ordering = ["-iniciada"]
        verbose_name = "Corrida del screener"

    def __str__(self):
        return f"Corrida {self.fecha} ({self.get_estado_display()})"


class CacheDatos(models.Model):
    """Respuestas descargadas (listas de índices, CIK, estados financieros)."""
    clave = models.CharField(max_length=200, unique=True)
    contenido = models.JSONField()
    guardado = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Caché de datos del screener"
