"""
Yahoo Finance (yfinance): estados financieros e información de la emisora.

Se usa cuando la SEC no tiene datos completos o al día (BMV, algunos 20-F).
Las cifras vienen en la moneda de reporte (`financialCurrency`), que puede
ser distinta a la de cotización (CEMEX reporta en USD y cotiza en MXN).
Yahoo no da formulario ni número de acceso: el origen de cada dato es la fila
de Yahoo y la fecha de consulta.
"""
import math
from datetime import date

# Filas que se guardan, por estado.
FILAS = {
    "resultados": ["Total Revenue", "Operating Revenue", "Gross Profit", "Operating Income", "Net Income Common Stockholders", "Net Income",
                   "Net Income Including Noncontrolling Interests", "Tax Provision", "Pretax Income",
                   "Interest Expense", "Diluted Average Shares", "Total Unusual Items"],
    "flujo": ["Operating Cash Flow", "Capital Expenditure", "Stock Based Compensation", "Repurchase Of Capital Stock",
              "Cash Dividends Paid", "Depreciation And Amortization", "Depreciation Amortization Depletion"],
    "balance": ["Stockholders Equity", "Common Stock Equity", "Cash And Cash Equivalents", "Long Term Debt",
                "Current Debt", "Total Debt", "Capital Lease Obligations", "Ordinary Shares Number"],
}
VERSION = "2"  # 2: acepta «Operating Revenue» (CNX, NVR, PCAR no traen «Total Revenue»)
VERSION_INFO = "2"  # 2: agrega los splits

CAMPOS_INFO = ["currency", "financialCurrency", "quoteType", "sector", "industry", "longName", "shortName",
               "sharesOutstanding", "impliedSharesOutstanding", "marketCap", "forwardPE", "trailingPE", "exchange"]

# concepto -> (estado, filas en orden de preferencia)
MAPA = {
    "ingresos": ("resultados", ["Total Revenue", "Operating Revenue"]),
    "utilidad_bruta": ("resultados", ["Gross Profit"]),
    "utilidad_operativa": ("resultados", ["Operating Income"]),
    "utilidad_neta": ("resultados", ["Net Income Common Stockholders", "Net Income"]),
    "utilidad_consolidada": ("resultados", ["Net Income Including Noncontrolling Interests"]),
    "impuestos": ("resultados", ["Tax Provision"]),
    "utilidad_antes_impuestos": ("resultados", ["Pretax Income"]),
    "gasto_intereses": ("resultados", ["Interest Expense"]),
    "acciones_diluidas": ("resultados", ["Diluted Average Shares"]),
    "partidas_extraordinarias": ("resultados", ["Total Unusual Items"]),
    "flujo_operativo": ("flujo", ["Operating Cash Flow"]),
    "capex": ("flujo", ["Capital Expenditure"]),
    "sbc": ("flujo", ["Stock Based Compensation"]),
    "recompras": ("flujo", ["Repurchase Of Capital Stock"]),
    "dividendos": ("flujo", ["Cash Dividends Paid"]),
    "depreciacion": ("flujo", ["Depreciation And Amortization", "Depreciation Amortization Depletion"]),
    "capital": ("balance", ["Stockholders Equity", "Common Stock Equity"]),
    "efectivo": ("balance", ["Cash And Cash Equivalents"]),
    "arrendamientos": ("balance", ["Capital Lease Obligations"]),
}
FLUJOS = [c for c, (estado, _) in MAPA.items() if estado != "balance"]
POSITIVOS = ("capex", "recompras", "dividendos", "gasto_intereses", "depreciacion", "sbc")
DEFINICIONES_DEUDA = {
    "largo+corto": "Deuda de largo plazo + deuda circulante (Yahoo), sin arrendamientos",
    "total-arrendamientos": "Deuda total − arrendamientos (Yahoo)",
    "total": "Deuda total (Yahoo), cero",
}


def _numero(valor):
    try:
        valor = float(valor)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(valor) else valor


def _tabla(df, filas):
    if df is None or df.empty:
        return {}
    salida = {}
    for fila in filas:
        if fila in df.index:
            valores = {col.date().isoformat(): _numero(v) for col, v in df.loc[fila].items()}
            valores = {f: v for f, v in valores.items() if v is not None}
            if valores:
                salida[fila] = valores
    return salida


def descargar_estados(ticker_yf, moneda):
    """Recorte de los estados anuales y trimestrales de Yahoo."""
    return {
        "moneda": moneda,
        "anual": {
            "resultados": _tabla(ticker_yf.income_stmt, FILAS["resultados"]),
            "flujo": _tabla(ticker_yf.cashflow, FILAS["flujo"]),
            "balance": _tabla(ticker_yf.balance_sheet, FILAS["balance"]),
        },
        "trimestral": {
            "resultados": _tabla(ticker_yf.quarterly_income_stmt, FILAS["resultados"]),
            "flujo": _tabla(ticker_yf.quarterly_cashflow, FILAS["flujo"]),
            "balance": _tabla(ticker_yf.quarterly_balance_sheet, FILAS["balance"]),
        },
    }


def validar_estados(recorte):
    if not recorte or not recorte.get("moneda"):
        return "llegó sin moneda de reporte"
    anual = recorte.get("anual") or {}
    resultados = anual.get("resultados", {})
    if not anual.get("flujo", {}).get("Operating Cash Flow"):
        return "llegó incompleta: sin flujo operativo anual"
    if not (resultados.get("Total Revenue") or resultados.get("Operating Revenue")):
        return "llegó incompleta: sin ingresos anuales"
    return None


def descargar_info(ticker_yf):
    info = ticker_yf.info or {}
    datos = {c: info.get(c) for c in CAMPOS_INFO}
    try:
        splits = ticker_yf.splits
        datos["splits"] = [[d.date().isoformat(), float(v)] for d, v in splits.items() if d.year >= 2018 and v]
    except Exception:  # noqa: BLE001
        datos["splits"] = None  # desconocido, no «sin splits»
    return datos


def validar_info(info):
    if not info or not info.get("currency") or not info.get("quoteType"):
        return "llegó vacía o incompleta: sin moneda o tipo de valor"
    return None


def _valor(estado, concepto, fecha):
    _, filas = MAPA[concepto]
    for fila in filas:
        if fecha in estado.get(fila, {}):
            return estado[fila][fecha], fila
    return None, None


def modo_deuda(balance, fecha):
    """Definición de deuda, elegida en el año más reciente y usada en toda la serie."""
    if fecha in balance.get("Long Term Debt", {}) and fecha in balance.get("Current Debt", {}):
        return "largo+corto"
    if fecha in balance.get("Total Debt", {}) and fecha in balance.get("Capital Lease Obligations", {}):
        return "total-arrendamientos"
    if balance.get("Total Debt", {}).get(fecha) == 0:
        return "total"
    return None


def _deuda(balance, fecha, modo):
    """(deuda, nota). Si falta una fila de la definición en ese año: sin dato, nunca cero."""
    fila = lambda nombre: balance.get(nombre, {}).get(fecha)  # noqa: E731
    if modo == "largo+corto":
        if fila("Long Term Debt") is None or fila("Current Debt") is None:
            return None, None
        return fila("Long Term Debt") + fila("Current Debt"), None
    if modo == "total-arrendamientos":
        if fila("Total Debt") is None or fila("Capital Lease Obligations") is None:
            return None, None
        deuda = max(0.0, fila("Total Debt") - fila("Capital Lease Obligations"))
        if deuda <= 0.01 * max(abs(fila("Total Debt")), 1):
            return 0.0, "Sin deuda financiera: la deuda total de Yahoo es sólo arrendamientos."
        return deuda, "Deuda = deuda total − arrendamientos (Yahoo no separa largo y corto plazo)."
    if modo == "total" and fila("Total Debt") is not None:
        return fila("Total Debt"), "Sin deuda: la deuda total de Yahoo es cero."
    return None, None


def _periodo(recorte, seccion, fecha, consultado, modo):
    estados = recorte[seccion]
    moneda = recorte["moneda"]
    periodo = {"fecha": fecha, "inicio": None, "_origen": {}}
    for concepto, (estado, _) in MAPA.items():
        valor, fila = _valor(estados.get(estado, {}), concepto, fecha)
        if valor is not None and concepto in POSITIVOS:
            valor = abs(valor)
        periodo[concepto] = valor
        if fila:
            periodo["_origen"][concepto] = [fila, moneda, None, fecha, "Yahoo", consultado, None]
    periodo["deuda"], nota = _deuda(estados.get("balance", {}), fecha, modo)
    if periodo["deuda"] is not None:
        periodo["_origen"]["deuda"] = ["Long Term Debt + Current Debt", moneda, None, fecha, "Yahoo", consultado, None]
    return periodo, nota


def _ttm(recorte, ultimo_anual, consultado):
    """Suma de los últimos cuatro trimestres posteriores al último año, si están completos."""
    trimestral = recorte.get("trimestral") or {}
    fechas = sorted(trimestral.get("flujo", {}).get("Operating Cash Flow", {}), reverse=True)
    if not fechas or fechas[0] <= ultimo_anual or len(fechas) < 4:
        return None
    cuatro = fechas[:4]
    if (date.fromisoformat(cuatro[0]) - date.fromisoformat(cuatro[3])).days > 290:
        return None  # trimestres no consecutivos
    ttm = {"fecha": cuatro[0], "_origen": {}}
    for concepto in FLUJOS:
        estado, _ = MAPA[concepto]
        valores = [_valor(trimestral.get(estado, {}), concepto, f)[0] for f in cuatro]
        if concepto == "acciones_diluidas":
            ttm[concepto] = valores[0]
        elif all(v is not None for v in valores):
            ttm[concepto] = sum(abs(v) if concepto in POSITIVOS else v for v in valores)
        else:
            ttm[concepto] = None
    balance = trimestral.get("balance", {})
    for concepto in ("capital", "efectivo", "arrendamientos"):
        ttm[concepto] = _valor(balance, concepto, cuatro[0])[0]
    ttm["deuda"], _ = _deuda(balance, cuatro[0], modo_deuda(balance, cuatro[0]))
    return ttm


def estados(recorte, consultado, forma="Yahoo"):
    """Misma forma que sec.estados(). `consultado` es la fecha de la copia (texto ISO)."""
    if validar_estados(recorte):
        return None
    anual = recorte["anual"]
    fechas = sorted(anual["flujo"]["Operating Cash Flow"], reverse=True)[:6]
    anios, notas = [], []
    modo = modo_deuda(anual.get("balance", {}), fechas[0])
    for fecha in fechas:
        periodo, nota = _periodo({"moneda": recorte["moneda"], "anual": anual}, "anual", fecha, consultado, modo)
        anios.append(periodo)
        if nota and fecha == fechas[0]:
            notas.append(nota)
    acciones = None
    filas = anual.get("balance", {}).get("Ordinary Shares Number", {})
    if filas:
        ultima = max(filas)
        acciones = {"total": filas[ultima], "fecha": ultima, "fuente": "Yahoo (balance)"}
    return {
        "fuente": "Yahoo Finance",
        "forma": forma,
        "moneda": recorte["moneda"],
        "anios": anios,
        "ttm": _ttm(recorte, fechas[0], consultado),
        "acciones": acciones,
        "definiciones": {"deuda": DEFINICIONES_DEUDA.get(modo)},
        "ultimo_anual": {"fin": fechas[0], "presentado": None, "accn": None, "forma": "Yahoo"},
        "notas": notas,
    }
