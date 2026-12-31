"""
SEC EDGAR companyfacts (10-K, 10-Q, 20-F y 40-F).

Se guarda sólo lo que usa el screener: por cada hecho, etiqueta, unidad,
inicio y fin del periodo, formulario, periodo fiscal, fecha de presentación y
número de acceso. Si más adelante hace falta otra etiqueta, basta agregarla a
ETIQUETAS: cambia la versión y la copia se vuelve a descargar.

Reglas:
- Moneda: la del último formulario anual (la unidad con más hechos en él). Las
  traducciones de conveniencia a dólares de los 20-F (PDD, TSM) se ignoran.
- Para cada fecha vale el dato del formulario presentado más recientemente
  (cifras reexpresadas).
- Las etiquetas de un mismo concepto son sinónimos (las empresas cambian de
  etiqueta con los años). La deuda no: tiene varias definiciones y se usa una
  sola por emisora (la que existe en el último balance) para toda la serie.
"""
import hashlib
from datetime import date, timedelta

from ..red import descargar_json

URL_CIK = "https://www.sec.gov/files/company_tickers.json"
URL_FACTS = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"
URL_ENVIOS = "https://data.sec.gov/submissions/CIK{cik:010d}.json"
VERSION_ENVIOS = "1"
# Puntos del 8-K que indican un cambio corporativo: 2.01 adquisición o disposición
# completada; 3.02 venta de acciones no registrada (por ejemplo, para pagar una compra).
PUNTOS_CAMBIO = ("2.01", "3.02")

FORMAS_ANUALES = {"10-K", "10-K/A", "20-F", "20-F/A", "40-F", "40-F/A"}
FORMAS_TRIMESTRALES = {"10-Q", "10-Q/A"}
DESDE = "2018-01-01"

# Flujos (duración anual): concepto -> sinónimos en orden de preferencia.
FLUJOS = {
    # «Revenues» primero: es el total. «RevenueFromContract…» excluye ingresos por
    # arrendamiento o intereses (en UDR es una parte mínima del total).
    "ingresos": ["Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "SalesRevenueNet",
                 "RevenueFromContractWithCustomerIncludingAssessedTax", "Revenue"],
    "utilidad_bruta": ["GrossProfit"],
    "costo_ventas": ["CostOfRevenue", "CostOfGoodsAndServicesSold", "CostOfGoodsSold", "CostOfSales"],
    "utilidad_operativa": ["OperatingIncomeLoss", "ProfitLossFromOperatingActivities"],
    # Utilidad de la controladora. La consolidada (con minoritarios) va aparte.
    "utilidad_neta": ["NetIncomeLoss", "ProfitLossAttributableToOwnersOfParent",
                      "NetIncomeLossAvailableToCommonStockholdersBasic"],
    "utilidad_consolidada": ["ProfitLoss"],
    "utilidad_minoritarios": ["NetIncomeLossAttributableToNoncontrollingInterest"],
    "impuestos": ["IncomeTaxExpenseBenefit", "IncomeTaxExpenseContinuingOperations"],
    "utilidad_antes_impuestos": [
        "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
        "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments",
        "ProfitLossBeforeTax"],
    "gasto_intereses": ["InterestExpense", "InterestExpenseNonoperating", "InterestExpenseDebt", "FinanceCosts"],
    "flujo_operativo": ["NetCashProvidedByUsedInOperatingActivities",
                        "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations",
                        "CashFlowsFromUsedInOperatingActivities"],
    "capex": ["PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets",
              "PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities", "PaymentsForCapitalImprovements",
              # Petroleras y gaseras (EOG, CNX): inversión en propiedades de petróleo y gas.
              "PaymentsToAcquireOilAndGasPropertyAndEquipment", "PaymentsToExploreAndDevelopOilAndGasProperties"],
    "depreciacion": ["DepreciationDepletionAndAmortization", "DepreciationAmortizationAndAccretionNet",
                     "DepreciationAndAmortization",
                     "DepreciationAmortisationAndImpairmentLossReversalOfImpairmentLossRecognisedInProfitOrLoss"],
    # Si no hay depreciación y amortización juntas, se suman las partes (GOOGL, MTD, CGNX).
    "depreciacion_sola": ["Depreciation"],
    "amortizacion_intangibles": ["AmortizationOfIntangibleAssets"],
    "sbc": ["ShareBasedCompensation", "AllocatedShareBasedCompensationExpense", "AdjustmentsForSharebasedPayments"],
    "recompras": ["PaymentsForRepurchaseOfCommonStock", "PaymentsForRepurchaseOfEquity"],
    "dividendos": ["PaymentsOfDividendsCommonStock", "PaymentsOfDividends", "DividendsPaidClassifiedAsFinancingActivities",
                   "PaymentsOfOrdinaryDividends", "DividendsCommonStockCash"],
}
ACCIONES_DILUIDAS = ["WeightedAverageNumberOfDilutedSharesOutstanding"]

# Saldos (instantáneos) con sinónimos.
SALDOS = {
    "capital": ["StockholdersEquity", "EquityAttributableToOwnersOfParent"],
    # Respaldo: capital con minoritarios, sólo si no hay el de la controladora (se anota).
    "capital_consolidado": ["StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"],
    "efectivo": ["CashAndCashEquivalentsAtCarryingValue", "CashAndCashEquivalents",
                 "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"],
}

CORTO_PLAZO = ["CommercialPaper", "ShortTermBorrowings", "OtherShortTermBorrowings"]
# Bonos y pagarés emitidos (IFRS): no forman parte de «Borrowings» en todas las empresas (TSM).
BONOS_IFRS = ["NoncurrentPortionOfNoncurrentBondsIssued", "CurrentPortionOfNoncurrentBondsIssued",
              "CurrentBondsIssuedAndCurrentPortionOfNoncurrentBondsIssued",
              "NoncurrentPortionOfNoncurrentNotesAndDebenturesIssued", "CurrentPortionOfNoncurrentNotesAndDebenturesIssued"]

# Definiciones de deuda financiera (sin arrendamientos operativos), en orden.
# (nombre, etiquetas obligatorias, etiquetas que se suman si existen, ¿incluye arrendamientos financieros?)
DEFINICIONES_DEUDA = [
    ("Deuda total de corto y largo plazo", ["DebtLongtermAndShorttermCombinedAmount"], [], False),
    ("Deuda de largo plazo (con vencimientos del año) + préstamos de corto plazo",
     ["LongTermDebt"], CORTO_PLAZO, False),
    ("Deuda de largo plazo no circulante + deuda circulante", ["LongTermDebtNoncurrent", "DebtCurrent"], [], False),
    ("Deuda de largo plazo no circulante + vencimientos del año + préstamos de corto plazo",
     ["LongTermDebtNoncurrent"], ["LongTermDebtCurrent"] + CORTO_PLAZO, False),
    ("Deuda y arrendamientos financieros de largo plazo + vencimientos del año + préstamos de corto plazo",
     ["LongTermDebtAndCapitalLeaseObligations"], ["LongTermDebtAndCapitalLeaseObligationsCurrent"] + CORTO_PLAZO, True),
    ("Pagarés convertibles de largo plazo + circulantes + préstamos de corto plazo",
     ["ConvertibleLongTermNotesPayable"], ["ConvertibleNotesPayableCurrent"] + CORTO_PLAZO, False),
    ("Deuda convertible no circulante + circulante + préstamos de corto plazo",
     ["ConvertibleDebtNoncurrent"], ["ConvertibleDebtCurrent"] + CORTO_PLAZO, False),
    ("Pagarés de largo plazo + circulantes + préstamos de corto plazo",
     ["LongTermNotesPayable"], ["NotesPayableCurrent"] + CORTO_PLAZO, False),
    ("Préstamos totales + bonos emitidos (IFRS)", ["Borrowings"], BONOS_IFRS, False),
    ("Préstamos no circulantes + circulantes + bonos emitidos (IFRS)", ["NoncurrentBorrowings"],
     ["CurrentBorrowingsAndCurrentPortionOfNoncurrentBorrowings"] + BONOS_IFRS, False),
    ("Préstamos de largo + corto plazo + bonos emitidos (IFRS)", ["LongtermBorrowings"],
     ["ShorttermBorrowings", "CurrentPortionOfLongtermBorrowings"] + BONOS_IFRS, False),
]

ARRENDAMIENTOS = {
    "operativos": (["OperatingLeaseLiability"], ["OperatingLeaseLiabilityNoncurrent", "OperatingLeaseLiabilityCurrent"]),
    "financieros": (["FinanceLeaseLiability"], ["FinanceLeaseLiabilityNoncurrent", "FinanceLeaseLiabilityCurrent"]),
    "ifrs": (["LeaseLiabilities"], ["NoncurrentLeaseLiabilities", "CurrentLeaseLiabilities"]),
}

ACCIONES_PORTADA = "EntityCommonStockSharesOutstanding"

# Montos que unas empresas reportan con signo negativo y otras positivo.
POSITIVOS = ("capex", "recompras", "dividendos", "gasto_intereses", "depreciacion", "sbc")


def _todas_las_etiquetas():
    etiquetas = {e for lista in FLUJOS.values() for e in lista} | {e for lista in SALDOS.values() for e in lista}
    etiquetas |= set(ACCIONES_DILUIDAS) | {ACCIONES_PORTADA}
    for _, oblig, extra, _ in DEFINICIONES_DEUDA:
        etiquetas |= set(oblig) | set(extra)
    for total, partes in ARRENDAMIENTOS.values():
        etiquetas |= set(total) | set(partes)
    return etiquetas


ETIQUETAS = frozenset(_todas_las_etiquetas())
VERSION = hashlib.sha1(",".join(sorted(ETIQUETAS)).encode()).hexdigest()[:12]


# ---------------------------------------------------------------- descarga

def mapa_cik(datos):
    """{ticker: cik} a partir de company_tickers.json."""
    mapa = {}
    for fila in (datos or {}).values():
        mapa[str(fila["ticker"]).upper().replace(".", "-")] = int(fila["cik_str"])
    return mapa


def descargar_mapa_cik():
    datos = descargar_json(URL_CIK)
    return {t: c for t, c in mapa_cik(datos).items()}


def recortar(facts):
    """Sólo las etiquetas de ETIQUETAS, desde 2018 y de formularios 10-K, 10-Q, 20-F y 40-F."""
    hechos = {}
    formas = FORMAS_ANUALES | FORMAS_TRIMESTRALES
    for espacio, conceptos in (facts or {}).get("facts", {}).items():
        for etiqueta, concepto in conceptos.items():
            if etiqueta not in ETIQUETAS:
                continue
            for unidad, filas in concepto.get("units", {}).items():
                conservar = [
                    [f.get("start"), f["end"], f["val"], f.get("form"), f.get("fp"), f.get("filed"), f.get("accn")]
                    for f in filas
                    if f.get("form") in formas and f.get("end", "") >= DESDE
                ]
                if conservar:
                    hechos.setdefault(etiqueta, {}).setdefault(unidad, []).extend(conservar)
    return {"cik": (facts or {}).get("cik"), "nombre": (facts or {}).get("entityName"), "hechos": hechos}


def validar(recorte):
    """None si sirve; si no, el motivo."""
    if not recorte or not recorte.get("hechos"):
        return "llegó vacía"
    hechos = recorte["hechos"]
    if not any(e in hechos for e in FLUJOS["flujo_operativo"] + FLUJOS["utilidad_neta"]):
        return "llegó incompleta: sin flujo operativo ni utilidad neta"
    return None


def descargar(cik):
    return recortar(descargar_json(URL_FACTS.format(cik=cik)))


def descargar_envios(cik):
    """8-K recientes: [[fecha, formulario, puntos, número de acceso]]."""
    datos = descargar_json(URL_ENVIOS.format(cik=cik)) or {}
    recientes = datos.get("filings", {}).get("recent", {})
    envios = [
        [recientes["filingDate"][i], recientes["form"][i], recientes["items"][i], recientes["accessionNumber"][i]]
        for i in range(len(recientes.get("form", [])))
        if recientes["form"][i] in ("8-K", "8-K/A") and recientes["filingDate"][i] >= "2024-01-01"
    ]
    return {"cik": cik, "envios": envios}


def validar_envios(contenido):
    return None if contenido and isinstance(contenido.get("envios"), list) else "llegó vacía"


URL_DOCUMENTO = "https://www.sec.gov/Archives/edgar/data/{cik}/{accn}/{archivo}"
URL_INDICE = "https://www.sec.gov/Archives/edgar/data/{cik}/{accn}/index.json"
VERSION_8K = "3"  # 3: más verbos de cierre

_VENTA = (r"(spin-?off|separation of|distribution of (all|the) |(completed|consummated|closed) (the |its )?(previously announced )?"
          r"(sale|divestiture|disposition)|sold (all|substantially)|divest)")
_COMPRA = (r"((completed|consummated|closed) (the |its )?(previously announced )?(acquisition|merger|business combination)|"
           r"completion of the (acquisition|merger)|became an? (direct |indirect )?wholly[- ]owned subsidiary|"
           r"scheme of arrangement|acquisition of|acquired|merger)")


def clasificar_201(texto):
    """
    Tipo de operación del punto 2.01 del 8-K: «venta» (spin-off, venta o
    desinversión), «adquisicion» o «no determinado». Se lee sólo la sección
    2.01; gana la primera mención.
    """
    import re
    texto = texto or ""
    # La portada a veces enumera «Item 2.01 … Item 2.03»: se usa la sección más larga.
    secciones = [m.group(1) for m in re.finditer(r"Item\s*2\.01(.*?)(?=Item\s*\d\.\d\d|$)", texto, re.I | re.S)]
    cuerpo = max(secciones, key=len) if secciones else texto
    # Muchos 8-K describen la operación en la «Introductory Note» y el punto 2.01 sólo la cita.
    if re.search(r"Introductory Note", cuerpo, re.I):
        nota = re.search(r"Introductory Note(.*?)(?=Item\s*\d\.\d\d|$)", texto, re.I | re.S)
        if nota:
            cuerpo = nota.group(1) + " " + cuerpo
    venta = re.search(_VENTA, cuerpo, re.I)
    compra = re.search(_COMPRA, cuerpo, re.I)
    if venta and (not compra or venta.start() < compra.start()):
        return "venta", cuerpo[max(0, venta.start() - 80): venta.end() + 160].strip()
    if compra:
        return "adquisicion", cuerpo[max(0, compra.start() - 80): compra.end() + 160].strip()
    return "no determinado", cuerpo[:240].strip()


def descargar_8k(cik, accn):
    """Clasificación del punto 2.01 de un 8-K: {"tipo", "evidencia", "accn"}."""
    import html
    import re
    from ..red import descargar_texto
    sin_guiones = accn.replace("-", "")
    indice = descargar_json(URL_INDICE.format(cik=cik, accn=sin_guiones)) or {}
    archivos = [i["name"] for i in indice.get("directory", {}).get("item", [])
                if i["name"].endswith(".htm") and not i["name"].startswith("R")]
    texto = ""
    for archivo in archivos[:2]:
        crudo = descargar_texto(URL_DOCUMENTO.format(cik=cik, accn=sin_guiones, archivo=archivo))
        texto += " " + re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", crudo)))
    tipo, evidencia = clasificar_201(texto)
    return {"tipo": tipo, "evidencia": re.sub(r"\s+", " ", evidencia)[:300], "accn": accn}


def validar_8k(contenido):
    return None if contenido and contenido.get("tipo") else "llegó vacía"


def cambios_corporativos(envios, desde):
    """8-K con adquisiciones completadas o emisión de acciones presentados después de `desde`."""
    cambios = []
    for fecha, forma, puntos, accn in (envios or {}).get("envios", []):
        encontrados = [p for p in PUNTOS_CAMBIO if p in (puntos or "")]
        if fecha > desde and encontrados:
            cambios.append({"fecha": fecha, "puntos": encontrados, "accn": accn})
    return sorted(cambios, key=lambda c: c["fecha"])


# ---------------------------------------------------------------- estados

def _f(texto):
    return date.fromisoformat(texto)


def _es_moneda(unidad):
    return len(unidad) == 3 and unidad.isalpha() and unidad.isupper()


def ultimo_anual(hechos, con_cifras=True):
    """
    (fecha de presentación, número de acceso, formulario) del último formulario
    anual. Con `con_cifras`, sólo cuentan los que traen montos: algunos 20-F
    recientes aparecen en la API sólo con la portada (TSM y CX en 2026).
    """
    mejor = None
    for unidades in hechos.values():
        for unidad, filas in unidades.items():
            if con_cifras and not _es_moneda(unidad):
                continue
            for inicio, fin, valor, forma, fp, presentado, accn in filas:
                if forma in FORMAS_ANUALES and (mejor is None or (presentado or "") > mejor[0]):
                    mejor = (presentado or "", accn, forma)
    return mejor


def moneda_de_reporte(hechos, accn):
    """La unidad monetaria con más hechos en el formulario `accn`."""
    cuenta = {}
    for unidades in hechos.values():
        for unidad, filas in unidades.items():
            if _es_moneda(unidad):
                cuenta[unidad] = cuenta.get(unidad, 0) + sum(1 for f in filas if f[6] == accn)
    cuenta = {u: n for u, n in cuenta.items() if n}
    return max(cuenta, key=cuenta.get) if cuenta else None


def _hechos(hechos, etiqueta, unidad):
    return hechos.get(etiqueta, {}).get(unidad, [])


def _serie_duracion(hechos, etiqueta, unidad, formas, dias=(330, 400)):
    """{fin: (valor, origen)} de duraciones de un año; vale el formulario más reciente."""
    serie = {}
    for inicio, fin, valor, forma, fp, presentado, accn in _hechos(hechos, etiqueta, unidad):
        if forma not in formas or not inicio:
            continue
        if not dias[0] <= (_f(fin) - _f(inicio)).days <= dias[1]:
            continue
        if fin not in serie or (presentado or "") >= serie[fin][1][5]:
            serie[fin] = (valor, [etiqueta, unidad, inicio, fin, forma, presentado, accn])
    return serie


def _serie_saldo(hechos, etiqueta, unidad, formas):
    serie = {}
    for inicio, fin, valor, forma, fp, presentado, accn in _hechos(hechos, etiqueta, unidad):
        if forma not in formas or inicio:
            continue
        if fin not in serie or (presentado or "") >= serie[fin][1][5]:
            serie[fin] = (valor, [etiqueta, unidad, None, fin, forma, presentado, accn])
    return serie


def _combinar(series):
    """Para cada fecha, el primer sinónimo que tenga dato (sólo para saldos de 10-Q)."""
    combinada = {}
    for serie in series:
        for fin, dato in serie.items():
            combinada.setdefault(fin, dato)
    return combinada


def _consistente(series, fecha_ref):
    """
    Una sola etiqueta por concepto: la que tiene dato en `fecha_ref` (si ninguna,
    la primera con datos). Otra etiqueta sólo llena fechas faltantes si en las
    fechas que comparten los valores coinciden (±1%): es el mismo dato con otro
    nombre, no otra definición.
    """
    con_datos = [s for s in series if s]
    if not con_datos:
        return {}
    principal = next((s for s in con_datos if fecha_ref in s), con_datos[0])
    combinada = dict(principal)
    for otra in con_datos:
        if otra is principal:
            continue
        comunes = set(principal) & set(otra)
        if comunes and all(abs(principal[f][0] - otra[f][0]) <= 0.01 * max(abs(principal[f][0]), 1) for f in comunes):
            for fin, dato in otra.items():
                combinada.setdefault(fin, dato)
    return combinada


def _saldos(hechos, unidad, formas):
    return {e: _serie_saldo(hechos, e, unidad, formas) for e in ETIQUETAS}


def _elegir_definicion_deuda(saldos, fecha):
    for definicion in DEFINICIONES_DEUDA:
        _, oblig, _, _ = definicion
        if all(fecha in saldos[e] for e in oblig):
            return definicion
    return None


def _borrowings_sin_corto_plazo(saldos, fecha):
    """
    En IFRS, «Borrowings» a veces es sólo largo plazo + su porción circulante
    (FEMSA) y a veces incluye los préstamos de corto plazo (CEMEX). Se suman los
    de corto plazo sólo si «Borrowings» cuadra con largo plazo + porción circulante.
    """
    total = saldos["Borrowings"].get(fecha)
    largo = saldos["LongtermBorrowings"].get(fecha)
    porcion = saldos["CurrentPortionOfLongtermBorrowings"].get(fecha)
    corto = saldos["ShorttermBorrowings"].get(fecha)
    if not (total and largo and porcion and corto):
        return None
    return corto if abs(largo[0] + porcion[0] - total[0]) <= 0.005 * abs(total[0]) else None


def partes_deuda(saldos, definicion, fecha_ref):
    """
    Etiquetas que forman la deuda, fijadas en el balance más reciente y usadas
    igual en todos los años: una parte que falta en otro año deja la deuda de
    ese año sin dato, no en cero.
    """
    _, oblig, extra, _ = definicion
    partes = list(oblig) + [e for e in extra if fecha_ref in saldos[e]]
    if oblig == ["Borrowings"] and _borrowings_sin_corto_plazo(saldos, fecha_ref):
        corto = saldos["ShorttermBorrowings"][fecha_ref][0]
        porcion = saldos["CurrentPortionOfLongtermBorrowings"][fecha_ref][0]
        if corto != porcion:  # en CEMEX son la misma cifra con dos nombres
            partes.append("ShorttermBorrowings")
    return partes


def _deuda(saldos, partes, fecha):
    if not partes or not all(fecha in saldos[e] for e in partes):
        return None, None
    valores = [saldos[e][fecha] for e in partes]
    return sum(v for v, _ in valores), [o for _, o in valores]


def _arrendamientos(saldos, fecha, incluye_financieros):
    total, origen, hay = 0.0, [], False
    for tipo, (completo, partes) in ARRENDAMIENTOS.items():
        if tipo == "financieros" and incluye_financieros:
            continue
        if fecha in saldos[completo[0]]:
            valor, o = saldos[completo[0]][fecha]
            total, hay = total + valor, True
            origen.append(o)
            continue
        presentes = [saldos[p][fecha] for p in partes if fecha in saldos[p]]
        if presentes:
            total, hay = total + sum(v for v, _ in presentes), True
            origen += [o for _, o in presentes]
    return (total if hay else None), origen


def acciones_portada(hechos):
    """Acciones en circulación de la portada más reciente (suma de clases). {"total", "fecha", "accn"}."""
    filas = _hechos(hechos, ACCIONES_PORTADA, "shares")
    if not filas:
        return None
    ultima = max(filas, key=lambda f: (f[1], f[5] or ""))
    fecha, accn = ultima[1], ultima[6]
    # Varias clases de acciones se reportan por separado en la misma portada.
    clases = [f[2] for f in filas if f[1] == fecha and f[6] == accn]
    return {"total": float(sum(clases)), "fecha": fecha, "accn": accn, "clases": len(clases)}


def _ttm(hechos, unidad, anio, saldos, partes):
    """Últimos 12 meses: año fiscal + acumulado del año actual − acumulado del año anterior (10-Q)."""
    fin_fy = anio["fecha"]
    inicio_actual = (_f(fin_fy) + timedelta(days=1)).isoformat()
    candidatos = {}
    for etiquetas in list(FLUJOS.values()):
        for e in etiquetas:
            for inicio, fin, valor, forma, fp, presentado, accn in _hechos(hechos, e, unidad):
                if forma in FORMAS_TRIMESTRALES and inicio and abs((_f(inicio) - _f(inicio_actual)).days) <= 7 and fin > fin_fy:
                    candidatos[fin] = max(candidatos.get(fin, ""), presentado or "")
    if not candidatos:
        return None
    fin_q = max(candidatos)
    ttm = {"fecha": fin_q, "_origen": {}}
    for concepto, etiquetas in FLUJOS.items():
        if anio.get(concepto) is None:
            ttm[concepto] = None
            continue
        actual = previo = None
        for e in etiquetas:
            for inicio, fin, valor, forma, fp, presentado, accn in _hechos(hechos, e, unidad):
                if forma not in FORMAS_TRIMESTRALES or not inicio:
                    continue
                dato = (valor, [e, unidad, inicio, fin, forma, presentado, accn])
                if fin == fin_q and abs((_f(inicio) - _f(inicio_actual)).days) <= 7:
                    if not actual or (presentado or "") >= actual[1][5]:
                        actual = dato
                elif abs((_f(fin) - (_f(fin_q) - timedelta(days=365))).days) <= 7 and \
                        abs((_f(inicio) - (_f(inicio_actual) - timedelta(days=365))).days) <= 7:
                    if not previo or (presentado or "") >= previo[1][5]:
                        previo = dato
            if actual and previo:
                break
            actual = previo = None
        if actual and previo:
            if concepto in POSITIVOS:
                ttm[concepto] = anio[concepto] + abs(actual[0]) - abs(previo[0])
            else:
                ttm[concepto] = anio[concepto] + actual[0] - previo[0]
            ttm["_origen"][concepto] = [actual[1], previo[1]]
        else:
            ttm[concepto] = None
    trimestrales = _saldos(hechos, unidad, FORMAS_TRIMESTRALES)
    for concepto, etiquetas in SALDOS.items():
        dato = _combinar(trimestrales[e] for e in etiquetas).get(fin_q)
        ttm[concepto] = dato[0] if dato else None
    ttm["deuda"], _ = _deuda(trimestrales, partes, fin_q)
    return ttm


def estados(recorte):
    """Estados anuales (más reciente primero) en la moneda de reporte. None si no hay formulario anual."""
    hechos = (recorte or {}).get("hechos") or {}
    ultimo = ultimo_anual(hechos)
    if not ultimo:
        return None
    presentado, accn, forma = ultimo
    moneda = moneda_de_reporte(hechos, accn)
    if not moneda:
        return None
    por_etiqueta = {c: [_serie_duracion(hechos, e, moneda, FORMAS_ANUALES) for e in etiquetas]
                    for c, etiquetas in FLUJOS.items()}
    por_etiqueta["acciones_diluidas"] = [_serie_duracion(hechos, e, "shares", FORMAS_ANUALES) for e in ACCIONES_DILUIDAS]
    fechas = sorted({f for c in ("flujo_operativo", "utilidad_neta") for serie in por_etiqueta[c] for f in serie},
                    reverse=True)[:6]
    if not fechas:
        return None
    flujos = {c: _consistente(series, fechas[0]) for c, series in por_etiqueta.items()}
    saldos = _saldos(hechos, moneda, FORMAS_ANUALES)
    combinados = {c: _consistente([saldos[e] for e in etiquetas], fechas[0]) for c, etiquetas in SALDOS.items()}
    definicion = _elegir_definicion_deuda(saldos, fechas[0])
    partes = partes_deuda(saldos, definicion, fechas[0]) if definicion else []

    anios = []
    for fin in fechas:
        anio = {"fecha": fin, "inicio": None, "_origen": {}}
        for concepto, serie in list(flujos.items()) + list(combinados.items()):
            if fin in serie:
                anio[concepto], anio["_origen"][concepto] = serie[fin]
                if concepto in flujos and serie[fin][1][2]:
                    anio["inicio"] = serie[fin][1][2]
            else:
                anio[concepto] = None
        if anio["utilidad_bruta"] is None and anio["ingresos"] is not None and anio["costo_ventas"] is not None:
            anio["utilidad_bruta"] = anio["ingresos"] - anio["costo_ventas"]
            anio["_origen"]["utilidad_bruta"] = ["ingresos − costo_ventas"]
        anio["deuda"], origen = _deuda(saldos, partes, fin)
        if origen:
            anio["_origen"]["deuda"] = origen
        anio["arrendamientos"], origen = _arrendamientos(saldos, fin, bool(definicion and definicion[3]))
        if origen:
            anio["_origen"]["arrendamientos"] = origen
        for campo in POSITIVOS:
            if anio.get(campo) is not None:
                anio[campo] = abs(anio[campo])
        anios.append(anio)

    notas = []
    if anios[0]["utilidad_neta"] is None and anios[0]["utilidad_consolidada"] is not None:
        # Sólo «ProfitLoss»: se restan los minoritarios cuando se reportan, igual en toda la serie.
        for anio in anios:
            if anio["utilidad_consolidada"] is None:
                continue
            minoritarios = anio.get("utilidad_minoritarios")
            anio["utilidad_neta"] = anio["utilidad_consolidada"] - (minoritarios if minoritarios is not None else 0)
            anio["_origen"]["utilidad_neta"] = ["ProfitLoss − NetIncomeLossAttributableToNoncontrollingInterest"
                                                if minoritarios is not None else "ProfitLoss (sin minoritarios reportados)"]
        notas.append("No reporta utilidad de la controladora; se usa la utilidad consolidada menos minoritarios "
                     "(si no reporta minoritarios, se supone que no tiene).")
    if anios[0]["capital"] is None and anios[0].get("capital_consolidado") is not None:
        for anio in anios:
            anio["capital"] = anio.get("capital_consolidado")
            if anio["capital"] is not None:
                anio["_origen"]["capital"] = anio["_origen"].get("capital_consolidado")
        notas.append("No reporta capital de la controladora; se usa el capital con minoritarios.")
    if anios[0]["utilidad_operativa"] is None and anios[0]["utilidad_antes_impuestos"] is not None \
            and anios[0]["gasto_intereses"] is not None:
        # Sin subtotal de utilidad operativa: se usa la misma aproximación en toda la serie.
        for anio in anios:
            if anio["utilidad_antes_impuestos"] is not None and anio["gasto_intereses"] is not None:
                anio["utilidad_operativa"] = anio["utilidad_antes_impuestos"] + anio["gasto_intereses"]
                anio["_origen"]["utilidad_operativa"] = ["utilidad_antes_impuestos + gasto_intereses"]
            else:
                anio["utilidad_operativa"] = None
        notas.append("No reporta utilidad operativa; se aproxima como utilidad antes de impuestos + gasto por intereses.")
    if anios[0]["depreciacion"] is None and anios[0].get("depreciacion_sola") is not None:
        for anio in anios:
            if anio.get("depreciacion_sola") is not None:
                amortizacion = anio.get("amortizacion_intangibles")
                anio["depreciacion"] = abs(anio["depreciacion_sola"]) + (abs(amortizacion) if amortizacion is not None else 0)
                anio["_origen"]["depreciacion"] = ["Depreciation + AmortizationOfIntangibleAssets"
                                                   if amortizacion is not None else "Depreciation (sin amortización reportada)"]
            else:
                anio["depreciacion"] = None
        notas.append("Depreciación y amortización reportadas por separado; se suman.")
        sin_amortizacion = [a["fecha"] for a in anios if a.get("depreciacion_sola") is not None
                            and a.get("amortizacion_intangibles") is None]
        if sin_amortizacion:
            notas.append("Sin amortización de intangibles reportada en " + ", ".join(sin_amortizacion)
                         + ": el EBITDA de esos años sólo incluye depreciación (conservador).")
    reciente = ultimo_anual(hechos, con_cifras=False)
    if reciente and reciente[1] != accn and reciente[0] > presentado:
        notas.append(f"La SEC tiene un {reciente[2]} presentado el {reciente[0]} sin cifras en su API; "
                     f"se usó el presentado el {presentado}.")
    if definicion and definicion[3]:
        notas.append("La deuda reportada incluye arrendamientos financieros; no se pueden separar.")
    tipo = forma.split("/")[0]
    return {
        "fuente": "SEC EDGAR",
        "forma": tipo,
        "moneda": moneda,
        "anios": anios,
        "ttm": _ttm(hechos, moneda, anios[0], saldos, partes) if tipo == "10-K" else None,
        "acciones": acciones_portada(hechos),
        "definiciones": {"deuda": definicion[0] if definicion else None, "partes_deuda": partes},
        "ultimo_anual": {"fin": fechas[0], "presentado": presentado, "accn": accn, "forma": forma},
        "notas": notas,
    }
