"""
Descargas HTTP con límite de ritmo y reintentos. No guarda nada: la copia
válida de cada fuente la administra `almacen.py`.
"""
import logging
import threading
import time

import requests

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


def descargar_json(url, *, user_agent=SEC_USER_AGENT, intervalo=0.15, intentos=3, timeout=30):
    """JSON de `url`; None si responde 404. Lanza RuntimeError si no se pudo descargar."""
    dominio = requests.utils.urlparse(url).netloc
    ultimo_error = None
    for intento in range(intentos):
        _esperar_turno(dominio, intervalo)
        try:
            respuesta = requests.get(url, headers={"User-Agent": user_agent}, timeout=timeout)
            if respuesta.status_code == 404:
                return None
            respuesta.raise_for_status()
            return respuesta.json()
        except (requests.RequestException, ValueError) as exc:
            ultimo_error = exc
            time.sleep(2 ** intento)
    raise RuntimeError(f"No se pudo descargar {url}: {ultimo_error}")


def descargar_texto(url, *, intentos=3, timeout=30):
    ultimo_error = None
    for intento in range(intentos):
        try:
            respuesta = requests.get(url, headers={"User-Agent": NAVEGADOR_USER_AGENT}, timeout=timeout)
            respuesta.raise_for_status()
            return respuesta.text
        except requests.RequestException as exc:
            ultimo_error = exc
            time.sleep(2 ** intento)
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
