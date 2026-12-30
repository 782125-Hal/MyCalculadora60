"""
Estados financieros anuales.

Fuente principal: SEC EDGAR companyfacts (10-K y 20-F). Respaldo: Yahoo
Finance, para empresas sin datos suficientes en la SEC (extranjeras que
reportan distinto, o conceptos XBRL poco comunes).
Cada serie queda marcada con su fuente para mostrarla en pantalla.
"""
import logging
import math

from .red import con_reintentos, obtener_json

logger = logging.getLogger("screener")

URL_CIK = "https://www.sec.gov/files/company_tickers.json"
URL_FACTS = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"

FORMAS_ANUALES = {"10-K", "10-K/A", "20-F", "20-F/A", "40-F", "40-F/A"}

# concepto interno -> etiquetas XBRL en orden de preferencia
CONCEPTOS = {
    "ingresos": ["RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues", "SalesRevenueNet",
                 "RevenueFromContractWithCustomerIncludingAssessedTax", "RevenuesNetOfInterestExpense",
                 "Revenue"],
    "utilidad_bruta": ["GrossProfit"],
    "costo_ventas": ["CostOfRevenue", "CostOfGoodsAndServicesSold", "CostOfGoodsSold", "CostOfSales"],
    "utilidad_operativa": ["OperatingIncomeLoss", "ProfitLossFromOperatingActivities"],
    "utilidad_neta": ["NetIncomeLoss", "ProfitLoss", "NetIncomeLossAvailableToCommonStockholdersBasic",
                      "ProfitLossAttributableToOwnersOfParent"],
    "impuestos": ["IncomeTaxExpenseBenefit", "IncomeTaxExpenseContinuingOperations"],
    "utilidad_antes_impuestos": ["IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
                                 "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments",
                                 "IncomeLossFromContinuingOperationsBeforeIncomeTaxesDomestic",
                                 "ProfitLossBeforeTax"],
    "flujo_operativo": ["NetCashProvidedByUsedInOperatingActivities",
                        "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations",
                        "CashFlowsFromUsedInOperatingActivities"],
    "capex": ["PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets",
              "PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities",
              "PaymentsForCapitalImprovements", "PaymentsToAcquireOtherPropertyPlantAndEquipment"],
    "depreciacion": ["DepreciationDepletionAndAmortization", "DepreciationAmortizationAndAccretionNet",
                     "DepreciationAndAmortization", "DepreciationAmortisationAndImpairmentLossReversalOfImpairmentLossRecognisedInProfitOrLoss",
                     "Depreciation"],
    "recompras": ["PaymentsForRepurchaseOfCommonStock", "PaymentsForRepurchaseOfEquity"],
    "dividendos": ["PaymentsOfDividendsCommonStock", "PaymentsOfDividends", "DividendsPaidClassifiedAsFinancingActivities",
                   "PaymentsOfOrdinaryDividends", "DividendsCommonStockCash"],
    # Saldos (instantáneos)
    "capital": ["StockholdersEquity", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",
                "EquityAttributableToOwnersOfParent", "Equity"],
    "efectivo": ["CashAndCashEquivalentsAtCarryingValue", "CashAndCashEquivalents",
                 "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents",
                 "CashEquivalentsAtCarryingValue",
                 "CashAndCashEquivalentsIfDifferentFromStatementOfFinancialPosition"],
    "deuda_total": ["LongTermDebt", "DebtAndCapitalLeaseObligations", "LongTermDebtAndCapitalLeaseObligations",
                    "Borrowings"],
    "deuda_largo": ["LongTermDebtNoncurrent", "LongTermDebtAndCapitalLeaseObligations",
                    "LongTermBorrowings", "NoncurrentBorrowings"],
    "deuda_corto": ["LongTermDebtCurrent", "DebtCurrent", "ShortTermBorrowings", "LongTermDebtAndCapitalLeaseObligationsCurrent",
                    "CurrentBorrowingsAndCurrentPortionOfNoncurrentBorrowings", "ShorttermBorrowings"],
}
SALDOS = {"capital", "efectivo", "deuda_total", "deuda_largo", "deuda_corto"}

# Fila de Yahoo -> concepto interno
YAHOO_FLUJO = {
    "flujo_operativo": ["Operating Cash Flow"],
    "capex": ["Capital Expenditure"],
    "recompras": ["Repurchase Of Capital Stock"],
    "dividendos": ["Cash Dividends Paid", "Common Stock Dividend Paid"],
    "depreciacion": ["Depreciation And Amortization", "Depreciation Amortization Depletion"],
}
YAHOO_RESULTADOS = {
    "ingresos": ["Total Revenue", "Operating Revenue"],
    "utilidad_bruta": ["Gross Profit"],
    "utilidad_operativa": ["Operating Income", "Total Operating Income As Reported"],
    "utilidad_neta": ["Net Income", "Net Income Common Stockholders"],
    "impuestos": ["Tax Provision"],
    "utilidad_antes_impuestos": ["Pretax Income"],
    "ebitda": ["EBITDA", "Normalized EBITDA"],
}
YAHOO_BALANCE = {
    "capital": ["Stockholders Equity", "Common Stock Equity"],
    "efectivo": ["Cash And Cash Equivalents", "Cash Cash Equivalents And Short Term Investments"],
    "deuda_total": ["Total Debt"],
    "acciones": ["Ordinary Shares Number", "Share Issued"],
}


def _numero(valor):
    try:
        valor = float(valor)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(valor) else valor


def mapa_cik():
    datos = obtener_json(URL_CIK, cache_horas=24 * 7)
    mapa = {}
    for fila in (datos or {}).values():
        mapa[fila["ticker"].upper().replace(".", "-")] = int(fila["cik_str"])
    # Clases de acciones que comparten empresa
    for alias, base in {"GOOG": "GOOGL", "FOXA": "FOX", "NWSA": "NWS", "UA": "UAA"}.items():
        if base in mapa:
            mapa.setdefault(alias, mapa[base])
    return mapa


def _serie_etiqueta(concepto, saldo, unidad):
    serie = {}
    for hecho in concepto.get("units", {}).get(unidad, []):
        if hecho.get("form") not in FORMAS_ANUALES or hecho.get("fp") != "FY":
            continue
        if not saldo:
            inicio, fin = hecho.get("start"), hecho.get("end")
            if not inicio or not fin:
                continue
            dias = (_fecha(fin) - _fecha(inicio)).days
            if not 330 <= dias <= 400:
                continue
        fin = hecho["end"]
        # El mismo cierre aparece en varios reportes; vale el más reciente.
        if fin not in serie or hecho.get("filed", "") >= serie[fin][1]:
            serie[fin] = (hecho["val"], hecho.get("filed", ""))
    return serie


def _serie_sec(facts, etiquetas, saldo):
    """
    {fecha_fin: valor} del concepto. Las empresas cambian de etiqueta con los
    años (BKNG dejó de usar NetIncomeLoss), así que se combinan todas las
    etiquetas: para cada fecha vale la primera etiqueta de la lista que tenga dato.
    """
    espacios = facts.get("facts", {})
    por_etiqueta = []
    for etiqueta in etiquetas:
        for espacio in ("us-gaap", "ifrs-full"):
            concepto = espacios.get(espacio, {}).get(etiqueta)
            if not concepto:
                continue
            unidades = concepto.get("units", {})
            # Dólares si existen (TSM también publica en dólares); si no, la moneda local.
            unidad = "USD" if "USD" in unidades else next((u for u in unidades if "/" not in u), None)
            if unidad is None:
                continue
            serie = _serie_etiqueta(concepto, saldo, unidad)
            if serie:
                por_etiqueta.append((unidad, serie))
    if not por_etiqueta:
        return {}
    # Una sola moneda por serie: la de la etiqueta con el dato más reciente.
    unidad_elegida = max(por_etiqueta, key=lambda p: max(p[1]))[0]
    combinada = {}
    for unidad, serie in por_etiqueta:
        if unidad != unidad_elegida:
            continue
        for fin, (valor, _) in serie.items():
            combinada.setdefault(fin, valor)
    combinada["_unidad"] = unidad_elegida
    return combinada


def _fecha(texto):
    from datetime import date
    return date.fromisoformat(texto)


def fundamentales_sec(ticker, mapa):
    cik = mapa.get(ticker)
    if not cik:
        return None
    facts = obtener_json(URL_FACTS.format(cik=cik), cache_horas=24 * 6)
    if not facts:
        return None
    series = {c: _serie_sec(facts, etiquetas, c in SALDOS) for c, etiquetas in CONCEPTOS.items()}
    unidades = {s.get("_unidad") for s in series.values() if s}
    fechas_flujo = sorted((f for f in series["flujo_operativo"] if f != "_unidad"), reverse=True)
    fechas_utilidad = sorted((f for f in series["utilidad_neta"] if f != "_unidad"), reverse=True)
    fechas = (fechas_flujo or fechas_utilidad)[:6]
    if not fechas:
        return None
    anios = []
    for fin in fechas:
        anio = {c: series[c].get(fin) for c in CONCEPTOS}
        anio["fecha"] = fin
        anios.append(_completar(anio))
    acciones = _acciones_sec(facts)
    moneda = "USD" if unidades == {"USD"} else next((u for u in unidades if u != "USD"), "USD")
    return {"fuente": "SEC EDGAR", "anios": anios, "acciones": acciones, "moneda": moneda}


def _acciones_sec(facts):
    dei = facts.get("facts", {}).get("dei", {}).get("EntityCommonStockSharesOutstanding")
    if not dei:
        return None
    filas = dei.get("units", {}).get("shares", [])
    if not filas:
        return None
    ultimo = max(f["end"] for f in filas)
    # Varias clases de acciones se reportan por separado en la misma fecha.
    return sum(f["val"] for f in filas if f["end"] == ultimo) or None


def _completar(anio):
    if anio.get("utilidad_bruta") is None and anio.get("ingresos") is not None and anio.get("costo_ventas") is not None:
        anio["utilidad_bruta"] = anio["ingresos"] - anio["costo_ventas"]
    if anio.get("deuda_total") is None:
        partes = [anio.get("deuda_largo"), anio.get("deuda_corto")]
        if any(p is not None for p in partes):
            anio["deuda_total"] = sum(p or 0 for p in partes)
    if anio.get("fcf") is None and anio.get("flujo_operativo") is not None and anio.get("capex") is not None:
        anio["fcf"] = anio["flujo_operativo"] - abs(anio["capex"])
    if anio.get("ebitda") is None and anio.get("utilidad_operativa") is not None and anio.get("depreciacion") is not None:
        anio["ebitda"] = anio["utilidad_operativa"] + abs(anio["depreciacion"])
    for campo in ("recompras", "dividendos", "capex"):
        if anio.get(campo) is not None:
            anio[campo] = abs(anio[campo])
    return anio


def _fila(df, nombres):
    if df is None or df.empty:
        return {}
    for nombre in nombres:
        if nombre in df.index:
            return {col.date().isoformat(): _numero(v) for col, v in df.loc[nombre].items()}
    return {}


def fundamentales_yahoo(ticker_yf):
    flujo, resultados, balance = ticker_yf.cashflow, ticker_yf.income_stmt, ticker_yf.balance_sheet
    series = {}
    for concepto, nombres in YAHOO_FLUJO.items():
        series[concepto] = _fila(flujo, nombres)
    for concepto, nombres in YAHOO_RESULTADOS.items():
        series[concepto] = _fila(resultados, nombres)
    for concepto, nombres in YAHOO_BALANCE.items():
        series[concepto] = _fila(balance, nombres)
    fcf_directo = _fila(flujo, ["Free Cash Flow"])
    fechas = sorted(set(series["flujo_operativo"]) | set(series["utilidad_neta"]), reverse=True)[:6]
    if not fechas:
        return None
    anios = []
    for fin in fechas:
        anio = {c: s.get(fin) for c, s in series.items()}
        anio["fecha"] = fin
        anio["fcf"] = fcf_directo.get(fin)
        anios.append(_completar(anio))
    acciones = next((a["acciones"] for a in anios if a.get("acciones")), None)
    # Los estados vienen en financialCurrency (TSM reporta en TWD aunque cotice en USD).
    try:
        moneda = (ticker_yf.info or {}).get("financialCurrency")
    except Exception:  # noqa: BLE001
        moneda = None
    return {"fuente": "Yahoo Finance", "anios": anios, "acciones": acciones, "moneda": moneda or "USD"}


def _suficiente(fund):
    if not fund or len(fund["anios"]) < 3:
        return False
    recientes = fund["anios"][:3]
    return all(a.get("fcf") is not None and a.get("utilidad_neta") is not None for a in recientes)


def obtener_fundamentales(ticker, ticker_yf, mapa):
    """SEC primero; si faltan datos clave, Yahoo. Devuelve None si no hay nada."""
    sec = None
    try:
        sec = fundamentales_sec(ticker, mapa)
    except Exception as exc:  # noqa: BLE001
        logger.info("SEC sin datos para %s: %s", ticker, exc)
    faltantes = _campos_faltantes(sec)
    if _suficiente(sec) and not faltantes:
        return sec
    try:
        yahoo = con_reintentos(lambda: fundamentales_yahoo(ticker_yf), intentos=2)
    except Exception as exc:  # noqa: BLE001
        logger.info("Yahoo sin estados financieros para %s: %s", ticker, exc)
        yahoo = None
    if not yahoo:
        return sec
    if sec and sec.get("moneda", "USD") != yahoo.get("moneda", "USD"):
        # No se mezclan cifras de monedas distintas.
        return sec if _suficiente(sec) else yahoo
    if not _suficiente(sec) and (not sec or len(yahoo["anios"]) >= len(sec["anios"])):
        # Completa huecos de Yahoo con lo que sí tenga la SEC.
        if sec:
            _rellenar(yahoo, sec)
            yahoo["acciones"] = yahoo.get("acciones") or sec.get("acciones")
            yahoo["fuente"] = "Yahoo Finance + SEC EDGAR"
        return yahoo
    # La SEC alcanza, pero le faltan conceptos (ZTS no reporta utilidad operativa):
    # se rellenan sólo esos huecos con Yahoo.
    if _rellenar(sec, yahoo):
        sec["fuente"] = "SEC EDGAR + Yahoo Finance"
    return sec


CAMPOS_CLAVE = ("utilidad_operativa", "utilidad_bruta", "ebitda", "efectivo", "deuda_total", "fcf", "ingresos")


def _campos_faltantes(fund):
    if not fund:
        return list(CAMPOS_CLAVE)
    return [c for c in CAMPOS_CLAVE if any(a.get(c) is None for a in fund["anios"][:3])]


def _rellenar(destino, origen):
    """Copia a `destino` los valores vacíos que `origen` tenga en la misma fecha. ¿Cambió algo?"""
    por_fecha = {a["fecha"]: a for a in origen["anios"]}
    cambio = False
    for anio in destino["anios"]:
        respaldo = por_fecha.get(anio["fecha"], {})
        for campo, valor in respaldo.items():
            if campo != "fecha" and anio.get(campo) is None and valor is not None:
                anio[campo] = valor
                cambio = True
        _completar(anio)
    return cambio


# ADR cuya acción ordinaria equivale a varias ADR: acciones ordinarias por cada ADR.
# Sin este ajuste, el valor por acción sale multiplicado por esa proporción.
ACCIONES_POR_ADR = {"TSM": 5}
