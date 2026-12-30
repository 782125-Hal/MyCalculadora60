"""
Corrida diaria del screener: descarga, analiza, guarda y envía el correo.

Sólo analiza. No se conecta a ningún intermediario ni ejecuta operaciones.
"""
import logging
import statistics
import time
import traceback
from datetime import timedelta

from django.utils import timezone

from . import analisis, fundamentales, precios
from .calendario import fecha_bursatil
from .correo import enviar_corrida, enviar_falla
from .models import AccionSeguimiento, ConfiguracionScreener, CorridaScreener
from .universo import cargar_universo, normalizar_ticker

logger = logging.getLogger("screener")

# Si más de esta fracción del universo queda sin precio, la corrida se da por fallida.
MAX_FRACCION_SIN_PRECIO = 0.5


def _mediana(valores):
    valores = [v for v in valores if v is not None and v > 0]
    return statistics.median(valores) if len(valores) >= 3 else None


def _analizar_ticker(ticker, base, historial, u, mapa_cik, con_historia):
    import yfinance as yf

    resumen = precios.resumen_precio(historial)
    mercado = precios.datos_mercado(ticker)
    if mercado.get("tipo") not in (None, "EQUITY"):
        raise ValueError("No es una acción")
    fund = fundamentales.obtener_fundamentales(ticker, yf.Ticker(ticker), mapa_cik)
    if not fund:
        raise ValueError("Sin estados financieros")
    # Acciones equivalentes a lo que cotiza: valor de mercado / precio. Así un ADR
    # (TSM) queda en unidades de ADR y no de acción ordinaria. Si falta, se usan
    # las acciones de Yahoo o las de la SEC.
    acciones = None
    if mercado.get("market_cap") and resumen.get("precio"):
        acciones = mercado["market_cap"] / resumen["precio"]
    acciones = acciones or mercado.get("acciones") or fund.get("acciones")
    if acciones and not mercado.get("market_cap") and not mercado.get("acciones") and ticker in fundamentales.ACCIONES_POR_ADR:
        acciones = acciones / fundamentales.ACCIONES_POR_ADR[ticker]
    m = analisis.calcular_metricas(fund, resumen["precio"], acciones)
    datos = {**resumen, **mercado}
    datos["sector"] = base.get("sector") or mercado.get("sector_yahoo") or "Sin sector"
    datos["nombre"] = mercado.get("nombre") or base.get("nombre") or ticker
    if fund.get("moneda") and fund["moneda"] != (mercado.get("moneda") or "USD"):
        # Estados en otra moneda: los porcentajes sirven, los valores por acción no.
        datos["moneda_financiera"] = fund["moneda"]
        m["fcf_normalizado_por_accion"] = None
    if con_historia:
        hist = precios.multiplos_historicos(ticker, precios.cierres_mensuales(ticker))
        datos["pe_promedio_5a"] = statistics.mean(hist["pe"][-5:]) if len(hist["pe"]) >= 3 else None
        datos["pfcf_promedio_5a"] = statistics.mean(hist["pfcf"][-5:]) if len(hist["pfcf"]) >= 3 else None
    return m, datos


def _fila(ticker, m, datos, u, medianas):
    valuacion = analisis.valuar(m, u)
    filtros = analisis.evaluar_filtros(m, datos, u, medianas)
    puntaje, margen = analisis.calcular_puntaje(m, datos, filtros, valuacion)
    fallas = [f["nombre"] for f in filtros if not f["pasa"]]
    return {
        "ticker": ticker,
        "nombre": datos["nombre"],
        "sector": datos["sector"],
        "precio": datos["precio"],
        "fecha_precio": datos["fecha_precio"],
        "maximo_52s": datos["maximo_52s"],
        "caida_desde_maximo": datos["caida_desde_maximo"],
        "forward_pe": datos.get("forward_pe"),
        "p_fcf": m.get("p_fcf"),
        "fcf_yield": m.get("fcf_yield"),
        "roe": m.get("roe"),
        "roic": m.get("roic"),
        "deuda_neta_ebitda": m.get("deuda_neta_ebitda"),
        "deuda_capital": m.get("deuda_capital"),
        "fcf_crecimiento": m.get("fcf_crecimiento"),
        "margen_operativo": m.get("margen_operativo"),
        "margen_bruto": m.get("margen_bruto"),
        "valor_intrinseco": valuacion["valor_intrinseco"],
        "valor_dcf": valuacion["valor_dcf"],
        "valor_multiplo": valuacion["valor_multiplo"],
        "precio_entrada": valuacion["precio_entrada"],
        "margen_valor": margen,
        "puntaje": puntaje,
        "filtros": filtros,
        "filtros_pasados": sum(1 for f in filtros if f["pasa"]),
        "filtros_totales": len(filtros),
        "pasa_todo": not fallas,
        "casi": len(fallas) in (1, 2),
        "fallas": fallas,
        "riesgo": analisis.riesgo_principal(m, datos),
        "fuente_estados": m.get("fuente_estados"),
    }


def ejecutar_corrida(origen="manual", limite=None, enviar=True):
    """
    Corre el screener completo. Devuelve la CorridaScreener guardada.
    `limite` recorta el universo (para pruebas).
    """
    inicio = time.monotonic()
    config = ConfiguracionScreener.obtener()
    u = dict(config.umbrales)
    corrida = CorridaScreener.objects.create(fecha=fecha_bursatil(), origen=origen, umbrales_usados=u)
    try:
        _correr(corrida, u, limite)
        corrida.estado = CorridaScreener.ESTADO_OK
    except Exception as exc:  # noqa: BLE001
        logger.exception("La corrida del screener falló")
        corrida.estado = CorridaScreener.ESTADO_ERROR
        corrida.error = f"{exc}\n{traceback.format_exc()[-2000:]}"
    corrida.terminada = timezone.now()
    corrida.duracion_segundos = round(time.monotonic() - inicio, 1)

    if enviar and config.enviar_correo:
        try:
            if corrida.estado == CorridaScreener.ESTADO_OK:
                corrida.correo_estado = enviar_corrida(corrida)
            else:
                corrida.correo_estado = enviar_falla(corrida)
        except Exception as exc:  # noqa: BLE001
            corrida.correo_estado = f"No se pudo enviar: {exc}"
    elif enviar:
        corrida.correo_estado = "Envío de correo desactivado en ajustes."
    else:
        corrida.correo_estado = "Corrida sin envío de correo."
    corrida.save()
    return corrida


def _correr(corrida, u, limite):
    avisos = []
    universo, avisos_universo = cargar_universo()
    avisos += avisos_universo
    seguimiento = {a.ticker: a for a in AccionSeguimiento.objects.all()}
    for ticker in seguimiento:
        universo.setdefault(ticker, {"ticker": ticker, "nombre": ticker, "sector": "", "indice": "Seguimiento"})
    if not universo:
        raise RuntimeError("No se pudo armar el universo de acciones.")
    tickers = sorted(universo)
    if limite:
        tickers = sorted(set(tickers[:limite]) | set(seguimiento))
    corrida.total_universo = len(tickers)

    historiales = precios.descargar_historial(tickers + ["VOO"])
    con_precio = [t for t in tickers if t in historiales]
    if len(con_precio) < len(tickers) * (1 - MAX_FRACCION_SIN_PRECIO):
        raise RuntimeError(f"Yahoo Finance sólo devolvió precios de {len(con_precio)} de {len(tickers)} acciones.")

    try:
        mapa_cik = fundamentales.mapa_cik()
    except Exception as exc:  # noqa: BLE001
        mapa_cik = {}
        avisos.append(f"No se pudo leer la lista de empresas de la SEC; se usó sólo Yahoo Finance: {exc}")

    # Primera pasada: métricas de cada acción.
    analizadas, omitidas = {}, []
    for i, ticker in enumerate(tickers, 1):
        if ticker not in historiales:
            omitidas.append({"ticker": ticker, "motivo": "Sin precios en Yahoo Finance"})
            continue
        try:
            analizadas[ticker] = _analizar_ticker(ticker, universo[ticker], historiales[ticker], u, mapa_cik, False)
        except Exception as exc:  # noqa: BLE001
            omitidas.append({"ticker": ticker, "motivo": str(exc)[:120]})
        if i % 50 == 0:
            logger.info("Screener: %s/%s acciones revisadas", i, len(tickers))
        time.sleep(0.2)

    if not analizadas:
        raise RuntimeError("Ninguna acción tuvo datos suficientes para analizarse.")

    # Medianas por sector para comparar valuación.
    por_sector = {}
    for ticker, (m, datos) in analizadas.items():
        por_sector.setdefault(datos["sector"], {"forward_pe": [], "p_fcf": []})
        por_sector[datos["sector"]]["forward_pe"].append(datos.get("forward_pe"))
        por_sector[datos["sector"]]["p_fcf"].append(m.get("p_fcf"))
    medianas = {s: {k: _mediana(v) for k, v in d.items()} for s, d in por_sector.items()}

    filas = {t: _fila(t, m, datos, u, medianas) for t, (m, datos) in analizadas.items()}

    # Segunda pasada: promedio propio de 5 años sólo para las mejor ubicadas y el seguimiento.
    tamano = max(10, min(15, int(u["tamano_ranking"])))
    orden = sorted(filas.values(), key=lambda f: f["puntaje"], reverse=True)
    candidatas = {f["ticker"] for f in orden[: tamano * 3]} | (set(seguimiento) & set(filas))
    for ticker in candidatas:
        m, datos = analizadas[ticker]
        try:
            hist = precios.multiplos_historicos(ticker, precios.cierres_mensuales(ticker))
            datos["pe_promedio_5a"] = statistics.mean(hist["pe"][-5:]) if len(hist["pe"]) >= 3 else None
            datos["pfcf_promedio_5a"] = statistics.mean(hist["pfcf"][-5:]) if len(hist["pfcf"]) >= 3 else None
        except Exception:  # noqa: BLE001
            pass
        filas[ticker] = _fila(ticker, m, datos, u, medianas)

    # Sólo entran las que pasan todos los filtros; no se rellenan lugares con las que fallan.
    orden = sorted(filas.values(), key=lambda f: (f["pasa_todo"], f["puntaje"]), reverse=True)
    ranking = [f for f in orden if f["pasa_todo"]][:tamano]

    lista_seguimiento = []
    for ticker, accion in sorted(seguimiento.items()):
        fila = dict(filas.get(ticker) or {"ticker": ticker, "sin_datos": True})
        fila["entrada_min"] = float(accion.entrada_min) if accion.entrada_min is not None else None
        fila["entrada_max"] = float(accion.entrada_max) if accion.entrada_max is not None else None
        fila["nota"] = accion.nota
        precio = fila.get("precio")
        fila["en_entrada"] = bool(precio and fila["entrada_max"] and precio <= fila["entrada_max"])
        lista_seguimiento.append(fila)

    fuentes = {}
    for f in filas.values():
        fuentes[f["fuente_estados"]] = fuentes.get(f["fuente_estados"], 0) + 1

    corrida.analizadas = len(filas)
    corrida.omitidas = len(omitidas)
    corrida.pasan_todo = sum(1 for f in filas.values() if f["pasa_todo"])
    corrida.resultado = {
        "ranking": ranking,
        "pasan_todo": [f["ticker"] for f in orden if f["pasa_todo"]],
        "casi": [f["ticker"] for f in orden if f["casi"]][:30],
        "seguimiento": lista_seguimiento,
        "voo": analisis.alerta_voo(historiales.get("VOO"), u),
        "omitidas": omitidas[:200],
        "avisos": avisos,
        "fuentes_estados": fuentes,
        "medianas_sector": medianas,
    }


def corrida_reciente_existente(horas=6):
    desde = timezone.now() - timedelta(hours=horas)
    return CorridaScreener.objects.filter(
        estado=CorridaScreener.ESTADO_OK, iniciada__gte=desde
    ).first()
