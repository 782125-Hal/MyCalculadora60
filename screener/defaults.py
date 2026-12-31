"""
Valores por defecto del screener.

Cada umbral tiene una etiqueta en español y una ayuda; la página de ajustes
los muestra a partir de esta lista, así que agregar un umbral aquí basta para
que aparezca en pantalla.
"""

# (clave, etiqueta, ayuda, valor, tipo)
UMBRALES = [
    ("roe_minimo", "ROE mínimo (%)",
     "Rendimiento sobre capital. Debe cumplirse en cada uno de los años revisados.", 15.0, "pct"),
    ("anios_roe", "Años de ROE sostenido",
     "Cuántos ejercicios anuales seguidos deben cumplir el ROE mínimo.", 5, "entero"),
    ("roic_minimo", "ROIC mínimo (%)",
     "Rendimiento sobre el capital invertido del último ejercicio.", 12.0, "pct"),
    ("deuda_neta_ebitda_max", "Deuda neta / EBITDA máxima (veces)",
     "Pasa si cumple esta razón O la de deuda/capital.", 2.0, "veces"),
    ("deuda_capital_max", "Deuda / capital máxima (veces)",
     "Alternativa a la razón de deuda neta / EBITDA.", 0.5, "veces"),
    ("fcf_yield_minimo", "Rendimiento de flujo libre mínimo (%)",
     "Flujo de caja libre del último año entre el valor de mercado.", 5.0, "pct"),
    ("descuento_minimo_maximo", "Caída mínima desde el máximo de 52 semanas (%)",
     "El precio debe estar al menos este porcentaje abajo de su máximo anual.", 15.0, "pct"),
    ("margen_bruto_minimo", "Margen bruto mínimo (%)",
     "Promedio de 5 años. Se usa como señal de ventaja competitiva.", 40.0, "pct"),
    ("variacion_margen_bruto_max", "Variación máxima del margen bruto (puntos)",
     "Diferencia máxima entre el mejor y el peor margen bruto de 5 años.", 10.0, "pct"),
    ("tolerancia_margen_operativo", "Caída tolerada del margen operativo (puntos)",
     "El margen operativo pasa si no cae más que esto entre el primer y el último año.", 1.0, "pct"),
    ("crecimiento_fcf_minimo", "Crecimiento mínimo del flujo libre (%)",
     "Crecimiento anual compuesto del flujo libre en 5 años.", 0.0, "pct"),
    ("anios_retorno_minimos", "Años mínimos con recompras o dividendos",
     "De los últimos 5 ejercicios, cuántos deben tener recompras o dividendos pagados.", 4, "entero"),
    ("margen_seguridad", "Margen de seguridad (%)",
     "El precio de entrada sugerido es el valor intrínseco menos este porcentaje.", 25.0, "pct"),
    ("tasa_descuento", "Tasa de descuento del DCF (%)",
     "Rendimiento anual que se le exige al flujo de caja.", 10.0, "pct"),
    ("crecimiento_terminal", "Crecimiento perpetuo del DCF (%)",
     "Crecimiento supuesto después del año 10.", 2.5, "pct"),
    ("crecimiento_fcf_maximo_dcf", "Crecimiento máximo usado en el DCF (%)",
     "Tope al crecimiento proyectado, aunque la historia muestre más.", 12.0, "pct"),
    ("multiplo_fcf_normalizado", "Múltiplo del flujo libre normalizado (veces)",
     "Segunda valuación: flujo libre promedio por acción multiplicado por este número.", 20.0, "veces"),
    ("alerta_voo", "Alerta de caída de VOO (%)",
     "Avisa si VOO cierra este porcentaje abajo de su cierre más alto de los últimos días.", 5.0, "pct"),
    ("dias_alerta_voo", "Días bursátiles para la alerta de VOO",
     "Ventana de cierres que se compara.", 7, "entero"),
    ("acciones_diferencia_advertencia", "Diferencia de acciones para advertencia (%)",
     "Diferencia entre las acciones propias (SEC o suma de series) y las de Yahoo a partir de la cual se advierte.", 2.0, "pct"),
    ("acciones_diferencia_sin_datos", "Diferencia de acciones para «sin datos» (%)",
     "Arriba de esta diferencia, sin explicación (ADR o varias series), la emisora queda sin datos.", 5.0, "pct"),
    ("capitalizacion_minima_usd", "Capitalización mínima (millones de USD)",
     "Emisoras más chicas se excluyen. 1,000 M deja dentro a las medianas y a la mayoría de las pequeñas líquidas.", 1000.0, "veces"),
    ("liquidez_minima_usd", "Liquidez mínima en EE. UU. (millones de USD diarios)",
     "Promedio operado de los últimos 60 días. Permite entrar y salir sin mover el precio.", 10.0, "veces"),
    ("liquidez_minima_mxn", "Liquidez mínima en la BMV (millones de MXN diarios)",
     "Promedio operado de los últimos 60 días. La BMV opera mucho menos que EE. UU.", 20.0, "veces"),
    ("tamano_ranking", "Acciones en el ranking diario",
     "Cuántas acciones muestra el top (entre 10 y 15).", 15, "entero"),
]

UMBRALES_POR_CLAVE = {u[0]: u for u in UMBRALES}


def umbrales_por_defecto():
    return {clave: valor for clave, _, _, valor, _ in UMBRALES}


# Lista de seguimiento inicial: (ticker, entrada mínima, entrada máxima, nota)
WATCHLIST_INICIAL = [
    ("DECK", 87, 87, "Precio de entrada $87"),
    ("FDS", None, None, ""),
    ("ZTS", None, None, ""),
    ("ROL", 28, 30, "Precio de entrada $28 a $30"),
    ("PANW", None, None, ""),
    ("TSM", None, None, ""),
    ("BKNG", None, None, ""),
    ("MELI", None, None, ""),
    ("GOOG", None, None, ""),
    ("ADBE", None, None, ""),
    ("MSFT", None, None, ""),
    ("UNH", None, None, ""),
]

# Fuente de cada métrica, para mostrarla en la sección.
FUENTES_METRICAS = [
    ("Precio, volumen, máximo de 52 semanas, historial de cierres y tipos de cambio", "Yahoo Finance (yfinance)"),
    ("P/E adelantado (forward P/E)", "Yahoo Finance (yfinance)"),
    ("Sector", "Lista del índice (Wikipedia) o Yahoo Finance"),
    ("Estados financieros: utilidad, capital, deuda, arrendamientos, efectivo, flujo operativo, inversiones, compensación en acciones, márgenes, recompras y dividendos",
     "SEC EDGAR (companyfacts: 10-K, 10-Q, 20-F y 40-F), una sola fuente por emisora"),
    ("Estados financieros cuando la SEC no está completa o al día (BMV, algunos 20-F)",
     "Yahoo Finance (yfinance), con confianza baja"),
    ("Acciones en circulación", "Portada del último reporte a la SEC; si no hay, Yahoo Finance (suma de series en la BMV)"),
    ("Listas S&P 500, Nasdaq 100, S&P 400 e IPC", "Wikipedia, se guarda la última lista válida 7 días"),
    ("Valor intrínseco, precio de entrada, puntaje y riesgo", "Cálculo propio de MyC60 (ver Metodología)"),
]
