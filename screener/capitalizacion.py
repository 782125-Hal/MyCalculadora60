"""
Capitalización de mercado calculada con acciones por clase, no con el
`marketCap` de Yahoo (que, por ejemplo, valúa todas las unidades de FEMSA al
precio de la serie BD).

- Acciones propias: las de la portada del último reporte a la SEC; si no hay,
  las de Yahoo. Los ADR se convierten con su equivalencia explícita.
- Emisoras con varias series en la BMV: cada serie a su propio precio.
- Se comparan las acciones propias contra las de Yahoo, con ambas fechas:
  < 2% bien; 2% a 5% advertencia; > 5% sin explicación (ADR, varias series):
  «sin datos».
- La capitalización se convierte a la moneda de los estados financieros con
  el tipo de cambio del día del precio.
"""
from datetime import date

# Acciones ordinarias que representa cada ADR (verificado contra la SEC y Yahoo).
ACCIONES_POR_ADR = {"TSM": 5, "PDD": 4}

# Otras clases o series de la misma emisora que cuentan para su capitalización;
# cada una se valúa a su propio precio.
OTRAS_CLASES = {
    "FEMSAUBD.MX": ["FEMSAUB.MX"],  # FEMSA: unidades BD y B
    "HEI": ["HEI-A"],               # HEICO: clase común y clase A
    "LEN": ["LEN-B"],               # Lennar: clase A y clase B
}

# Un precio sin cambios o sin volumen en esta fracción de las últimas sesiones se marca como poco operado.
FRACCION_POCO_OPERADO = 0.5
SESIONES_REVISADAS = 20
DIAS_PRECIO_VIEJO = 4
# Una portada de la SEC más vieja que esto no sirve: en empresas con varias clases la API
# omite las portadas recientes y deja datos sueltos de años atrás (FOXA 2019, WMG 2020).
DIAS_PORTADA_MAXIMOS = 200


def factor_splits(splits, desde):
    """Producto de las razones de los splits posteriores a `desde` (fecha ISO)."""
    factor = 1.0
    for fecha, razon in splits or []:
        if fecha > desde:
            factor *= razon
    return factor


def ajustar_por_splits(estados, splits):
    """
    Lleva las acciones diluidas de cada periodo de la SEC a la base de hoy (los
    precios de Yahoo ya vienen ajustados; los reportes a la SEC no). Devuelve los
    splits aplicados.
    """
    if not splits or (estados or {}).get("fuente") != "SEC EDGAR":
        return []
    for periodo in estados["anios"] + ([estados["ttm"]] if estados.get("ttm") else []):
        if periodo.get("acciones_diluidas"):
            # Un reporte presentado después del split ya reexpresa las acciones de
            # años anteriores: se ajusta por la fecha de presentación del dato.
            origen = periodo.get("_origen", {}).get("acciones_diluidas")
            presentado = origen[5] if isinstance(origen, list) and len(origen) == 7 and origen[5] else periodo["fecha"]
            periodo["acciones_diluidas"] *= factor_splits(splits, presentado)
    return [{"fecha": f, "razon": r} for f, r in splits if f > estados["anios"][-1]["fecha"]]


def cambio_corporativo(estados, info, envios, clasificar, umbral, excepciones=()):
    """
    Revisa los 8-K con puntos 2.01 (adquisición o venta completada) y 3.02
    (venta de acciones) cuyo efecto todavía no está completo en los últimos
    12 meses de resultados (fecha del 8-K + 365 días > fin del último periodo).
    La marca no se quita sólo porque salga una portada o un 10-K nuevo.

    Devuelve None o {"nivel": "sin_datos" | "tope", "motivo": ..., "accn": ...}:
    - venta o spin-off: sin datos, aunque las acciones no cambien;
    - adquisición con acciones de hoy > `umbral`% sobre el promedio diluido del
      periodo de los resultados (ajustado por splits): sin datos;
    - adquisición en efectivo u operación menor, o tipo no determinado: tope en
      «vigilar», salvo excepción manual (`excepciones`: números de acceso).
    - 3.02 posterior a la última portada con acciones > `umbral`%: sin datos.
    `clasificar(accn)` devuelve {"tipo", "evidencia"} del 8-K.
    """
    from datetime import timedelta
    fin = estados["anios"][0]["fecha"]
    if estados.get("ttm") and estados["ttm"].get("fecha"):
        fin = max(fin, estados["ttm"]["fecha"])
    desde = (date.fromisoformat(fin) - timedelta(days=365)).isoformat()
    cifras = [v for v in (info.get("sharesOutstanding"), info.get("impliedSharesOutstanding")) if v]
    portada = estados.get("acciones") if estados.get("fuente") == "SEC EDGAR" else None
    if portada:
        cifras.append(portada["total"] / ACCIONES_POR_ADR.get(info.get("_ticker"), 1)
                      * factor_splits(info.get("splits"), portada["fecha"]))
    hoy = max(cifras) if cifras else None
    diluidas = estados["anios"][0].get("acciones_diluidas")  # ya ajustadas por splits
    crecimiento = (hoy - diluidas) / diluidas * 100 if hoy and diluidas else None
    texto_crec = f"acciones {crecimiento:+.1f}% contra el promedio diluido de {fin[:4]}" if crecimiento is not None else \
        "sin promedio diluido para comparar acciones"

    tope = None
    for fecha, forma, puntos, accn in sorted((envios or {}).get("envios", []), key=lambda e: e[0]):
        if fecha <= desde:
            continue
        if "2.01" in (puntos or ""):
            c = clasificar(accn) or {"tipo": "no determinado", "evidencia": ""}
            base = f"8-K del {fecha} (punto 2.01; {accn})"
            if c["tipo"] == "venta":
                return {"nivel": "sin_datos", "accn": accn,
                        "motivo": f"cambio corporativo: venta o spin-off, {base}; sin cifras comparables todavía"}
            if c["tipo"] in ("adquisicion", "no determinado") and crecimiento is not None and crecimiento > umbral:
                # Sin clasificar pero con más acciones: se trata como adquisición pagada con acciones.
                tipo = "adquisición" if c["tipo"] == "adquisicion" else "operación no clasificada"
                return {"nivel": "sin_datos", "accn": accn,
                        "motivo": f"cambio corporativo: {tipo} con emisión de acciones, {base}; {texto_crec}"}
            if accn not in excepciones:
                tipo = "adquisición en efectivo u operación menor" if c["tipo"] == "adquisicion" else \
                    "operación del 8-K no clasificada (revisar)"
                tope = tope or {"nivel": "tope", "accn": accn, "motivo": f"{tipo}, {base}; {texto_crec}"}
        elif "3.02" in (puntos or "") and portada and fecha > portada["fecha"] and crecimiento is not None \
                and crecimiento > umbral:
            return {"nivel": "sin_datos", "accn": accn,
                    "motivo": f"cambio corporativo: emisión de acciones, 8-K del {fecha} (punto 3.02; {accn}); {texto_crec}"}
    return tope


def estado_precio(historial, fecha_referencia):
    """{"viejo": bool, "poco_operado": bool, "fecha": ...} del último precio."""
    fechas = historial["fechas"]
    ultimo = fechas[-1]
    viejo = (date.fromisoformat(fecha_referencia) - date.fromisoformat(ultimo)).days > DIAS_PRECIO_VIEJO
    cierres = historial["cierres"][-SESIONES_REVISADAS - 1:]
    volumenes = (historial.get("volumenes") or [])[-SESIONES_REVISADAS:]
    sin_cambio = sum(1 for a, b in zip(cierres, cierres[1:]) if a == b)
    sin_volumen = sum(1 for v in volumenes if not v)
    poco = max(sin_cambio, sin_volumen) >= FRACCION_POCO_OPERADO * min(SESIONES_REVISADAS, max(len(cierres) - 1, 1))
    return {"viejo": viejo, "poco_operado": poco, "fecha": ultimo}


def liquidez(historial, sesiones=60):
    """Promedio diario operado (precio × volumen) en la moneda de cotización."""
    cierres = historial["cierres"][-sesiones:]
    volumenes = (historial.get("volumenes") or [])[-sesiones:]
    if not volumenes:
        return None
    montos = [c * (v or 0) for c, v in zip(cierres, volumenes)]
    return sum(montos) / len(montos) if montos else None


def grupo_diferencia(diferencia, umbral_advertencia, umbral_sin_datos):
    if diferencia is None:
        return "una sola fuente"
    if diferencia < umbral_advertencia:
        return f"menos de {umbral_advertencia:g}%"
    if diferencia <= umbral_sin_datos:
        return f"{umbral_advertencia:g}% a {umbral_sin_datos:g}%"
    return f"más de {umbral_sin_datos:g}%"


def calcular(ticker, *, estados, info, historiales, info_series, fx, fecha_fx, fecha_referencia, u,
             acciones_diluidas=None):
    """
    `fx`: unidades de la moneda de los estados por unidad de la moneda de cotización.
    `info_series`: {ticker de otra serie: info de Yahoo}.
    `acciones_diluidas`: promedio diluido del último año (tercera referencia).
    Devuelve un diccionario con la capitalización, sus fuentes y el estado.
    """
    hist = historiales[ticker]
    precio = hist["cierres"][-1]
    avisos, estado = [], "ok"
    explicacion = None

    # Yahoo publica dos cifras: sharesOutstanding (a veces sólo la clase cotizada) e
    # impliedSharesOutstanding (todas las clases). Se compara contra la más cercana.
    cifras_yahoo = [v for v in (info.get("sharesOutstanding"), info.get("impliedSharesOutstanding")) if v]
    splits = info.get("splits") or []
    componentes = []  # (ticker, acciones, precio, estado del precio)
    aplicados = []
    if ticker in OTRAS_CLASES:
        explicacion = "varias clases o series, cada una a su precio"
        if not info.get("sharesOutstanding"):
            return {"estado": "sin_datos", "causa": f"sin acciones de la serie {ticker}"}
        componentes.append((ticker, info["sharesOutstanding"], precio, estado_precio(hist, fecha_referencia)))
        for serie in OTRAS_CLASES[ticker]:
            h = historiales.get(serie)
            i = info_series.get(serie) or {}
            if not h or not i.get("sharesOutstanding"):
                return {"estado": "sin_datos", "causa": f"sin precio o acciones de la serie {serie}"}
            componentes.append((serie, i["sharesOutstanding"], h["cierres"][-1], estado_precio(h, fecha_referencia)))
        propias = sum(c[1] for c in componentes)
        fuente_acciones, fecha_acciones = "Yahoo, suma de clases", "consulta de hoy"
        # Se compara contra la portada de la SEC (total de clases) si es reciente; si no, contra Yahoo.
        portada = (estados or {}).get("acciones") if (estados or {}).get("fuente") == "SEC EDGAR" else None
        if portada and (date.fromisoformat(fecha_referencia) - date.fromisoformat(portada["fecha"])).days <= DIAS_PORTADA_MAXIMOS:
            cifras_yahoo = [portada["total"] * factor_splits(splits, portada["fecha"])]
            explicacion = None  # con portada, la suma de clases debe cuadrar
        else:
            cifras_yahoo = [info["impliedSharesOutstanding"]] if info.get("impliedSharesOutstanding") else []
    else:
        sec_acc = (estados or {}).get("acciones") if (estados or {}).get("fuente") == "SEC EDGAR" else None
        if sec_acc and (date.fromisoformat(fecha_referencia) - date.fromisoformat(sec_acc["fecha"])).days > DIAS_PORTADA_MAXIMOS:
            avisos.append(f"La portada de la SEC es del {sec_acc['fecha']}; se usaron las acciones de Yahoo.")
            sec_acc = None
        if sec_acc:
            propias = sec_acc["total"] / ACCIONES_POR_ADR.get(ticker, 1)
            fuente_acciones, fecha_acciones = "SEC (portada)", sec_acc["fecha"]
            if ticker in ACCIONES_POR_ADR:
                explicacion = f"ADR = {ACCIONES_POR_ADR[ticker]} acciones ordinarias"
            # Splits posteriores a la portada: las acciones se llevan a la base de hoy
            # (los precios de Yahoo ya vienen ajustados).
            for fecha, razon in splits:
                if fecha > sec_acc["fecha"]:
                    propias *= razon
                    aplicados.append({"fecha": fecha, "razon": razon})
            if aplicados:
                explicacion = "; ".join(f"split {a['razon']:g} por 1 del {a['fecha']}" for a in aplicados)
        else:
            if not cifras_yahoo:
                return {"estado": "sin_datos", "causa": "sin acciones en circulación"}
            # Sin portada se usa la cifra mayor (todas las clases), valuada al precio de esta clase.
            propias = max(cifras_yahoo)
            fuente_acciones, fecha_acciones = "Yahoo", "consulta de hoy"
            if len(cifras_yahoo) == 2 and abs(cifras_yahoo[0] - cifras_yahoo[1]) / propias * 100 > u["acciones_diferencia_advertencia"]:
                avisos.append(f"Varias clases de acciones ({cifras_yahoo[0]:,.0f} cotizadas; {propias:,.0f} en total) "
                              f"valuadas al precio de {ticker}.")
                estado = "advertencia"
            cifras_yahoo = []  # no hay segunda fuente con qué comparar
        componentes.append((ticker, propias, precio, estado_precio(hist, fecha_referencia)))

    if not propias:
        return {"estado": "sin_datos", "causa": "sin acciones en circulación"}

    diferencia, yahoo_acciones = None, None
    if cifras_yahoo:
        yahoo_acciones = min(cifras_yahoo, key=lambda v: abs(propias - v))
        diferencia = abs(propias - yahoo_acciones) / propias * 100
    # Tercera referencia: el promedio diluido del último año. Si coincide con Yahoo y no
    # con la portada, la portada incluye acciones que no están en circulación (PG&E: las
    # que tiene su subsidiaria) y se usa Yahoo.
    diluidas = acciones_diluidas
    if diluidas and aplicados:
        for a in aplicados:
            diluidas *= a["razon"]
    if diferencia is not None and diferencia > u["acciones_diferencia_sin_datos"] and not explicacion and diluidas \
            and abs(yahoo_acciones - diluidas) / diluidas * 100 <= u["acciones_diferencia_sin_datos"] \
            and abs(propias - diluidas) / diluidas * 100 > u["acciones_diferencia_sin_datos"]:
        avisos.append(f"La portada de la SEC ({propias:,.0f}, {fecha_acciones}) no coincide con el promedio diluido "
                      f"({diluidas:,.0f}); Yahoo ({yahoo_acciones:,.0f}) sí. Se usó Yahoo.")
        explicacion = "la portada incluye acciones que no están en circulación"
        propias, fuente_acciones, fecha_acciones = yahoo_acciones, "Yahoo (coincide con el promedio diluido)", "consulta de hoy"
        componentes[-1] = (ticker, propias, precio, componentes[-1][3])
        estado = "advertencia"
    grupo = grupo_diferencia(diferencia, u["acciones_diferencia_advertencia"], u["acciones_diferencia_sin_datos"])
    if diferencia is not None and diferencia > u["acciones_diferencia_sin_datos"] and not explicacion:
        estado = "sin_datos"
        avisos.append(f"Acciones propias ({propias:,.0f}, {fuente_acciones}, {fecha_acciones}) difieren "
                      f"{diferencia:.1f}% de Yahoo ({yahoo_acciones:,.0f}, consulta de hoy) sin explicación.")
    elif diferencia is not None and diferencia >= u["acciones_diferencia_advertencia"]:
        estado = "advertencia"
        avisos.append(f"Acciones propias ({propias:,.0f}, {fuente_acciones}, {fecha_acciones}) difieren "
                      f"{diferencia:.1f}% de Yahoo ({yahoo_acciones:,.0f}, consulta de hoy)"
                      + (f"; explicación: {explicacion}." if explicacion else "."))

    cap = sum((acc or 0) * p for _, acc, p, _ in componentes)
    rango = None
    dudosos = [c for c in componentes if c[3]["viejo"] or c[3]["poco_operado"]]
    for serie, _, _, ep in dudosos:
        avisos.append(f"Precio de {serie} {'viejo (último ' + ep['fecha'] + ')' if ep['viejo'] else 'poco operado'}.")
    if dudosos and len(componentes) > 1:
        # Rango: cada serie a su precio, o todas al precio de la serie principal.
        todas_al_principal = sum((acc or 0) for _, acc, _, _ in componentes) * precio
        rango = (min(cap, todas_al_principal), max(cap, todas_al_principal))
        if estado == "ok":
            estado = "advertencia"
    elif dudosos and estado == "ok":
        estado = "advertencia"

    if fx is None:
        return {"estado": "sin_datos", "causa": "sin tipo de cambio entre la moneda de cotización y la de los estados"}
    return {
        "estado": estado,
        "unidades": propias,
        "fuente_acciones": fuente_acciones,
        "fecha_acciones": fecha_acciones,
        "acciones_yahoo": yahoo_acciones,
        "diferencia": diferencia,
        "grupo": grupo,
        "explicacion": explicacion,
        "componentes": [{"ticker": t, "acciones": a, "precio": p, "precio_viejo": e["viejo"],
                         "poco_operado": e["poco_operado"], "fecha_precio": e["fecha"]} for t, a, p, e in componentes],
        "capitalizacion": cap,
        "capitalizacion_estados": cap * fx,
        "rango_estados": (rango[0] * fx, rango[1] * fx) if rango else None,
        "fx": fx,
        "fecha_fx": fecha_fx,
        "splits": aplicados,
        "avisos": avisos,
    }
