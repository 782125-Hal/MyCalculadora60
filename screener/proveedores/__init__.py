"""
Proveedores de datos del screener.

Cada proveedor descarga, recorta y convierte sus datos a una misma forma
("estados"), para que el resto del screener no dependa de la fuente:

    {
        "fuente": "SEC EDGAR" | "Yahoo Finance",
        "forma": "10-K" | "20-F" | "40-F" | "Yahoo",
        "moneda": "USD",                       # moneda en que reporta la empresa
        "anios": [ {"fecha", "inicio", <concepto>: valor, ..., "_origen": {...}} ],  # más reciente primero
        "ttm": {"fecha", <concepto>: valor, "_origen": {...}} | None,
        "acciones": {"total", "fecha", "fuente"} | None,
        "definiciones": {"deuda": "...", ...},
        "notas": ["..."],
    }

`_origen[concepto]` = [etiqueta, unidad, inicio, fin, formulario, fecha de presentación, número de acceso].
"""

# Conceptos que todo proveedor intenta entregar por año.
CONCEPTOS = (
    "ingresos", "utilidad_bruta", "utilidad_operativa", "utilidad_neta", "utilidad_consolidada",
    "impuestos", "utilidad_antes_impuestos", "gasto_intereses",
    "flujo_operativo", "capex", "depreciacion", "sbc", "recompras", "dividendos", "acciones_diluidas",
    "capital", "efectivo", "deuda", "arrendamientos",
)
