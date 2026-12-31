"""
Universo de acciones: S&P 500, Nasdaq 100 y S&P 400 (Wikipedia), el IPC de la
BMV (Wikipedia) y las emisoras agregadas en Ajustes.

Se guarda la lista ya leída (no la página). Si Wikipedia falla, se usa la
última lista válida y se avisa con su fecha. Los duplicados de una misma
empresa (GOOG y GOOGL, un ADR y su serie en la BMV) se resuelven en la
corrida, cuando ya se conoce el volumen operado.
"""
import io
import logging

import pandas as pd

from . import almacen
from .models import EmisoraAdicional
from .red import descargar_texto

logger = logging.getLogger("screener")

FUENTES = {
    "S&P 500": ("https://en.wikipedia.org/wiki/List_of_S%26P_500_companies", "Symbol", "Security"),
    "Nasdaq 100": ("https://en.wikipedia.org/wiki/List_of_NASDAQ-100_companies", "Ticker", "Company"),
    "S&P 400": ("https://en.wikipedia.org/wiki/List_of_S%26P_400_companies", "Symbol", "Security"),
    "IPC": ("https://en.wikipedia.org/wiki/Indice_de_Precios_y_Cotizaciones", "Symbol", "Name"),
}
MINIMO_FILAS = {"S&P 500": 450, "Nasdaq 100": 90, "S&P 400": 350, "IPC": 20}
CACHE_HORAS = 24 * 7
VERSION = "2"

# ADR en EE. UU. -> serie equivalente en la BMV (misma empresa).
ADR_BMV = {"CX": "CEMEXCPO.MX", "FMX": "FEMSAUBD.MX"}


def normalizar_ticker(ticker):
    """Wikipedia usa BRK.B; Yahoo Finance usa BRK-B. Los de la BMV llevan «.MX»."""
    ticker = str(ticker).strip().upper()
    if ticker.endswith(".MX"):
        return ticker
    return ticker.replace(".", "-")


def ticker_bmv(simbolo):
    """«CEMEX CPO» -> «CEMEXCPO.MX»."""
    return str(simbolo).replace(" ", "").upper() + ".MX"


def _columna(columnas, *prefijos):
    for prefijo in prefijos:
        for nombre, col in columnas.items():
            if nombre.startswith(prefijo):
                return col
    return None


def leer_tabla(nombre, html):
    _, col_ticker, col_nombre = FUENTES[nombre]
    for tabla in pd.read_html(io.StringIO(html), flavor="lxml"):
        columnas = {str(c): c for c in tabla.columns}
        col_t = _columna(columnas, col_ticker)
        if col_t is None or len(tabla) < MINIMO_FILAS[nombre]:
            continue
        col_n = _columna(columnas, col_nombre)
        col_s = _columna(columnas, "GICS Sector", "Sector")
        col_sub = _columna(columnas, "GICS Sub-Industry", "Sub-Industry")
        filas = []
        for _, fila in tabla.iterrows():
            crudo = str(fila[col_t]).strip()
            if not crudo or crudo.upper() == "NAN":
                continue
            ticker = ticker_bmv(crudo) if nombre == "IPC" else normalizar_ticker(crudo)
            filas.append({
                "ticker": ticker,
                "nombre": str(fila[col_n]) if col_n is not None else ticker,
                "sector": str(fila[col_s]) if col_s is not None else "",
                "subindustria": str(fila[col_sub]) if col_sub is not None else "",
                "indice": nombre,
                "mercado": "BMV" if nombre == "IPC" else "EEUU",
            })
        return filas
    return []


def _validar(nombre):
    def validar(filas):
        if not filas or len(filas) < MINIMO_FILAS[nombre]:
            return f"llegó incompleta: {len(filas or [])} filas (mínimo {MINIMO_FILAS[nombre]})"
        return None
    return validar


def cargar_universo():
    """
    ({ticker: datos}, avisos). Una lista que no se pudo leer ni tiene copia
    anterior se reporta en avisos y no detiene la corrida.
    """
    universo, avisos = {}, []
    for nombre, (url, _, _) in FUENTES.items():
        filas, aviso = almacen.obtener(
            "wikipedia", nombre, descargar=lambda u=url, n=nombre: leer_tabla(n, descargar_texto(u)),
            validar=_validar(nombre), max_horas=CACHE_HORAS, version=VERSION,
        )
        if aviso:
            avisos.append(aviso)
        for fila in filas or []:
            universo.setdefault(fila["ticker"], fila)
    for extra in EmisoraAdicional.objects.all():
        ticker = normalizar_ticker(extra.ticker)
        universo.setdefault(ticker, {"ticker": ticker, "nombre": ticker, "sector": "", "subindustria": "",
                                     "indice": "Agregada en Ajustes", "mercado": extra.mercado})
    return universo, avisos
