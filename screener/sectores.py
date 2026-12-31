"""
Tipo de negocio de cada emisora.

Bancos, aseguradoras, intermediarios financieros con balance propio y
REITs/FIBRAS se excluyen por ahora: el flujo libre, la deuda neta/EBITDA y el
margen bruto no les aplican. Sus métricas propias (ROE, precio/valor en
libros, capitalización; FFO/AFFO) llegan en el Bloque 2.

Se usa la subindustria GICS de las listas de índices y, si no hay, la
industria de Yahoo.
"""
EXCLUIDAS_GICS = {
    "Diversified Banks": "banco",
    "Regional Banks": "banco",
    "Commercial & Residential Mortgage Finance": "intermediario financiero",
    "Investment Banking & Brokerage": "intermediario financiero",
    "Consumer Finance": "intermediario financiero",
    "Life & Health Insurance": "aseguradora",
    "Multi-line Insurance": "aseguradora",
    "Property & Casualty Insurance": "aseguradora",
    "Reinsurance": "aseguradora",
    "Multi-Sector Holdings": "aseguradora",  # Berkshire Hathaway
    "Mortgage REITs": "REIT/FIBRA",
}
# Bancos custodios dentro de «Asset Management & Custody Banks»; el resto son administradoras de activos.
BANCOS_CUSTODIOS = {"BK", "STT", "NTRS"}

EXCLUIDAS_YAHOO = [
    ("Banks", "banco"), ("Insurance", "aseguradora"), ("REIT", "REIT/FIBRA"),
    ("Capital Markets", "intermediario financiero"), ("Credit Services", "intermediario financiero"),
    ("Mortgage Finance", "intermediario financiero"),
]


def clasificar(ticker, subindustria="", sector="", industria_yahoo="", nombre=""):
    """None si se analiza; si no, el tipo excluido (banco, aseguradora, ...)."""
    sub = (subindustria or "").strip()
    if sub in EXCLUIDAS_GICS:
        return EXCLUIDAS_GICS[sub]
    if sub.endswith("REITs") or (sector == "Real Estate" and "REIT" in sub):
        return "REIT/FIBRA"
    if ticker in BANCOS_CUSTODIOS:
        return "banco"
    if "FIBRA" in (nombre or "").upper() or ticker.startswith(("FUNO", "FIBRA")):
        return "REIT/FIBRA"
    if not sub:
        industria = industria_yahoo or ""
        for texto, tipo in EXCLUIDAS_YAHOO:
            if texto.lower() in industria.lower():
                return tipo
    return None
