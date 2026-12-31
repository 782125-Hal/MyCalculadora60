"""
Precios e indicadores de mercado desde Yahoo Finance (yfinance).
"""
import logging
import math
import time

import yfinance as yf

from .red import con_reintentos

logger = logging.getLogger("screener")

TAMANO_LOTE = 100


def _limpio(valor):
    try:
        valor = float(valor)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(valor) else valor


def descargar_historial(tickers, periodo="1y"):
    """
    {ticker: {"fechas": [...], "cierres": [...], "maximos": [...], "volumenes": [...]}}
    con velas diarias. Descarga por lotes y reintenta; un ticker sin datos no aparece.
    """
    resultado = {}
    tickers = list(dict.fromkeys(tickers))
    for inicio in range(0, len(tickers), TAMANO_LOTE):
        lote = tickers[inicio:inicio + TAMANO_LOTE]
        try:
            datos = con_reintentos(lambda: yf.download(
                lote, period=periodo, interval="1d", auto_adjust=False, group_by="ticker",
                progress=False, threads=True,
            ), intentos=3)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Lote de precios falló (%s…): %s", lote[0], exc)
            continue
        for ticker in lote:
            try:
                tabla = datos[ticker] if len(lote) > 1 or ticker in getattr(datos.columns, "levels", [[]])[0] else datos
                tabla = tabla.dropna(subset=["Close"])
            except (KeyError, TypeError):
                continue
            if tabla.empty:
                continue
            resultado[ticker] = {
                "fechas": [d.date().isoformat() for d in tabla.index],
                "cierres": [float(v) for v in tabla["Close"]],
                "maximos": [float(v) for v in tabla["High"].fillna(tabla["Close"])],
                "volumenes": [float(v) for v in tabla["Volume"].fillna(0)] if "Volume" in tabla else [],
            }
        time.sleep(1)  # ritmo moderado entre lotes
    return resultado


def resumen_precio(historial):
    cierres = historial["cierres"]
    maximos = historial["maximos"][-252:]
    precio = cierres[-1]
    maximo = max(maximos) if maximos else None
    return {
        "precio": precio,
        "fecha_precio": historial["fechas"][-1],
        "maximo_52s": maximo,
        "caida_desde_maximo": (1 - precio / maximo) * 100 if maximo else None,
    }


def datos_mercado(info):
    """P/E adelantado, nombre, sector y monedas a partir del `info` guardado de Yahoo."""
    info = info or {}
    return {
        "nombre": info.get("longName") or info.get("shortName"),
        "sector_yahoo": info.get("sector"),
        "industria_yahoo": info.get("industry"),
        "forward_pe": _limpio(info.get("forwardPE")),
        "trailing_pe": _limpio(info.get("trailingPE")),
        "moneda": info.get("currency"),
        "moneda_financiera": info.get("financialCurrency"),
        "tipo": info.get("quoteType"),
    }


def tipo_de_cambio(pares):
    """
    {(desde, hacia): (unidades de `hacia` por 1 `desde`, fecha)} con el último
    cierre de Yahoo («MXNUSD=X»). Un par que falla no aparece.
    """
    resultado = {}
    for desde, hacia in set(pares):
        if desde == hacia:
            resultado[(desde, hacia)] = (1.0, None)
            continue
        hist = descargar_historial([f"{desde}{hacia}=X"], periodo="1mo").get(f"{desde}{hacia}=X")
        if hist:
            resultado[(desde, hacia)] = (hist["cierres"][-1], hist["fechas"][-1])
    return resultado


def multiplos_historicos(ticker, cierres_mensuales):
    """
    P/E y P/FCF de cada uno de los últimos ejercicios: precio de cierre del mes
    del reporte entre la utilidad (o flujo libre) por acción de ese año.
    Devuelve listas de múltiplos positivos.
    """
    try:
        t = yf.Ticker(ticker)
        resultados, flujo = t.income_stmt, t.cashflow
    except Exception:  # noqa: BLE001
        return {"pe": [], "pfcf": []}

    def fila(df, nombres):
        if df is None or df.empty:
            return {}
        for n in nombres:
            if n in df.index:
                return {c.date().isoformat(): _limpio(v) for c, v in df.loc[n].items()}
        return {}

    utilidad = fila(resultados, ["Net Income", "Net Income Common Stockholders"])
    acciones = fila(resultados, ["Diluted Average Shares", "Basic Average Shares"])
    fcf = fila(flujo, ["Free Cash Flow"])
    pe, pfcf = [], []
    for fecha in utilidad:
        # Cierre del mes en que terminó el ejercicio.
        precio = next((p for m, p in cierres_mensuales.items() if m[:7] == fecha[:7]), None)
        if precio is None:
            continue
        if utilidad.get(fecha) and acciones.get(fecha) and utilidad[fecha] > 0:
            pe.append(precio / (utilidad[fecha] / acciones[fecha]))
        if fcf.get(fecha) and acciones.get(fecha) and fcf[fecha] > 0:
            pfcf.append(precio / (fcf[fecha] / acciones[fecha]))
    return {"pe": pe, "pfcf": pfcf}


def cierres_mensuales(ticker):
    try:
        tabla = con_reintentos(lambda: yf.Ticker(ticker).history(period="6y", interval="1mo", auto_adjust=False), intentos=2)
    except Exception:  # noqa: BLE001
        return {}
    if tabla is None or tabla.empty:
        return {}
    return {d.date().isoformat(): float(v) for d, v in tabla["Close"].dropna().items()}
