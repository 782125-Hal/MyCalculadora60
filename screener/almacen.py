"""
Última copia válida de cada fuente (tabla screener_fuentedatos).

`obtener()` devuelve la copia vigente o descarga una nueva. Una descarga que
falla o llega vacía o incompleta nunca sobrescribe la copia anterior: se usa
la copia vieja y se devuelve un aviso con su fecha, que la corrida muestra en
la página y en el correo.
"""
import json
import logging
from datetime import timedelta

from django.utils import timezone

from .models import FuenteDatos

logger = logging.getLogger("screener")


def _fecha(dt):
    return timezone.localtime(dt).strftime("%d/%m/%Y %H:%M")


def fecha_consulta(fuente, clave):
    """Fecha (ISO) de la copia guardada, o None."""
    entrada = FuenteDatos.objects.filter(fuente=fuente, clave=clave).only("consultado").first()
    return timezone.localtime(entrada.consultado).date().isoformat() if entrada else None


def obtener(fuente, clave, *, descargar, validar, max_horas, version=""):
    """
    (contenido, aviso).

    `descargar()` trae el contenido ya recortado; `validar(contenido)` devuelve
    None si sirve o el motivo por el que no sirve. `aviso` es None cuando se usó
    una copia vigente o recién descargada.
    """
    entrada = FuenteDatos.objects.filter(fuente=fuente, clave=clave).first()
    ahora = timezone.now()
    if entrada and entrada.version == version and entrada.consultado >= ahora - timedelta(hours=max_horas):
        return entrada.contenido, None

    try:
        nuevo = descargar()
        problema = validar(nuevo)
    except Exception as exc:  # noqa: BLE001
        nuevo, problema = None, f"falló la descarga: {exc}"

    if problema is None:
        texto = json.dumps(nuevo, separators=(",", ":"))
        FuenteDatos.objects.update_or_create(fuente=fuente, clave=clave, defaults={
            "contenido": nuevo, "version": version, "consultado": ahora,
            "ultimo_intento": ahora, "ultimo_error": "", "tamano": len(texto.encode()),
        })
        return nuevo, None

    problema = str(problema)[:300]
    logger.warning("%s %s: %s", fuente, clave, problema)
    if entrada:
        entrada.ultimo_intento = ahora
        entrada.ultimo_error = problema
        entrada.save(update_fields=["ultimo_intento", "ultimo_error"])
        detalle = "" if entrada.version == version else " (la copia es de una versión anterior de la descarga)"
        return entrada.contenido, f"{fuente} {clave}: {problema}. Se usó la copia del {_fecha(entrada.consultado)}{detalle}."
    return None, f"{fuente} {clave}: {problema}. No hay copia anterior."
