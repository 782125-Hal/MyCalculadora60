"""
Cálculo de métricas, filtros, puntaje, valuación y riesgo.

Todo es aritmética sobre los datos descargados; no hay modelos de lenguaje.
Las funciones reciben diccionarios simples para poder probarlas sin red.
"""
import statistics

TASA_IMPUESTO_SUPUESTA = 0.21


def _div(a, b):
    if a is None or b in (None, 0):
        return None
    return a / b


def cagr(inicial, final, periodos):
    if inicial is None or final is None or inicial <= 0 or final <= 0 or periodos <= 0:
        return None
    return ((final / inicial) ** (1 / periodos) - 1) * 100


def calcular_metricas(fund, precio, acciones):
    """Métricas a partir de los estados financieros anuales (más reciente primero)."""
    anios = fund["anios"] if fund else []
    ultimo = anios[0] if anios else {}
    m = {"fuente_estados": fund["fuente"] if fund else None, "anios_disponibles": len(anios)}

    # ROE de cada uno de los últimos años
    roes = []
    for a in anios[:5]:
        roe = _div(a.get("utilidad_neta"), a.get("capital"))
        roes.append(roe * 100 if roe is not None and a.get("capital", 0) > 0 else None)
    m["roe_anual"] = roes
    m["roe"] = roes[0] if roes else None

    # ROIC = utilidad operativa × (1 − tasa de impuesto) / (capital + deuda − efectivo)
    tasa = TASA_IMPUESTO_SUPUESTA
    if ultimo.get("impuestos") is not None and (ultimo.get("utilidad_antes_impuestos") or 0) > 0:
        efectiva = ultimo["impuestos"] / ultimo["utilidad_antes_impuestos"]
        if 0 <= efectiva <= 0.5:
            tasa = efectiva
    capital_invertido = None
    if ultimo.get("capital") is not None:
        capital_invertido = ultimo["capital"] + (ultimo.get("deuda_total") or 0) - (ultimo.get("efectivo") or 0)
    roic = _div(ultimo.get("utilidad_operativa") * (1 - tasa) if ultimo.get("utilidad_operativa") is not None else None,
                capital_invertido if capital_invertido and capital_invertido > 0 else None)
    m["roic"] = roic * 100 if roic is not None else None

    deuda_neta = None
    if ultimo.get("deuda_total") is not None or ultimo.get("efectivo") is not None:
        deuda_neta = (ultimo.get("deuda_total") or 0) - (ultimo.get("efectivo") or 0)
    m["deuda_neta"] = deuda_neta
    m["deuda_neta_ebitda"] = _div(deuda_neta, ultimo.get("ebitda")) if (ultimo.get("ebitda") or 0) > 0 else None
    if deuda_neta is not None and deuda_neta <= 0:
        m["deuda_neta_ebitda"] = 0.0  # caja neta
    de = _div(ultimo.get("deuda_total"), ultimo.get("capital"))
    m["deuda_capital"] = de if de is not None and ultimo.get("capital", 0) > 0 else None
    if ultimo.get("deuda_total") is None and ultimo.get("capital"):
        m["deuda_capital"] = 0.0  # sin deuda reportada

    fcfs = [a.get("fcf") for a in anios[:5]]
    m["fcf_anual"] = fcfs
    m["fcf"] = fcfs[0] if fcfs else None
    validos = [f for f in fcfs if f is not None]
    m["fcf_crecimiento"] = cagr(validos[-1], validos[0], len(validos) - 1) if len(validos) >= 3 else None
    m["fcf_todos_positivos"] = bool(validos) and len(validos) == len([f for f in fcfs if f is not None]) and all(f > 0 for f in validos)

    margenes_op = [(_div(a.get("utilidad_operativa"), a.get("ingresos")) or 0) * 100
                   if a.get("utilidad_operativa") is not None and a.get("ingresos") else None for a in anios[:5]]
    m["margen_operativo_anual"] = margenes_op
    m["margen_operativo"] = margenes_op[0] if margenes_op else None

    margenes_brutos = [(_div(a.get("utilidad_bruta"), a.get("ingresos"))) * 100
                       for a in anios[:5] if a.get("utilidad_bruta") is not None and a.get("ingresos")]
    m["margen_bruto"] = statistics.mean(margenes_brutos) if margenes_brutos else None
    m["margen_bruto_variacion"] = (max(margenes_brutos) - min(margenes_brutos)) if len(margenes_brutos) >= 3 else None

    retornos = [a for a in anios[:5] if (a.get("recompras") or 0) > 0 or (a.get("dividendos") or 0) > 0]
    m["anios_con_retorno"] = len(retornos) if anios else None

    capitalizacion = precio * acciones if precio and acciones else None
    m["capitalizacion"] = capitalizacion
    fy = _div(m["fcf"], capitalizacion)
    m["fcf_yield"] = fy * 100 if fy is not None else None
    m["p_fcf"] = _div(capitalizacion, m["fcf"]) if (m["fcf"] or 0) > 0 else None
    positivos = [f for f in fcfs if f is not None and f > 0]
    m["fcf_normalizado"] = statistics.median(validos) if len(validos) >= 3 else None
    m["fcf_normalizado_por_accion"] = _div(m["fcf_normalizado"], acciones)
    m["fcf_yield_normalizado"] = (_div(m["fcf_normalizado"], capitalizacion) or 0) * 100 if m["fcf_normalizado"] and capitalizacion else None
    m["acciones_con_fcf_positivo"] = len(positivos)
    return m


def valuar(m, u):
    """
    Valor intrínseco por acción: promedio de dos métodos.
    1) DCF a 10 años sobre el flujo libre normalizado (mediana de 5 años),
       creciendo al ritmo histórico del flujo libre acotado entre 0% y el tope,
       descontado a la tasa configurada, con crecimiento perpetuo al final.
       Al valor de la empresa se le resta la deuda neta.
    2) Flujo libre normalizado por acción × múltiplo configurado.
    """
    fcf_accion = m.get("fcf_normalizado_por_accion")
    if not fcf_accion or fcf_accion <= 0:
        return {"valor_dcf": None, "valor_multiplo": None, "valor_intrinseco": None, "precio_entrada": None}

    g = m.get("fcf_crecimiento")
    g = 0.0 if g is None else max(0.0, min(g, u["crecimiento_fcf_maximo_dcf"]))
    g /= 100
    r = u["tasa_descuento"] / 100
    gt = min(u["crecimiento_terminal"] / 100, r - 0.01)
    flujo, valor = fcf_accion, 0.0
    for anio in range(1, 11):
        flujo *= 1 + g
        valor += flujo / (1 + r) ** anio
    terminal = flujo * (1 + gt) / (r - gt)
    valor += terminal / (1 + r) ** 10
    deuda_neta_accion = None
    if m.get("deuda_neta") is not None and m.get("fcf_normalizado"):
        # acciones implícitas = flujo normalizado / flujo por acción
        n_acciones = m["fcf_normalizado"] / fcf_accion
        deuda_neta_accion = m["deuda_neta"] / n_acciones
    valor_dcf = valor - (deuda_neta_accion or 0)
    valor_multiplo = fcf_accion * u["multiplo_fcf_normalizado"]
    candidatos = [v for v in (valor_dcf, valor_multiplo) if v and v > 0]
    intrinseco = statistics.mean(candidatos) if candidatos else None
    return {
        "valor_dcf": valor_dcf,
        "valor_multiplo": valor_multiplo,
        "valor_intrinseco": intrinseco,
        "precio_entrada": intrinseco * (1 - u["margen_seguridad"] / 100) if intrinseco else None,
        "crecimiento_dcf": g * 100,
    }


def _filtro(clave, nombre, valor, pasa, detalle):
    return {"clave": clave, "nombre": nombre, "valor": valor, "pasa": bool(pasa), "detalle": detalle}


def _fmt(v, sufijo="", dec=1):
    return "sin dato" if v is None else f"{v:,.{dec}f}{sufijo}"


def evaluar_filtros(m, mercado, u, medianas_sector):
    f = []
    roes = [r for r in m.get("roe_anual", [])[: int(u["anios_roe"])]]
    completos = len(roes) == int(u["anios_roe"]) and all(r is not None for r in roes)
    f.append(_filtro("roe", f"ROE ≥ {u['roe_minimo']:g}% durante {int(u['anios_roe'])} años",
                     min(roes) if completos else None,
                     completos and min(roes) >= u["roe_minimo"],
                     f"ROE más bajo del periodo: {_fmt(min(roes) if completos else None, '%')}"))
    f.append(_filtro("roic", f"ROIC ≥ {u['roic_minimo']:g}%", m.get("roic"),
                     m.get("roic") is not None and m["roic"] >= u["roic_minimo"],
                     f"ROIC {_fmt(m.get('roic'), '%')}"))
    dne, dc = m.get("deuda_neta_ebitda"), m.get("deuda_capital")
    pasa_deuda = (dne is not None and dne < u["deuda_neta_ebitda_max"]) or (dc is not None and dc < u["deuda_capital_max"])
    f.append(_filtro("deuda", f"Deuda neta/EBITDA < {u['deuda_neta_ebitda_max']:g} o deuda/capital < {u['deuda_capital_max']:g}",
                     dne, pasa_deuda, f"Deuda neta/EBITDA {_fmt(dne, 'x', 2)}; deuda/capital {_fmt(dc, 'x', 2)}"))
    crec = m.get("fcf_crecimiento")
    f.append(_filtro("fcf", f"Flujo libre positivo y creciendo ≥ {u['crecimiento_fcf_minimo']:g}% anual", crec,
                     m.get("fcf_todos_positivos") and crec is not None and crec >= u["crecimiento_fcf_minimo"],
                     f"Crecimiento anual {_fmt(crec, '%')}; {'todos los años positivos' if m.get('fcf_todos_positivos') else 'algún año negativo o sin dato'}"))
    mo = [x for x in m.get("margen_operativo_anual", []) if x is not None]
    cambio = (mo[0] - mo[-1]) if len(mo) >= 3 else None
    f.append(_filtro("margen_operativo", "Margen operativo estable o en aumento", cambio,
                     cambio is not None and cambio >= -u["tolerancia_margen_operativo"],
                     f"Cambio en el periodo: {_fmt(cambio, ' puntos')}"))

    sector = mercado.get("sector") or ""
    mediana = medianas_sector.get(sector, {})
    fpe, pfcf = mercado.get("forward_pe"), m.get("p_fcf")
    ref_pe = [x for x in (mercado.get("pe_promedio_5a"), mediana.get("forward_pe")) if x]
    ref_pfcf = [x for x in (mercado.get("pfcf_promedio_5a"), mediana.get("p_fcf")) if x]
    barato_pe = fpe is not None and fpe > 0 and any(fpe < r for r in ref_pe)
    barato_pfcf = pfcf is not None and any(pfcf < r for r in ref_pfcf)
    fy = m.get("fcf_yield")
    f.append(_filtro("valuacion", f"Valuación atractiva y flujo libre/precio ≥ {u['fcf_yield_minimo']:g}%", fy,
                     (barato_pe or barato_pfcf) and fy is not None and fy >= u["fcf_yield_minimo"],
                     f"P/E adelantado {_fmt(fpe, '', 1)} (ref. {_fmt(min(ref_pe) if ref_pe else None, '', 1)}); "
                     f"P/FCF {_fmt(pfcf, '', 1)} (ref. {_fmt(min(ref_pfcf) if ref_pfcf else None, '', 1)}); "
                     f"flujo libre/precio {_fmt(fy, '%')}"))
    anios_ret = m.get("anios_con_retorno")
    f.append(_filtro("retorno", f"Recompras o dividendos en ≥ {int(u['anios_retorno_minimos'])} de 5 años", anios_ret,
                     anios_ret is not None and anios_ret >= u["anios_retorno_minimos"],
                     f"{anios_ret if anios_ret is not None else 'sin dato'} años con recompras o dividendos"))
    mb, var = m.get("margen_bruto"), m.get("margen_bruto_variacion")
    f.append(_filtro("ventaja", f"Margen bruto ≥ {u['margen_bruto_minimo']:g}% y estable (±{u['variacion_margen_bruto_max']:g} pts)",
                     mb, mb is not None and mb >= u["margen_bruto_minimo"] and var is not None and var <= u["variacion_margen_bruto_max"],
                     f"Margen bruto promedio {_fmt(mb, '%')}, variación {_fmt(var, ' pts')}"))
    caida = mercado.get("caida_desde_maximo")
    f.append(_filtro("descuento", f"Precio ≥ {u['descuento_minimo_maximo']:g}% abajo del máximo de 52 semanas", caida,
                     caida is not None and caida >= u["descuento_minimo_maximo"],
                     f"Caída desde el máximo: {_fmt(caida, '%')}"))
    return f


def _escala(valor, malo, bueno):
    """0 a 1 según dónde cae `valor` entre `malo` y `bueno`."""
    if valor is None:
        return 0.0
    if bueno == malo:
        return 0.0
    return max(0.0, min(1.0, (valor - malo) / (bueno - malo)))


def calcular_puntaje(m, mercado, filtros, valuacion):
    """
    Puntaje 0–100 que combina qué filtros pasa (60 puntos) con qué tan bien
    se ven las métricas (40 puntos). Así siempre hay un orden aunque ninguna
    acción pase todo.
    """
    puntos_filtros = 60 * sum(1 for x in filtros if x["pasa"]) / len(filtros)
    roes = [r for r in m.get("roe_anual", []) if r is not None]
    calidad = (
        8 * _escala(min(roes) if roes else None, 0, 25)
        + 6 * _escala(m.get("roic"), 0, 20)
        + 6 * _escala(m.get("fcf_yield"), 0, 8)
        + 5 * _escala(m.get("margen_bruto"), 20, 60)
        + 5 * _escala(-(m.get("deuda_neta_ebitda") if m.get("deuda_neta_ebitda") is not None else 5), -4, 0)
    )
    precio, intrinseco = mercado.get("precio"), valuacion.get("valor_intrinseco")
    margen = (1 - precio / intrinseco) * 100 if precio and intrinseco else None
    calidad += 10 * _escala(margen, -20, 40)
    return round(puntos_filtros + calidad, 1), margen


def riesgo_principal(m, mercado):
    """Una o dos líneas con el riesgo más visible, por reglas fijas."""
    riesgos = []
    if (m.get("fcf") or 0) <= 0:
        riesgos.append("El flujo de caja libre del último año es negativo o no está disponible.")
    dne = m.get("deuda_neta_ebitda")
    if dne is not None and dne >= 2:
        riesgos.append(f"Deuda neta alta: {dne:.1f} veces el EBITDA.")
    mo = [x for x in m.get("margen_operativo_anual", []) if x is not None]
    if len(mo) >= 3 and mo[0] < mo[-1] - 2:
        riesgos.append(f"El margen operativo bajó de {mo[-1]:.1f}% a {mo[0]:.1f}%.")
    roes = [r for r in m.get("roe_anual", []) if r is not None]
    if len(roes) >= 3 and min(roes) < 0:
        riesgos.append("Tuvo pérdidas en alguno de los últimos años.")
    caida = mercado.get("caida_desde_maximo")
    if caida is not None and caida >= 40:
        riesgos.append(f"Cayó {caida:.0f}% desde su máximo; el mercado puede estar anticipando un deterioro.")
    fpe = mercado.get("forward_pe")
    if fpe is not None and fpe > 35:
        riesgos.append(f"Valuación exigente: P/E adelantado de {fpe:.0f}.")
    sector = (mercado.get("sector") or "").lower()
    if any(s in sector for s in ("cyclical", "cíclico", "energy", "material", "real estate", "industrial")):
        riesgos.append("Sector sensible al ciclo económico.")
    if mercado.get("moneda_financiera") and mercado.get("moneda") and mercado["moneda_financiera"] != mercado["moneda"]:
        riesgos.append(f"Reporta en {mercado['moneda_financiera']} y cotiza en {mercado['moneda']}: hay riesgo cambiario.")
    if not riesgos:
        riesgos.append("Sin señales de alerta en las reglas revisadas; aun así, revisa noticias y resultados recientes.")
    return " ".join(riesgos[:2])


def alerta_voo(historial, u):
    if not historial or len(historial["cierres"]) < 2:
        return {"disponible": False}
    dias = int(u["dias_alerta_voo"])
    cierres = historial["cierres"][-dias:]
    fechas = historial["fechas"][-dias:]
    maximo = max(cierres)
    ultimo = cierres[-1]
    caida = (1 - ultimo / maximo) * 100
    return {
        "disponible": True,
        "fecha": fechas[-1],
        "cierre": ultimo,
        "maximo": maximo,
        "fecha_maximo": fechas[cierres.index(maximo)],
        "caida": caida,
        "umbral": u["alerta_voo"],
        "dias": dias,
        "activa": caida >= u["alerta_voo"],
    }
