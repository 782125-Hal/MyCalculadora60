"""
Descargas HTTP con caché en base de datos, límite de ritmo y reintentos.
"""
import logging
import threading
import time
from datetime import timedelta

import requests
from django.utils import timezone

from .models import CacheDatos

logger = logging.getLogger("screener")

# La SEC pide un User-Agent que identifique a quien consulta y un contacto.
# https://www.sec.gov/os/accessing-edgar-data
SEC_USER_AGENT = "MyC60 screener hlarreta@gmail.com"
NAVEGADOR_USER_AGENT = "Mozilla/5.0 (compatible; MyC60-screener/1.0; hlarreta@gmail.com)"

_ultimo_acceso = {}
_candado = threading.Lock()


def _esperar_turno(dominio, intervalo):
    with _candado:
        ahora = time.monotonic()
        espera = _ultimo_acceso.get(dominio, 0) + intervalo - ahora
        if espera > 0:
            time.sleep(espera)
        _ultimo_acceso[dominio] = time.monotonic()


def obtener_json(url, *, cache_horas, user_agent=SEC_USER_AGENT, intervalo=0.15, intentos=3, timeout=30):
    """
    Devuelve el JSON de `url`. Usa la caché si tiene menos de `cache_horas`.
    Si la descarga falla y hay una copia vieja, usa la copia vieja.
    """
    entrada = CacheDatos.objects.filter(clave=url).first()
    if entrada and entrada.guardado >= timezone.now() - timedelta(hours=cache_horas):
        return entrada.contenido

    dominio = requests.utils.urlparse(url).netloc
    ultimo_error = None
    for intento in range(intentos):
        _esperar_turno(dominio, intervalo)
        try:
            respuesta = requests.get(url, headers={"User-Agent": user_agent}, timeout=timeout)
            if respuesta.status_code == 404:
                return None
            respuesta.raise_for_status()
            datos = respuesta.json()
            CacheDatos.objects.update_or_create(clave=url, defaults={"contenido": datos})
            return datos
        except (requests.RequestException, ValueError) as exc:
            ultimo_error = exc
            time.sleep(2 ** intento)
    logger.warning("No se pudo descargar %s: %s", url, ultimo_error)
    if entrada:
        return entrada.contenido
    raise RuntimeError(f"No se pudo descargar {url}: {ultimo_error}")


def obtener_texto(url, *, cache_horas, clave=None, intentos=3, timeout=30):
    clave = clave or url
    entrada = CacheDatos.objects.filter(clave=clave).first()
    if entrada and entrada.guardado >= timezone.now() - timedelta(hours=cache_horas):
        return entrada.contenido["texto"]
    ultimo_error = None
    for intento in range(intentos):
        try:
            respuesta = requests.get(url, headers={"User-Agent": NAVEGADOR_USER_AGENT}, timeout=timeout)
            respuesta.raise_for_status()
            CacheDatos.objects.update_or_create(clave=clave, defaults={"contenido": {"texto": respuesta.text}})
            return respuesta.text
        except requests.RequestException as exc:
            ultimo_error = exc
            time.sleep(2 ** intento)
    if entrada:
        return entrada.contenido["texto"]
    raise RuntimeError(f"No se pudo descargar {url}: {ultimo_error}")


def con_reintentos(funcion, intentos=3, espera=2.0):
    """Ejecuta `funcion` reintentando con espera creciente. Lanza el último error."""
    ultimo = None
    for intento in range(intentos):
        try:
            return funcion()
        except Exception as exc:  # noqa: BLE001 — yfinance lanza tipos variados
            ultimo = exc
            time.sleep(espera * (intento + 1))
    raise ultimo
