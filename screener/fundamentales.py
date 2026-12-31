"""
Estados financieros de cada emisora, de una sola fuente.

Orden: SEC EDGAR si está completa y al día; si no, Yahoo Finance completo y
al día, con confianza baja y la razón a la vista. Nunca se mezclan fuentes en
una serie: si la SEC falla en un año, toda la serie sale de Yahoo.

Única excepción, documentada: cuando la SEC no reporta ninguna etiqueta de
deuda, Yahoo sólo puede confirmar que la deuda es cero (su deuda total es
sólo arrendamientos). Si no lo confirma, la deuda queda «sin datos».

Resultado de `obtener_estados`: (estados | None, calidad) con
calidad = {"estado": "completo" | "advertencia" | "sin_datos",
           "causas": [...], "advertencias": [...], "confianza": "alta" | "baja",
           "requiere_confirmacion": bool}
"""
import logging
from datetime import date

import yfinance as yf

from . import almacen
from .proveedores import sec, yahoo
from .red import con_reintentos

logger = logging.getLogger("screener")

# Sin estos datos en los últimos tres años, la emisora queda «sin datos».
CRITICOS = ("ingresos", "utilidad_operativa", "utilidad_neta", "capital", "flujo_operativo", "capex",
            "efectivo", "deuda")
ANIOS_MINIMOS = 3
# Antigüedad máxima del último cierre anual, en meses.
MESES_MAXIMOS = {"10-K": 15, "20-F": 17, "40-F": 17}
MESES_MAXIMOS_EXTRANJERA = 17

HORAS_SEC = 24 * 6
HORAS_YAHOO_ESTADOS = 24 * 6
HORAS_YAHOO_INFO = 20


def _meses(desde, hasta):
    d, h = date.fromisoformat(desde), hasta
    return (h.year - d.year) * 12 + (h.month - d.month) - (1 if h.day < d.day else 0)


def revisar(estados, hoy, limite_meses):
    """Lista de problemas que impiden usar estos estados (vacía si sirven)."""
    if not estados:
        return ["sin estados financieros anuales"]
    problemas = []
    anios = estados["anios"]
    if len(anios) < ANIOS_MINIMOS:
        problemas.append(f"sólo {len(anios)} años de historia (mínimo {ANIOS_MINIMOS})")
    meses = _meses(anios[0]["fecha"], hoy)
    if meses > limite_meses:
        problemas.append(f"datos viejos: último cierre anual {anios[0]['fecha']} ({meses} meses; máximo {limite_meses})")
    faltan = sorted({c for a in anios[:ANIOS_MINIMOS] for c in CRITICOS if a.get(c) is None})
    if faltan:
        problemas.append("faltan datos críticos: " + ", ".join(faltan))
    for a in anios[:ANIOS_MINIMOS]:
        ingresos = a.get("ingresos")
        if ingresos is not None and ingresos <= 0:
            problemas.append(f"ingresos no positivos en {a['fecha']}")
            continue
        for campo in ("utilidad_neta", "utilidad_operativa", "flujo_operativo"):
            if ingresos and a.get(campo) is not None and abs(a[campo]) > 3 * ingresos:
                problemas.append(f"{campo} fuera de rango en {a['fecha']} (más de 3 veces los ingresos)")
    return problemas


def advertencias_de(estados):
    adv = []
    ultimo = estados["anios"][0]
    sin_sbc = [a["fecha"] for a in estados["anios"][:5] if a.get("sbc") is None]
    if len(sin_sbc) == len(estados["anios"][:5]):
        adv.append("Sin compensación en acciones reportada: flujo libre «sin ajustar».")
    elif sin_sbc:
        adv.append("Sin compensación en acciones en " + ", ".join(sin_sbc) + ": esos años quedan fuera del flujo libre.")
    if ultimo.get("utilidad_bruta") is None:
        adv.append("Sin utilidad bruta reportada.")
    if ultimo.get("arrendamientos") is None:
        adv.append("Sin arrendamientos reportados.")
    adv += estados.get("notas", [])
    return adv


def _confirmar_sin_deuda(estados, estados_yahoo):
    """Pone deuda 0 en los años sin etiquetas de deuda si Yahoo confirma que es cero. ¿Cambió algo?"""
    if not estados_yahoo:
        return False
    # Yahoo fecha el cierre a fin de mes (DLB cierra el último viernes de septiembre).
    ceros = [date.fromisoformat(a["fecha"]) for a in estados_yahoo["anios"] if a.get("deuda") == 0]
    cambio = False
    for anio in estados["anios"]:
        fin = date.fromisoformat(anio["fecha"])
        if anio.get("deuda") is None and any(abs((fin - c).days) <= 10 for c in ceros):
            anio["deuda"] = 0.0
            anio["_origen"]["deuda"] = ["sin etiquetas de deuda en la SEC; Yahoo confirma cero", None, None,
                                         anio["fecha"], "Yahoo", None, None]
            cambio = True
    if cambio:
        estados["definiciones"]["deuda"] = "Sin deuda financiera (la SEC no reporta deuda; Yahoo lo confirma)"
    return cambio


class Fuentes:
    """Descarga perezosa y con caché de las fuentes de una emisora. Junta los avisos."""

    def __init__(self, ticker, cik, avisos, ciks_envios=None):
        self.ticker, self.cik, self.avisos = ticker, cik, avisos
        self.ciks_envios = ciks_envios or ([cik] if cik else [])
        self._yf = None
        self._cache = {}

    def _ticker_yf(self):
        if self._yf is None:
            self._yf = yf.Ticker(self.ticker)
        return self._yf

    def _obtener(self, fuente, clave, descargar, validar, horas, version):
        if fuente not in self._cache:
            contenido, aviso = almacen.obtener(fuente, clave, descargar=descargar, validar=validar,
                                               max_horas=horas, version=version)
            if aviso:
                self.avisos.append(aviso)
            consultado = almacen.fecha_consulta(fuente, clave)
            self._cache[fuente] = (contenido, consultado)
        return self._cache[fuente]

    def sec(self):
        if not self.cik:
            return None, None
        return self._obtener("sec", str(self.cik), lambda: sec.descargar(self.cik), sec.validar, HORAS_SEC, sec.VERSION)

    def info(self):
        return self._obtener("yahoo_info", self.ticker,
                             lambda: con_reintentos(lambda: yahoo.descargar_info(self._ticker_yf()), intentos=2),
                             yahoo.validar_info, HORAS_YAHOO_INFO, yahoo.VERSION_INFO)[0]

    def ocho_k(self, accn):
        """Clasificación del punto 2.01 de un 8-K (no cambia: se guarda un año)."""
        if not self.cik:
            return None
        contenido, aviso = almacen.obtener("sec_8k", accn, descargar=lambda: sec.descargar_8k(self.cik, accn),
                                           validar=sec.validar_8k, max_horas=24 * 365, version=sec.VERSION_8K)
        if aviso:
            self.avisos.append(aviso)
        return contenido

    def envios(self):
        """8-K de todos los CIK de la emisora (por ejemplo, el de sus 10-K y uno nuevo)."""
        juntos = []
        for cik in self.ciks_envios:
            contenido, aviso = almacen.obtener("sec_envios", str(cik), descargar=lambda c=cik: sec.descargar_envios(c),
                                               validar=sec.validar_envios, max_horas=HORAS_YAHOO_INFO,
                                               version=sec.VERSION_ENVIOS)
            if aviso:
                self.avisos.append(aviso)
            juntos += (contenido or {}).get("envios", [])
        return {"envios": juntos} if self.ciks_envios else None

    def yahoo(self):
        def descargar():
            info = self.info() or {}
            # Sin moneda de los estados no se descarga: no se supone la de cotización.
            moneda = info.get("financialCurrency")
            if not moneda:
                raise RuntimeError("Yahoo no indica la moneda de los estados financieros")
            return con_reintentos(lambda: yahoo.descargar_estados(self._ticker_yf(), moneda), intentos=2)
        return self._obtener("yahoo_estados", self.ticker, descargar, yahoo.validar_estados,
                             HORAS_YAHOO_ESTADOS, yahoo.VERSION)  # noqa: E501


def obtener_estados(fuentes, hoy=None):
    hoy = hoy or date.today()
    recorte_sec, _ = fuentes.sec()
    est_sec = sec.estados(recorte_sec) if recorte_sec else None
    forma = est_sec["forma"] if est_sec else None
    if not forma and recorte_sec:
        ultimo = sec.ultimo_anual(recorte_sec.get("hechos") or {}, con_cifras=False)
        forma = ultimo[2].split("/")[0] if ultimo else None
    if not forma:
        forma = "20-F" if fuentes.ticker.endswith(".MX") else "10-K"
    limite = MESES_MAXIMOS.get(forma, MESES_MAXIMOS_EXTRANJERA)

    est_yahoo = None
    if est_sec and any(a.get("deuda") is None for a in est_sec["anios"][:ANIOS_MINIMOS]) \
            and est_sec["definiciones"]["deuda"] is None:
        recorte_y, consultado_y = fuentes.yahoo()
        est_yahoo = yahoo.estados(recorte_y, consultado_y) if recorte_y else None
        _confirmar_sin_deuda(est_sec, est_yahoo)

    problemas_sec = revisar(est_sec, hoy, limite) if fuentes.cik else ["sin registro en la SEC"]
    if est_sec and not problemas_sec:
        adv = advertencias_de(est_sec)
        return est_sec, {"estado": "advertencia" if adv else "completo", "causas": [], "advertencias": adv,
                         "confianza": "alta", "requiere_confirmacion": False}

    if est_yahoo is None:
        recorte_y, consultado_y = fuentes.yahoo()
        est_yahoo = yahoo.estados(recorte_y, consultado_y) if recorte_y else None
    problemas_yahoo = revisar(est_yahoo, hoy, limite)
    if est_yahoo and not problemas_yahoo:
        motivo = "; ".join(problemas_sec)
        adv = [f"Se usó Yahoo Finance (confianza baja). SEC: {motivo}."] + advertencias_de(est_yahoo)
        if est_sec:
            adv += [n for n in est_sec.get("notas", []) if "sin cifras" in n]
        return est_yahoo, {"estado": "advertencia", "causas": [], "advertencias": adv, "confianza": "baja",
                           "requiere_confirmacion": fuentes.ticker.endswith(".MX")}

    causas = [f"SEC: {p}" for p in problemas_sec] + [f"Yahoo: {p}" for p in problemas_yahoo]
    return None, {"estado": "sin_datos", "causas": causas, "advertencias": [], "confianza": None,
                  "requiere_confirmacion": False}
