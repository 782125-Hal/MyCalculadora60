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


class FuenteDatos(models.Model):
    """
    Última copia válida de cada fuente, recortada a lo que usa el screener.

    Una descarga que falla o llega vacía o incompleta no sobrescribe la copia:
    sólo se anota en `ultimo_intento` y `ultimo_error`, y la corrida avisa con
    la fecha de la copia que usó (`consultado`).
    """
    fuente = models.CharField(max_length=20)       # sec, yahoo_estados, yahoo_info, wikipedia, ...
    clave = models.CharField(max_length=120)       # CIK, ticker o nombre de la lista
    contenido = models.JSONField()
    # Huella de lo que se pidió (por ejemplo, la lista de etiquetas XBRL). Si
    # cambia, la copia se vuelve a descargar aunque esté vigente.
    version = models.CharField(max_length=40, blank=True)
    consultado = models.DateTimeField()
    ultimo_intento = models.DateTimeField(null=True, blank=True)
    ultimo_error = models.CharField(max_length=300, blank=True)
    tamano = models.IntegerField(default=0)        # bytes del JSON guardado

    class Meta:
        verbose_name = "Fuente de datos del screener"
        constraints = [models.UniqueConstraint(fields=["fuente", "clave"], name="screener_fuente_clave_unica")]

    def __str__(self):
        return f"{self.fuente}:{self.clave}"


class EmisoraAdicional(models.Model):
    """Emisoras que se agregan al universo desde Ajustes (por ejemplo, BMV fuera del IPC)."""
    MERCADO_EEUU = "EEUU"
    MERCADO_BMV = "BMV"
    MERCADOS = [(MERCADO_EEUU, "EE. UU."), (MERCADO_BMV, "BMV")]

    ticker = models.CharField(max_length=20, unique=True)
    mercado = models.CharField(max_length=4, choices=MERCADOS)
    nota = models.CharField(max_length=200, blank=True)
    creado = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["mercado", "ticker"]
        verbose_name = "Emisora adicional del universo"

    def __str__(self):
        return self.ticker


class ExcepcionTope(models.Model):
    """
    Quita a mano el tope en «vigilar» por una adquisición en efectivo u operación
    menor (8-K punto 2.01). Queda registrado quién decidió, por qué y cuándo.
    """
    ticker = models.CharField(max_length=20)
    accn = models.CharField("Número de acceso del 8-K", max_length=25)
    motivo = models.CharField(max_length=300)
    fecha = models.DateField()
    creado = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-fecha"]
        verbose_name = "Excepción al tope en «vigilar»"
        constraints = [models.UniqueConstraint(fields=["ticker", "accn"], name="screener_excepcion_unica")]

    def __str__(self):
        return f"{self.ticker} {self.accn}"


class CacheDatos(models.Model):
    """
    Formato anterior: respuestas completas sin recortar. Ya no se usa; la tabla
    se conserva hasta vaciarla con autorización (ver FuenteDatos).
    """
    clave = models.CharField(max_length=200, unique=True)
    contenido = models.JSONField()
    guardado = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Caché de datos del screener"
