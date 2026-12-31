"""
Corrida diaria del screener: descarga, analiza, guarda y envía el correo.

Sólo analiza. No se conecta a ningún intermediario ni ejecuta operaciones.

Cada emisora del universo termina en uno de estos estados de datos:
completo, advertencia, sin_datos, excluida_sector (bancos, aseguradoras,
REITs/FIBRAS), excluida_tamano (capitalización o liquidez bajo el mínimo) o
duplicada (otra clase o listado de la misma empresa). Sólo las dos primeras
se analizan.
"""
import logging
import statistics
import time
import traceback
from collections import Counter
from datetime import timedelta

from django.utils import timezone

from . import almacen, analisis, capitalizacion, fundamentales, precios, sectores
from .calendario import fecha_bursatil
from .correo import enviar_corrida, enviar_falla
from .models import AccionSeguimiento, ConfiguracionScreener, CorridaScreener, ExcepcionTope
from .proveedores import sec
from .red import descargar_json
from .universo import ADR_BMV, cargar_universo

logger = logging.getLogger("screener")

# CIK de los reportes cuando el mapa de la SEC ya apunta a una entidad nueva sin
# 10-K todavía. El CIK nuevo se conserva para los 8-K y reportes futuros.
CIK_REPORTES = {"XOM": 34088}  # ExxonMobil: el mapa da 2115436, sin 10-K

# Si más de esta fracción del universo queda sin precio, la corrida se da por fallida.
MAX_FRACCION_SIN_PRECIO = 0.5
ESTADOS_ANALIZADOS = ("completo", "advertencia")


def _mediana(valores):
    valores = [v for v in valores if v is not None and v > 0]
    return statistics.median(valores) if len(valores) >= 3 else None


def _mercado(ticker, base):
    return base.get("mercado") or ("BMV" if ticker.endswith(".MX") else "EEUU")


def cargar_mapa_cik(avisos):
    mapa, aviso = almacen.obtener(
        "sec", "company_tickers", descargar=sec.descargar_mapa_cik,
        validar=lambda m: None if m and len(m) > 5000 else "llegó incompleta",
        max_horas=24 * 7, version="1",
    )
    if aviso:
        avisos.append(aviso)
    return mapa or {}


class TiposDeCambio:
    """Tipos de cambio con su fecha, descargados una sola vez por corrida."""

    def __init__(self):
        self._pares = {}

    def obtener(self, desde, hacia):
        if not desde or not hacia:
            return None, None
        if (desde, hacia) not in self._pares:
            self._pares.update(precios.tipo_de_cambio([(desde, hacia)]))
            self._pares.setdefault((desde, hacia), (None, None))
        return self._pares[(desde, hacia)]


def _analizar_ticker(ticker, base, historiales, u, contexto):
    """
    (estado, detalle). Con estado completo o advertencia, detalle = (m, datos);
    si no, detalle = {"causas": [...], ...}.
    """
    historial = historiales.get(ticker)
    if not historial:
        return "sin_datos", {"causas": ["sin precios en Yahoo Finance"]}
    cik_actual = contexto["mapa_cik"].get(ticker)
    fuentes = fundamentales.Fuentes(ticker, CIK_REPORTES.get(ticker, cik_actual), contexto["avisos_fuentes"],
                                    ciks_envios=[c for c in {CIK_REPORTES.get(ticker), cik_actual} if c])
    info = fuentes.info()
    if not info:
        return "sin_datos", {"causas": ["sin información de la emisora en Yahoo Finance"]}
    mercado = precios.datos_mercado(info)
    if mercado.get("tipo") not in (None, "EQUITY"):
        return "sin_datos", {"causas": [f"no es una acción ({mercado.get('tipo')})"]}

    tipo = sectores.clasificar(ticker, base.get("subindustria"), base.get("sector"),
                               mercado.get("industria_yahoo"), mercado.get("nombre") or base.get("nombre"))
    if tipo:
        return "excluida_sector", {"causas": [f"{tipo}: sus métricas propias llegan en el Bloque 2"], "tipo": tipo}

    estados, calidad = fundamentales.obtener_estados(fuentes)
    if not estados:
        return "sin_datos", {"causas": calidad["causas"]}

    splits = capitalizacion.ajustar_por_splits(estados, info.get("splits"))
    # Fusión, venta o emisión grande que los últimos 12 meses todavía no reflejan
    # completa: las acciones y los resultados no son comparables.
    excepciones = set(ExcepcionTope.objects.filter(ticker=ticker).values_list("accn", flat=True))
    cambio = capitalizacion.cambio_corporativo(estados, {**info, "_ticker": ticker}, fuentes.envios(),
                                               fuentes.ocho_k, u["acciones_diferencia_sin_datos"], excepciones)
    if cambio and cambio["nivel"] == "sin_datos":
        return "sin_datos", {"causas": [cambio["motivo"]], "cambio_corporativo": True}

    fx, fecha_fx = contexto["fx"].obtener(mercado.get("moneda"), estados["moneda"])
    info_series = {}
    for serie in capitalizacion.OTRAS_CLASES.get(ticker, []):
        info_series[serie] = fundamentales.Fuentes(serie, None, contexto["avisos_fuentes"]).info()
    referencia = contexto["fecha_referencia"][_mercado(ticker, base)]
    cap = capitalizacion.calcular(ticker, estados=estados, info=info, historiales=historiales, info_series=info_series,
                                  fx=fx, fecha_fx=fecha_fx, fecha_referencia=referencia, u=u,
                                  acciones_diluidas=estados["anios"][0].get("acciones_diluidas"))
    if cap["estado"] == "sin_datos":
        return "sin_datos", {"causas": [cap.get("causa") or "; ".join(cap.get("avisos", []))],
                             "grupo_acciones": cap.get("grupo")}

    # Tamaño y liquidez, en dólares. Sin tipo de cambio no se puede medir: sin datos.
    a_usd, _ = contexto["fx"].obtener(mercado.get("moneda"), "USD")
    if not a_usd:
        return "sin_datos", {"causas": [f"sin tipo de cambio de {mercado.get('moneda')} a USD"]}
    if a_usd:
        cap_usd = cap["capitalizacion"] * a_usd / 1e6
        liquido = capitalizacion.liquidez(historial)
        causas = []
        if cap_usd < u["capitalizacion_minima_usd"]:
            causas.append(f"capitalización de {cap_usd:,.0f} M USD (mínimo {u['capitalizacion_minima_usd']:,.0f})")
        if _mercado(ticker, base) == "BMV":
            liq = (liquido or 0) / 1e6 if mercado.get("moneda") == "MXN" else (liquido or 0) * a_usd / 1e6
            minimo, unidad = u["liquidez_minima_mxn"], "M MXN"
        else:
            liq, minimo, unidad = (liquido or 0) * a_usd / 1e6, u["liquidez_minima_usd"], "M USD"
        if liq < minimo:
            causas.append(f"liquidez de {liq:,.1f} {unidad} diarios (mínimo {minimo:,.0f})")
        if causas:
            return "excluida_tamano", {"causas": causas, "grupo_acciones": cap["grupo"]}

    m = analisis.calcular_metricas(estados, cap)
    resumen = precios.resumen_precio(historial)
    datos = {**resumen, **mercado}
    datos["sector"] = base.get("sector") or mercado.get("sector_yahoo") or "Sin sector"
    datos["nombre"] = mercado.get("nombre") or base.get("nombre") or ticker
    datos["mercado"] = _mercado(ticker, base)
    advertencias = calidad["advertencias"] + cap["avisos"]
    if splits:
        advertencias.append("Splits desde el primer año analizado: " + "; ".join(
            f"{a['razon']:g} por 1 el {a['fecha']}" for a in splits) + ". Acciones y datos por acción ajustados.")
    # Si el flujo libre o la deuda no se pueden verificar contra el reporte, la
    # emisora no pasa de «vigilar» (lo aplica el Bloque 2).
    tope = []
    if estados["fuente"] != "SEC EDGAR":
        tope.append("flujo libre y deuda de Yahoo, sin verificar contra el reporte")
    if not m["fcf_ajustado"]:
        tope.append("flujo libre sin ajustar por compensación en acciones")
    if calidad["requiere_confirmacion"]:
        tope.append("emisora de la BMV: confirmar cifras contra el reporte anual")
    if cambio:  # adquisición en efectivo u operación menor
        tope.append(cambio["motivo"])
        advertencias.append(cambio["motivo"].capitalize() + ".")
    datos["calidad"] = {
        "tope_vigilar": tope,
        "estado": "advertencia" if advertencias or cap["estado"] == "advertencia" else "completo",
        "advertencias": advertencias,
        "confianza": calidad["confianza"],
        "requiere_confirmacion": calidad["requiere_confirmacion"],
        "definicion_deuda": estados["definiciones"].get("deuda"),
        "ultimo_anual": estados["ultimo_anual"],
    }
    datos["capitalizacion"] = {k: cap[k] for k in ("unidades", "fuente_acciones", "fecha_acciones", "acciones_yahoo",
                                                   "diferencia", "grupo", "explicacion", "componentes", "capitalizacion",
                                                   "capitalizacion_estados", "rango_estados", "fx", "fecha_fx")}
    contexto["estados"][ticker] = estados
    return datos["calidad"]["estado"], (m, datos)


def _fila(ticker, m, datos, u, medianas):
    valuacion = analisis.valuar(m, u)
    filtros = analisis.evaluar_filtros(m, datos, u, medianas)
    puntaje, margen = analisis.calcular_puntaje(m, datos, filtros, valuacion)
    fallas = [f["nombre"] for f in filtros if not f["pasa"]]
    return {
        "ticker": ticker,
        "nombre": datos["nombre"],
        "sector": datos["sector"],
        "mercado": datos.get("mercado"),
        "precio": datos["precio"],
        "moneda": datos.get("moneda"),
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
        "arrendamientos": m.get("arrendamientos"),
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
        "moneda_estados": m.get("moneda_estados"),
        "calidad": datos.get("calidad"),
        "capitalizacion": datos.get("capitalizacion"),
        "ttm": m.get("ttm"),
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


def _duplicados(tickers, historiales, mapa_cik, fx):
    """{ticker descartado: ticker que se queda}: misma empresa, se queda la más operada."""
    grupos = {}
    for t in tickers:
        if mapa_cik.get(t):
            grupos.setdefault(("cik", mapa_cik[t]), []).append(t)
    for adr, serie in ADR_BMV.items():
        if adr in tickers and serie in tickers:
            grupos.setdefault(("adr", serie), []).extend([adr, serie])
    descartes = {}
    for miembros in grupos.values():
        miembros = sorted(set(miembros))
        if len(miembros) < 2:
            continue
        # Se compara en dólares: un ADR (USD) contra su serie en la BMV (MXN).
        liquidez = {}
        for t in miembros:
            monto = capitalizacion.liquidez(historiales[t]) if t in historiales else None
            a_usd = fx.obtener("MXN" if t.endswith(".MX") else "USD", "USD")[0]
            liquidez[t] = monto * a_usd if monto and a_usd else -1
        queda = max(miembros, key=lambda t: liquidez[t])
        for t in miembros:
            if t != queda:
                descartes[t] = queda
    return descartes


def _correr(corrida, u, limite):
    avisos = []
    universo, avisos_universo = cargar_universo()
    avisos += avisos_universo
    seguimiento = {a.ticker: a for a in AccionSeguimiento.objects.all()}
    for ticker in seguimiento:
        universo.setdefault(ticker, {"ticker": ticker, "nombre": ticker, "sector": "", "subindustria": "",
                                     "indice": "Seguimiento"})
    if not universo:
        raise RuntimeError("No se pudo armar el universo de acciones.")
    tickers = sorted(universo)
    if limite:
        tickers = sorted(set(tickers[:limite]) | set(seguimiento))
    corrida.total_universo = len(tickers)

    series = [s for t in tickers for s in capitalizacion.OTRAS_CLASES.get(t, [])]
    historiales = precios.descargar_historial(tickers + ["VOO"] + series)
    con_precio = [t for t in tickers if t in historiales]
    if len(con_precio) < len(tickers) * (1 - MAX_FRACCION_SIN_PRECIO):
        raise RuntimeError(f"Yahoo Finance sólo devolvió precios de {len(con_precio)} de {len(tickers)} acciones.")
    referencia = {}
    for t in con_precio:
        mercado = _mercado(t, universo[t])
        referencia[mercado] = max(referencia.get(mercado, ""), historiales[t]["fechas"][-1])

    contexto = {"mapa_cik": cargar_mapa_cik(avisos), "avisos_fuentes": [], "fx": TiposDeCambio(),
                "fecha_referencia": referencia, "estados": {}}
    duplicadas = _duplicados(tickers, historiales, contexto["mapa_cik"], contexto["fx"])

    # Primera pasada: datos y métricas de cada acción.
    analizadas, calidad = {}, {}
    for i, ticker in enumerate(tickers, 1):
        if ticker in duplicadas and ticker not in seguimiento:
            calidad[ticker] = {"estado": "duplicada", "causas": [f"misma empresa que {duplicadas[ticker]}"]}
            continue
        try:
            estado, detalle = _analizar_ticker(ticker, universo[ticker], historiales, u, contexto)
        except Exception as exc:  # noqa: BLE001
            logger.exception("Screener: error con %s", ticker)
            estado, detalle = "sin_datos", {"causas": [f"error inesperado: {str(exc)[:120]}"]}
        if estado in ESTADOS_ANALIZADOS:
            analizadas[ticker] = detalle
            m, datos = detalle
            calidad[ticker] = {"estado": estado, "advertencias": datos["calidad"]["advertencias"],
                               "grupo_acciones": datos["capitalizacion"]["grupo"]}
        else:
            calidad[ticker] = {"estado": estado, **detalle}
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

    # El P/U y P/FCF históricos de Yahoo mezclaban monedas (precio en MXN con utilidad
    # en USD) y no restaban la compensación en acciones; se desactivan hasta
    # reconstruirlos con los mismos estados en el Bloque 2.
    tamano = max(10, min(15, int(u["tamano_ranking"])))

    # Sólo entran las que pasan todos los filtros; no se rellenan lugares con las que fallan.
    orden = sorted(filas.values(), key=lambda f: (f["pasa_todo"], f["puntaje"]), reverse=True)
    ranking = [f for f in orden if f["pasa_todo"]][:tamano]

    lista_seguimiento = []
    for ticker, accion in sorted(seguimiento.items()):
        fila = dict(filas.get(ticker) or {"ticker": ticker, "sin_datos": True,
                                          "causas": (calidad.get(ticker) or {}).get("causas", [])})
        fila["entrada_min"] = float(accion.entrada_min) if accion.entrada_min is not None else None
        fila["entrada_max"] = float(accion.entrada_max) if accion.entrada_max is not None else None
        fila["nota"] = accion.nota
        precio = fila.get("precio")
        fila["en_entrada"] = bool(precio and fila["entrada_max"] and precio <= fila["entrada_max"])
        lista_seguimiento.append(fila)

    fuentes = Counter(f["fuente_estados"] for f in filas.values())
    conteo = Counter(c["estado"] for c in calidad.values())
    sin_datos = [{"ticker": t, "motivo": "; ".join(c.get("causas", []))[:200]}
                 for t, c in sorted(calidad.items()) if c["estado"] == "sin_datos"]
    avisos += list(dict.fromkeys(contexto["avisos_fuentes"]))

    corrida.analizadas = len(filas)
    corrida.omitidas = len(sin_datos)
    corrida.pasan_todo = sum(1 for f in filas.values() if f["pasa_todo"])
    corrida.resultado = {
        "ranking": ranking,
        "pasan_todo": [f["ticker"] for f in orden if f["pasa_todo"]],
        "casi": [f["ticker"] for f in orden if f["casi"]][:30],
        "seguimiento": lista_seguimiento,
        "voo": analisis.alerta_voo(historiales.get("VOO"), u),
        "omitidas": sin_datos[:300],
        "avisos": avisos,
        "fuentes_estados": dict(fuentes),
        "medianas_sector": medianas,
        "calidad_datos": {
            "conteo": dict(conteo),
            "por_emisora": calidad,
            "grupos_acciones": dict(Counter(c.get("grupo_acciones") for c in calidad.values() if c.get("grupo_acciones"))),
        },
    }


def corrida_reciente_existente(horas=6):
    desde = timezone.now() - timedelta(hours=horas)
    return CorridaScreener.objects.filter(
        estado=CorridaScreener.ESTADO_OK, iniciada__gte=desde
    ).first()
