"""
Universo de acciones: S&P 500, Nasdaq 100 y S&P 400, desde Wikipedia.
Las listas se guardan en caché 7 días; si Wikipedia falla se usa la última copia.
"""
import io
import logging

import pandas as pd

from .red import obtener_texto

logger = logging.getLogger("screener")

FUENTES = {
    "S&P 500": ("https://en.wikipedia.org/wiki/List_of_S%26P_500_companies", "Symbol", "Security", "GICS Sector"),
    "Nasdaq 100": ("https://en.wikipedia.org/wiki/List_of_NASDAQ-100_companies", "Ticker", "Company", "GICS Sector"),
    "S&P 400": ("https://en.wikipedia.org/wiki/List_of_S%26P_400_companies", "Symbol", "Security", "GICS Sector"),
}

CACHE_HORAS = 24 * 7


def normalizar_ticker(ticker):
    """Wikipedia usa BRK.B; Yahoo Finance usa BRK-B."""
    return str(ticker).strip().upper().replace(".", "-")


def _leer_lista(nombre):
    url, col_ticker, col_nombre, col_sector = FUENTES[nombre]
    html = obtener_texto(url, cache_horas=CACHE_HORAS, clave=f"universo:{nombre}")
    for tabla in pd.read_html(io.StringIO(html)):
        columnas = {str(c): c for c in tabla.columns}
        col_t = next((columnas[c] for c in columnas if c.startswith(col_ticker)), None)
        if col_t is None or len(tabla) < 50:
            continue
        col_n = next((columnas[c] for c in columnas if c.startswith(col_nombre)), None)
        col_s = next((columnas[c] for c in columnas if c.startswith(col_sector) or c == "Sector"), None)
        filas = []
        for _, fila in tabla.iterrows():
            ticker = normalizar_ticker(fila[col_t])
            if not ticker or ticker == "NAN":
                continue
            filas.append({
                "ticker": ticker,
                "nombre": str(fila[col_n]) if col_n is not None else ticker,
                "sector": str(fila[col_s]) if col_s is not None else "",
                "indice": nombre,
            })
        if filas:
            return filas
    raise RuntimeError(f"No se encontró la tabla de {nombre} en Wikipedia")


def cargar_universo():
    """
    Devuelve ({ticker: datos}, avisos). Un índice que no se pudo leer se
    reporta en avisos y no detiene la corrida.
    """
    universo, avisos = {}, []
    for nombre in FUENTES:
        try:
            for fila in _leer_lista(nombre):
                universo.setdefault(fila["ticker"], fila)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Universo %s: %s", nombre, exc)
            avisos.append(f"No se pudo leer la lista {nombre}: {exc}")
    return universo, avisos
