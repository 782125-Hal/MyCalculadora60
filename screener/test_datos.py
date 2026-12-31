"""
Pruebas de regresión del Bloque 1 con recortes reales de SEC EDGAR y Yahoo
Finance guardados en datos_prueba/ (no usan internet).

Cada caso reproduce un error encontrado en la auditoría del 30/12/2026.
"""
import gzip
import json
from datetime import date
from pathlib import Path
from unittest import mock

from django.test import TestCase
from django.utils import timezone

from . import almacen, analisis, capitalizacion, corrida, fundamentales, sectores
from .defaults import umbrales_por_defecto
from .models import FuenteDatos
from .proveedores import sec, yahoo
from .universo import normalizar_ticker, ticker_bmv

DATOS = Path(__file__).parent / "datos_prueba"
HOY = date(2026, 12, 30)
M = 1e6


def _cargar(nombre):
    with gzip.open(DATOS / f"{nombre}.json.gz", "rt") as fh:
        return json.load(fh)


def _sec(ticker):
    return _cargar(f"sec_{ticker}")


def _yahoo(fuente, ticker):
    datos = _cargar(f"{fuente}_{ticker}")
    return datos["contenido"], datos["consultado"]


class FuentesFalsas:
    """Mismas respuestas que fundamentales.Fuentes, desde los recortes guardados."""

    def __init__(self, ticker, cik=None):
        self.ticker, self.cik = ticker, cik

    def sec(self):
        return (_sec(self.ticker), "2026-12-30") if self.cik else (None, None)

    def yahoo(self):
        try:
            return _yahoo("yahoo_estados", self.ticker)
        except FileNotFoundError:
            return None, None

    def info(self):
        return _yahoo("yahoo_info", self.ticker)[0]


def _historial(precio, dias=60, fin="2026-12-30", volumen=1e6, mismo_precio=False):
    fechas = [f"2026-10-{d:02d}" for d in range(1, 32)] + [f"2026-11-{d:02d}" for d in range(1, 31)]
    fechas = fechas[-(dias - 1):] + [fin]
    cierres = [precio if mismo_precio else precio * (1 + 0.001 * (i % 3)) for i in range(len(fechas))]
    cierres[-1] = precio
    return {"fechas": fechas, "cierres": cierres, "maximos": cierres, "volumenes": [volumen] * len(fechas)}


class SecTests(TestCase):
    def test_ko_deuda_con_vencimientos_y_papel_comercial(self):
        """KO: antes 42,119 (sólo largo plazo no circulante). Ahora + vencimientos + papel comercial."""
        e = sec.estados(_sec("KO"))
        a = e["anios"][0]
        self.assertEqual((e["moneda"], a["fecha"]), ("USD", "2025-12-31"))
        self.assertEqual(a["deuda"], (42_119 + 1_822 + 1_495 + 56) * M)
        self.assertEqual(a["arrendamientos"], 1_722 * M)  # arrendamientos operativos, aparte
        self.assertIn("arrendamientos financieros", e["notas"][0])
        self.assertEqual(a["_origen"]["deuda"][0][6], "0001628280-26-010047")  # número de acceso del 10-K
        # Flujo libre = flujo operativo − inversiones − compensación en acciones.
        self.assertEqual(analisis.flujo_libre(a), (7_408 - 2_112 - 279) * M)
        self.assertEqual(e["ttm"]["fecha"], "2026-10-02")

    def test_pdd_usa_yuanes_y_no_la_traduccion_de_conveniencia(self):
        e = sec.estados(_sec("PDD"))
        a = e["anios"][0]
        self.assertEqual(e["moneda"], "CNY")
        self.assertAlmostEqual(a["utilidad_neta"], 97_843 * M, delta=M)
        self.assertAlmostEqual(a["flujo_operativo"], 106_939 * M, delta=M)
        # Cada dato (o cada parte de la deuda y los arrendamientos) viene en yuanes.
        partes = [o for v in a["_origen"].values() for o in (v if isinstance(v[0], list) else [v]) if len(o) == 7]
        self.assertTrue(partes)
        self.assertEqual({o[1] for o in partes} - {"shares"}, {"CNY"})
        # PDD dejó de etiquetar sus inversiones en la taxonomía estándar: la SEC queda incompleta.
        problemas = fundamentales.revisar(e, HOY, 17)
        self.assertTrue(any("capex" in p for p in problemas))

    def test_tsm_sec_atrasada(self):
        e = sec.estados(_sec("TSM"))
        self.assertEqual((e["forma"], e["moneda"], e["anios"][0]["fecha"]), ("20-F", "TWD", "2024-12-31"))
        self.assertTrue(any("sin cifras" in n for n in e["notas"]))
        self.assertTrue(any("datos viejos" in p for p in fundamentales.revisar(e, HOY, 17)))

    def test_tsm_deuda_ifrs_incluye_bonos(self):
        """TSM 2024: préstamos + bonos (incluidos los que vencen en el año). Yahoo omite estos últimos (−5.3%)."""
        a = sec.estados(_sec("TSM"))["anios"][0]
        self.assertAlmostEqual(a["deuda"], (31_824 + 59_858 + 926_604 + 57_148) * M, delta=2 * M)

    def test_cx_borrowings_ya_incluye_corto_plazo(self):
        a = sec.estados(_sec("CX"))["anios"][0]
        self.assertEqual(a["deuda"], 5_529 * M)

    def test_borrowings_sin_corto_plazo_se_suma(self):
        """FEMSA 2024: Borrowings (144,429) = largo plazo + porción circulante; faltan 3,775 de corto plazo."""
        saldos = {e: {} for e in sec.ETIQUETAS}
        for etiqueta, valor in (("Borrowings", 144_429), ("LongtermBorrowings", 141_482),
                                ("CurrentPortionOfLongtermBorrowings", 2_947), ("ShorttermBorrowings", 3_775)):
            saldos[etiqueta]["2024-12-31"] = (valor, [etiqueta])
        definicion = sec._elegir_definicion_deuda(saldos, "2024-12-31")
        partes = sec.partes_deuda(saldos, definicion, "2024-12-31")
        self.assertEqual(sec._deuda(saldos, partes, "2024-12-31")[0], 148_204)
        # Si un año no tiene una de las partes, su deuda queda sin dato (no se suma cero).
        for etiqueta in ("Borrowings", "LongtermBorrowings", "CurrentPortionOfLongtermBorrowings"):
            saldos[etiqueta]["2023-12-31"] = (1, [etiqueta])
        self.assertEqual(sec._deuda(saldos, partes, "2023-12-31"), (None, None))

    def test_cx_corto_plazo_igual_a_porcion_circulante_no_se_suma_dos_veces(self):
        e = sec.estados(_sec("CX"))
        self.assertNotIn("ShorttermBorrowings", e["definiciones"]["partes_deuda"])

    def test_jpm_sin_definicion_de_deuda_no_es_cero(self):
        """JPM: antes la deuda era sólo préstamos de corto plazo. Ahora no hay definición: sin dato, nunca cero."""
        a = sec.estados(_sec("JPM"))["anios"][0]
        self.assertIsNone(a["deuda"])
        m = analisis.calcular_metricas({"fuente": "SEC EDGAR", "anios": [a] * 5}, None)
        self.assertIsNone(m["deuda_neta"])
        self.assertIsNone(m["deuda_neta_ebitda"])
        self.assertIsNone(m["deuda_capital"])

    def test_mtd_aproxima_utilidad_operativa_y_suma_depreciacion(self):
        e = sec.estados(_sec("MTD"))
        a = e["anios"][0]
        self.assertEqual(a["utilidad_operativa"], a["utilidad_antes_impuestos"] + a["gasto_intereses"])
        self.assertTrue(any("aproxima" in n for n in e["notas"]))
        self.assertTrue(any("por separado" in n for n in e["notas"]))
        self.assertEqual(e["definiciones"]["deuda"], "Deuda total de corto y largo plazo")

    def test_googl_varias_clases_sin_acciones_de_portada(self):
        e = sec.estados(_sec("GOOGL"))
        self.assertEqual(e["anios"][0]["deuda"], 49_085 * M)
        self.assertIsNone(e["acciones"])  # la API omite los datos por clase

    def test_cx_utilidad_de_la_controladora(self):
        a = sec.estados(_sec("CX"))["anios"][0]
        self.assertEqual(a["utilidad_neta"], 939 * M)        # controladora
        self.assertEqual(a["utilidad_consolidada"], 960 * M)  # con minoritarios, aparte


class FuenteUnicaTests(TestCase):
    def test_deck_sin_deuda_confirmado_por_yahoo(self):
        est, cal = fundamentales.obtener_estados(FuentesFalsas("DECK", cik=910521), hoy=HOY)
        self.assertEqual(est["fuente"], "SEC EDGAR")
        self.assertEqual(est["anios"][0]["deuda"], 0.0)
        self.assertIn("Yahoo lo confirma", est["definiciones"]["deuda"])
        self.assertEqual(cal["confianza"], "alta")

    def test_tsm_usa_yahoo_completo_con_confianza_baja(self):
        est, cal = fundamentales.obtener_estados(FuentesFalsas("TSM", cik=1046179), hoy=HOY)
        self.assertEqual((est["fuente"], est["moneda"], est["anios"][0]["fecha"]), ("Yahoo Finance", "TWD", "2025-12-31"))
        self.assertEqual(cal["confianza"], "baja")
        self.assertIn("datos viejos", cal["advertencias"][0])
        # La deuda de Yahoo incluye los bonos (la de «Borrowings» de la SEC no).
        self.assertGreater(est["anios"][0]["deuda"], 900_000 * M)
        # Ningún dato de la serie viene de la SEC.
        self.assertTrue(all(o[4] == "Yahoo" for a in est["anios"] for o in a["_origen"].values()))

    def test_pdd_yahoo_sin_deuda_y_en_yuanes(self):
        est, cal = fundamentales.obtener_estados(FuentesFalsas("PDD", cik=1737806), hoy=HOY)
        self.assertEqual((est["fuente"], est["moneda"]), ("Yahoo Finance", "CNY"))
        self.assertEqual(est["anios"][0]["deuda"], 0.0)
        self.assertEqual(cal["estado"], "advertencia")

    def test_bmv_requiere_confirmacion(self):
        est, cal = fundamentales.obtener_estados(FuentesFalsas("CEMEXCPO.MX"), hoy=HOY)
        self.assertEqual((est["fuente"], est["moneda"]), ("Yahoo Finance", "USD"))
        self.assertTrue(cal["requiere_confirmacion"])
        self.assertTrue(any("compensación en acciones" in a for a in cal["advertencias"]))

    def test_dato_critico_faltante_es_sin_datos(self):
        e = sec.estados(_sec("KO"))
        e["anios"][1]["capex"] = None
        self.assertIn("faltan datos críticos: capex", fundamentales.revisar(e, HOY, 15))

    def test_dato_fuera_de_rango(self):
        e = sec.estados(_sec("KO"))
        e["anios"][0]["utilidad_neta"] = e["anios"][0]["ingresos"] * 5
        self.assertTrue(any("fuera de rango" in p for p in fundamentales.revisar(e, HOY, 15)))

    def test_cierre_de_yahoo_a_fin_de_mes(self):
        """DLB cierra el 25/09; Yahoo fecha el 30/09. La confirmación de deuda cero tolera 10 días."""
        est = {"anios": [{"fecha": "2026-09-25", "deuda": None, "_origen": {}}], "definiciones": {"deuda": None}}
        yahoo_est = {"anios": [{"fecha": "2026-09-30", "deuda": 0.0}]}
        self.assertTrue(fundamentales._confirmar_sin_deuda(est, yahoo_est))
        self.assertEqual(est["anios"][0]["deuda"], 0.0)


class CapitalizacionTests(TestCase):
    def setUp(self):
        self.u = umbrales_por_defecto()

    def test_cemex_estados_en_dolares_precio_en_pesos(self):
        """CEMEX: antes FCF yield 0.30% (FCF en USD entre capitalización en MXN). Ahora ≈ 5.9%."""
        est, _ = fundamentales.obtener_estados(FuentesFalsas("CEMEXCPO.MX"), hoy=HOY)
        info = _yahoo("yahoo_info", "CEMEXCPO.MX")[0]
        fx = 1 / 20.004  # USD por MXN, 30/12/2026
        cap = capitalizacion.calcular("CEMEXCPO.MX", estados=est, info=info,
                                      historiales={"CEMEXCPO.MX": _historial(17.86, fin="2026-12-30")},
                                      info_series={}, fx=fx, fecha_fx="2026-12-30", fecha_referencia="2026-12-30", u=self.u)
        m = analisis.calcular_metricas(est, cap)
        self.assertAlmostEqual(cap["capitalizacion_estados"] / M, 14_429.52 * 17.86 * fx, delta=1)
        self.assertAlmostEqual(m["fcf_yield"], 763 / (14_429.52 * 17.86 * fx) * 100, places=1)
        self.assertGreater(m["fcf_yield"], 5.5)
        self.assertEqual(cap["grupo"], "una sola fuente")

    def test_femsa_series_a_su_precio_y_rango(self):
        """FEMSA: antes FCF yield 2.93% con el marketCap de Yahoo. Ahora 3.5% a 3.9% (series B y BD)."""
        est, _ = fundamentales.obtener_estados(FuentesFalsas("FEMSAUBD.MX"), hoy=HOY)
        info = _yahoo("yahoo_info", "FEMSAUBD.MX")[0]
        info_b = _yahoo("yahoo_info", "FEMSAUB.MX")[0]
        historiales = {"FEMSAUBD.MX": _historial(240.29),
                       "FEMSAUB.MX": _historial(189.0, volumen=0, mismo_precio=True)}
        cap = capitalizacion.calcular("FEMSAUBD.MX", estados=est, info=info, historiales=historiales,
                                      info_series={"FEMSAUB.MX": info_b}, fx=1.0, fecha_fx=None,
                                      fecha_referencia="2026-12-30", u=self.u)
        self.assertEqual(cap["estado"], "advertencia")  # diferencia con Yahoo explicada por las series
        self.assertEqual(cap["grupo"], "más de 5%")
        self.assertIn("cada una a su precio", cap["explicacion"])
        self.assertTrue(any("poco operado" in a for a in cap["avisos"]))
        bajo, alto = cap["rango_estados"]
        fcf = analisis.flujo_libre(est["anios"][0], sin_ajustar=True)  # FEMSA no reporta compensación en acciones
        self.assertAlmostEqual(fcf / alto * 100, 3.51, places=2)
        self.assertAlmostEqual(fcf / bajo * 100, 3.85, places=2)
        self.assertNotAlmostEqual(fcf / (info["marketCap"]) * 100, fcf / bajo * 100, places=1)

    def test_diferencia_de_acciones_sin_explicacion_es_sin_datos(self):
        est = sec.estados(_sec("KO"))
        info = {"impliedSharesOutstanding": est["acciones"]["total"] * 1.08}
        cap = capitalizacion.calcular("KO", estados=est, info=info, historiales={"KO": _historial(94.11)},
                                      info_series={}, fx=1.0, fecha_fx=None, fecha_referencia="2026-12-30", u=self.u)
        self.assertEqual(cap["estado"], "sin_datos")
        info["impliedSharesOutstanding"] = est["acciones"]["total"] * 1.03
        cap = capitalizacion.calcular("KO", estados=est, info=info, historiales={"KO": _historial(94.11)},
                                      info_series={}, fx=1.0, fecha_fx=None, fecha_referencia="2026-12-30", u=self.u)
        self.assertEqual((cap["estado"], cap["grupo"]), ("advertencia", "2% a 5%"))
        self.assertIn(est["acciones"]["fecha"], cap["avisos"][0])  # muestra la fecha de cada fuente

    def test_portada_vieja_no_se_usa(self):
        """FOXA: la única portada en la API era de 2019 (1 acción). Se ignora y se usa Yahoo."""
        est = sec.estados(_sec("KO"))
        est["acciones"] = {"total": 1.0, "fecha": "2019-03-18", "accn": "x", "clases": 1}
        cap = capitalizacion.calcular("KO", estados=est, info={"sharesOutstanding": 4.3e9},
                                      historiales={"KO": _historial(94.11)}, info_series={}, fx=1.0, fecha_fx=None,
                                      fecha_referencia="2026-12-30", u=self.u)
        self.assertEqual((cap["fuente_acciones"], cap["unidades"], cap["grupo"]), ("Yahoo", 4.3e9, "una sola fuente"))
        self.assertIn("2019-03-18", cap["avisos"][0])

    def test_se_compara_contra_la_cifra_de_yahoo_mas_cercana(self):
        est = sec.estados(_sec("KO"))
        total = est["acciones"]["total"]
        info = {"sharesOutstanding": total * 1.001, "impliedSharesOutstanding": total * 1.85}
        cap = capitalizacion.calcular("KO", estados=est, info=info, historiales={"KO": _historial(94.11)},
                                      info_series={}, fx=1.0, fecha_fx=None, fecha_referencia="2026-12-30", u=self.u)
        self.assertEqual(cap["estado"], "ok")
        self.assertLess(cap["diferencia"], 0.2)

    def test_hei_cada_clase_a_su_precio(self):
        """HEICO: clase común y clase A cotizan a precios distintos; cada una a su precio."""
        est = {"fuente": "SEC EDGAR", "acciones": {"total": 139e6, "fecha": "2026-12-01", "accn": "x", "clases": 2},
               "anios": [{"fecha": "2025-10-31"}]}
        info = {"sharesOutstanding": 55e6, "splits": []}
        cap = capitalizacion.calcular("HEI", estados=est, info=info,
                                      historiales={"HEI": _historial(300.0), "HEI-A": _historial(240.0)},
                                      info_series={"HEI-A": {"sharesOutstanding": 84e6}}, fx=1.0, fecha_fx=None,
                                      fecha_referencia="2026-12-30", u=self.u)
        self.assertAlmostEqual(cap["capitalizacion"], 55e6 * 300 + 84e6 * 240)
        self.assertEqual(cap["grupo"], "menos de 2%")  # 55 + 84 = 139 M, igual que la portada

    def test_sin_tipo_de_cambio_es_sin_datos(self):
        est = sec.estados(_sec("KO"))
        cap = capitalizacion.calcular("KO", estados=est, info={}, historiales={"KO": _historial(94.11)},
                                      info_series={}, fx=None, fecha_fx=None, fecha_referencia="2026-12-30", u=self.u)
        self.assertEqual(cap["estado"], "sin_datos")

    def test_precio_viejo(self):
        ep = capitalizacion.estado_precio(_historial(10, fin="2026-12-20"), "2026-12-30")
        self.assertTrue(ep["viejo"])


class CompensacionEnAccionesTests(TestCase):
    def test_sin_sbc_en_ningun_anio_es_sin_ajustar(self):
        est, _ = fundamentales.obtener_estados(FuentesFalsas("CEMEXCPO.MX"), hoy=HOY)
        m = analisis.calcular_metricas(est, None)
        self.assertFalse(m["fcf_ajustado"])
        self.assertIn("sin ajustar", m["fcf_estado"])
        self.assertIsNotNone(m["fcf"])

    def test_sbc_faltante_en_un_anio_no_se_toma_como_cero(self):
        anios = [dict(a) for a in sec.estados(_sec("KO"))["anios"]]
        anios[2]["sbc"] = None
        m = analisis.calcular_metricas({"fuente": "SEC EDGAR", "anios": anios}, None)
        self.assertTrue(m["fcf_ajustado"])
        self.assertIsNone(m["fcf_anual"][2])
        self.assertEqual(m["anios_sin_sbc"], [anios[2]["fecha"]])
        self.assertFalse(m["fcf_todos_positivos"])


class CambiosCorporativosTests(TestCase):
    """Verificado en la SEC: SNDK split 8 por 1 (8-K 0001628280-26-075127, efectivo 20/11/2026);
    KMB completó la compra de Kenvue (8-K 0001104659-26-120990 del 02/11/2026, punto 2.01)."""

    def setUp(self):
        self.u = umbrales_por_defecto()

    def _cambio(self, ticker, info, clasificacion, excepciones=(), estados=None):
        est = estados or sec.estados(_sec(ticker))
        capitalizacion.ajustar_por_splits(est, info.get("splits"))
        return capitalizacion.cambio_corporativo(est, {**info, "_ticker": ticker}, _cargar(f"sec_envios_{ticker}"),
                                                 lambda accn: clasificacion, 5, excepciones)

    def test_sndk_split_ajusta_acciones_y_no_es_error_de_yahoo(self):
        est = sec.estados(_sec("SNDK"))
        info = {"sharesOutstanding": 1_138_314_920, "impliedSharesOutstanding": 1_138_314_920,
                "splits": [["2026-11-20", 8.0]]}
        diluidas_antes = est["anios"][0]["acciones_diluidas"]
        aplicados = capitalizacion.ajustar_por_splits(est, info["splits"])
        self.assertEqual(aplicados, [{"fecha": "2026-11-20", "razon": 8.0}])
        self.assertEqual(est["anios"][0]["acciones_diluidas"], diluidas_antes * 8)
        self.assertIsNone(capitalizacion.cambio_corporativo(
            est, {**info, "_ticker": "SNDK"}, _cargar("sec_envios_SNDK"), lambda a: None, 5))
        cap = capitalizacion.calcular("SNDK", estados=est, info=info, historiales={"SNDK": _historial(100.0)},
                                      info_series={}, fx=1.0, fecha_fx=None, fecha_referencia="2026-12-30", u=self.u,
                                      acciones_diluidas=est["anios"][0]["acciones_diluidas"])
        self.assertAlmostEqual(cap["unidades"], 142_289_365 * 8)
        self.assertEqual(cap["grupo"], "menos de 2%")
        self.assertIn("split 8 por 1", cap["explicacion"])

    def test_split_no_se_aplica_dos_veces_a_cifras_reexpresadas(self):
        """DECK, split 6:1 del 17/09/2024: los 10-K posteriores ya reexpresan las acciones de años anteriores."""
        est = sec.estados(_sec("DECK"))
        antes = {a["fecha"]: (a["acciones_diluidas"], a["_origen"]["acciones_diluidas"][5]) for a in est["anios"]}
        capitalizacion.ajustar_por_splits(est, [["2024-09-17", 6.0]])
        for a in est["anios"]:
            valor, presentado = antes[a["fecha"]]
            self.assertEqual(a["acciones_diluidas"], valor * (6 if presentado < "2024-09-17" else 1))
        # Todas las acciones diluidas quedan en la misma base (~150 M, no ~25 M ni ~900 M).
        self.assertTrue(all(120e6 < a["acciones_diluidas"] < 200e6 for a in est["anios"]))

    def test_sitm_compra_de_renesas_con_acciones_es_sin_datos(self):
        """SITM hoy: 8-K del 01/07/2026 (2.01): Renesas por ~1,500 M USD y 3,558,691 acciones; split 3:1 el 07/12."""
        info = {"sharesOutstanding": 90_629_193, "splits": [["2026-12-07", 3.0]]}
        cambio = self._cambio("SITM", info, {"tipo": "adquisicion", "evidencia": "completed the acquisition"})
        self.assertEqual(cambio["nivel"], "sin_datos")
        self.assertEqual(cambio["accn"], "0001193125-26-291561")
        self.assertIn("emisión de acciones", cambio["motivo"])
        # Con el 8-K real sin clasificar («no determinado») el resultado es el mismo: +14% de acciones.
        cambio = self._cambio("SITM", info, {"tipo": "no determinado", "evidencia": ""})
        self.assertEqual(cambio["nivel"], "sin_datos")

    def test_kmb_sigue_marcada_con_su_10k_de_2026(self):
        """Simulación: sale el 10-K de 2026 (cierre 31/12/2026). Kenvue entró el 02/11/2026: sólo 2 meses
        en los resultados, así que la marca sigue aunque haya portada y 10-K nuevos."""
        est = sec.estados(_sec("KMB"))
        anio_2026 = dict(est["anios"][0], fecha="2026-12-31")
        est["anios"] = [anio_2026] + est["anios"]
        est["ttm"] = None
        est["acciones"] = {"total": 613_675_314, "fecha": "2027-01-29", "accn": "x", "clases": 1}
        cambio = self._cambio("KMB", {"sharesOutstanding": 613_675_314, "splits": []},
                              {"tipo": "adquisicion", "evidencia": "completed its previously announced acquisition of Kenvue"},
                              estados=est)
        self.assertEqual(cambio["nivel"], "sin_datos")
        self.assertIn("2026-11-02", cambio["motivo"])
        # Un año completo después (resultados al 31/12/2027), la marca se quita.
        est["anios"][0] = dict(anio_2026, fecha="2027-12-31", acciones_diluidas=610e6)
        self.assertIsNone(self._cambio("KMB", {"sharesOutstanding": 613_675_314, "splits": []},
                                       {"tipo": "adquisicion", "evidencia": ""}, estados=est))

    def test_venta_o_spinoff_es_sin_datos_aunque_no_cambien_las_acciones(self):
        cambio = self._cambio("KMB", {"sharesOutstanding": 333e6, "splits": []},
                              {"tipo": "venta", "evidencia": "completed the spin-off"})
        self.assertEqual(cambio["nivel"], "sin_datos")
        self.assertIn("venta o spin-off", cambio["motivo"])

    def test_compra_en_efectivo_es_tope_y_se_puede_exceptuar(self):
        cambio = self._cambio("KMB", {"sharesOutstanding": 333e6, "splits": []},
                              {"tipo": "adquisicion", "evidencia": "completed the acquisition for cash"})
        self.assertEqual(cambio["nivel"], "tope")
        self.assertIn("efectivo", cambio["motivo"])
        self.assertIsNone(self._cambio("KMB", {"sharesOutstanding": 333e6, "splits": []},
                                       {"tipo": "adquisicion", "evidencia": ""},
                                       excepciones={"0001104659-26-120990"}))

    def test_clasificar_201(self):
        self.assertEqual(sec.clasificar_201("Item 2.01 Completion of Acquisition or Disposition of Assets. "
                                            "On November 2, 2026, K-C completed its previously announced acquisition "
                                            "of Kenvue Inc. Item 3.03 ...")[0], "adquisicion")
        self.assertEqual(sec.clasificar_201("Item 2.01 ... the Company completed the previously announced "
                                            "separation of its Kimberly unit through a spin-off. Item 9.01")[0], "venta")
        self.assertEqual(sec.clasificar_201("Item 2.01 See Item 1.01. Item 9.01")[0], "no determinado")
        # KMB real: la portada enumera los puntos y el 2.01 remite a la nota introductoria.
        texto = ("Item 2.01 Completion of Acquisition Item 3.03 Material Modification Introductory Note "
                 "On November 2, 2026, Kimberly-Clark Corporation completed its previously announced acquisition of "
                 "Kenvue Inc. pursuant to the Agreement and Plan of Merger. Item 2.01. Completion of Acquisition or "
                 "Disposition of Assets. As discussed in the Introductory Note, which is incorporated into this Item 2.01 "
                 "by reference. Item 3.03 ...")
        self.assertEqual(sec.clasificar_201(texto)[0], "adquisicion")

    def test_emision_anterior_a_la_portada_no_explica_la_diferencia(self):
        """ORA: 8-K 3.02 de marzo (bonos convertibles), portada de noviembre. No es cambio corporativo."""
        est = {"fuente": "SEC EDGAR", "acciones": {"total": 61.5e6, "fecha": "2026-11-01"}, "ttm": None,
               "anios": [{"fecha": "2025-12-31", "acciones_diluidas": 61.0e6}]}
        envios = {"envios": [["2026-03-23", "8-K", "1.01,2.03,3.02", "0001213900-26-032467"]]}
        info = {"sharesOutstanding": 69.1e6, "splits": [], "_ticker": "ORA"}
        self.assertIsNone(capitalizacion.cambio_corporativo(est, info, envios, lambda a: None, 5))
        envios["envios"][0][0] = "2026-11-16"
        self.assertIn("emisión de acciones", capitalizacion.cambio_corporativo(est, info, envios, lambda a: None, 5)["motivo"])

    def test_pcg_portada_incluye_acciones_de_la_subsidiaria(self):
        """10-Q de PG&E (0001004980-26-000055): la portada incluye 477,743,590 acciones de la Utility."""
        est = sec.estados(_sec("PCG"))
        info = {"sharesOutstanding": 2_202_429_703, "splits": []}
        cap = capitalizacion.calcular("PCG", estados=est, info=info, historiales={"PCG": _historial(17.0)},
                                      info_series={}, fx=1.0, fecha_fx=None, fecha_referencia="2026-12-30", u=self.u,
                                      acciones_diluidas=est["anios"][0]["acciones_diluidas"])
        self.assertEqual(cap["estado"], "advertencia")
        self.assertEqual(cap["unidades"], 2_202_429_703)


class CikTests(TestCase):
    def test_xom_usa_el_cik_de_sus_10k_y_revisa_ambos_para_8k(self):
        self.assertEqual(corrida.CIK_REPORTES["XOM"], 34088)
        f = fundamentales.Fuentes("XOM", 34088, [], ciks_envios=[34088, 2115436])
        with mock.patch("screener.fundamentales.almacen.obtener",
                        side_effect=lambda fuente, clave, **k: ({"envios": [["2026-01-02", "8-K", "8.01", clave]]}, None)):
            self.assertEqual(sorted(e[3] for e in f.envios()["envios"]), ["2115436", "34088"])


class RoicTests(TestCase):
    def test_roic_resta_solo_el_efectivo_excedente_y_promedia(self):
        anios = [{"ingresos": 1000, "utilidad_operativa": 200, "capital": 500, "deuda": 100, "efectivo": 120,
                  "impuestos": 25, "utilidad_antes_impuestos": 100} for _ in range(4)]
        # excedente = 120 − 2% × 1000 = 100 → capital invertido = 500 + 100 − 100 = 500; tasa 25%.
        self.assertAlmostEqual(analisis.roic_promedio(anios), 200 * 0.75 / 500 * 100)
        self.assertIsNone(analisis.roic_promedio(anios[:2]))  # menos de 3 años

    def test_deck_roic_ya_no_resta_todo_el_efectivo(self):
        a = sec.estados(_sec("DECK"))["anios"][0]
        a["deuda"] = 0.0
        excedente = a["efectivo"] - 0.02 * a["ingresos"]
        self.assertAlmostEqual(analisis.capital_invertido(a), a["capital"] - excedente)


class UniversoTests(TestCase):
    def test_tickers_bmv(self):
        self.assertEqual(ticker_bmv("CEMEX CPO"), "CEMEXCPO.MX")
        self.assertEqual(normalizar_ticker("cemexcpo.mx"), "CEMEXCPO.MX")
        self.assertEqual(normalizar_ticker("BRK.B"), "BRK-B")

    def test_duplicados_se_queda_la_mas_operada(self):
        hist = {"GOOG": _historial(280, volumen=1e6), "GOOGL": _historial(282, volumen=3e6),
                "CX": _historial(8.86, volumen=1e5), "CEMEXCPO.MX": _historial(17.86, volumen=5e7)}
        class FxFalso:
            def obtener(self, desde, hacia):
                return ({"USD": 1.0, "MXN": 1 / 20.004}[desde], "2026-12-30")
        descartes = corrida._duplicados(list(hist), hist, {"GOOG": 1652044, "GOOGL": 1652044, "CX": 1076378}, FxFalso())
        self.assertEqual(descartes, {"GOOG": "GOOGL", "CX": "CEMEXCPO.MX"})

    def test_sectores_excluidos(self):
        self.assertEqual(sectores.clasificar("JPM", "Diversified Banks"), "banco")
        self.assertEqual(sectores.clasificar("IBKR", "Investment Banking & Brokerage"), "intermediario financiero")
        self.assertEqual(sectores.clasificar("PSA", "Self-Storage REITs", "Real Estate"), "REIT/FIBRA")
        self.assertEqual(sectores.clasificar("FUNO11.MX", "", "", "REIT - Diversified"), "REIT/FIBRA")
        self.assertEqual(sectores.clasificar("BK", "Asset Management & Custody Banks"), "banco")
        self.assertIsNone(sectores.clasificar("BLK", "Asset Management & Custody Banks"))
        self.assertIsNone(sectores.clasificar("KO", "Soft Drinks & Non-alcoholic Beverages"))


class YahooTests(TestCase):
    def test_ingresos_como_operating_revenue(self):
        """CNX, NVR y PCAR no traen «Total Revenue» en Yahoo, sólo «Operating Revenue»."""
        recorte = {"moneda": "USD", "anual": {
            "resultados": {"Operating Revenue": {"2025-12-31": 100.0}},
            "flujo": {"Operating Cash Flow": {"2025-12-31": 20.0}}, "balance": {}}, "trimestral": {}}
        self.assertIsNone(yahoo.validar_estados(recorte))
        self.assertEqual(yahoo.estados(recorte, "2026-12-30")["anios"][0]["ingresos"], 100.0)

    def test_deuda_con_una_fila_faltante_no_es_cero(self):
        balance = {"Long Term Debt": {"2025-12-31": 50.0, "2024-12-31": 40.0}, "Current Debt": {"2025-12-31": 5.0}}
        modo = yahoo.modo_deuda(balance, "2025-12-31")
        self.assertEqual(yahoo._deuda(balance, "2025-12-31", modo)[0], 55.0)
        self.assertIsNone(yahoo._deuda(balance, "2024-12-31", modo)[0])


class AlmacenTests(TestCase):
    def _obtener(self, descargar, validar=lambda c: None):
        return almacen.obtener("prueba", "X", descargar=descargar, validar=validar, max_horas=0)

    def test_falla_del_proveedor_usa_la_copia_anterior_con_su_fecha(self):
        self._obtener(lambda: {"v": 1})
        contenido, aviso = self._obtener(lambda: (_ for _ in ()).throw(RuntimeError("429 Too Many Requests")))
        self.assertEqual(contenido, {"v": 1})
        self.assertIn("429", aviso)
        self.assertIn(timezone.localtime().strftime("%d/%m/%Y"), aviso)

    def test_respuesta_vacia_no_sobrescribe(self):
        self._obtener(lambda: {"v": 1})
        contenido, aviso = self._obtener(lambda: {}, validar=lambda c: None if c else "llegó vacía")
        self.assertEqual(contenido, {"v": 1})
        self.assertEqual(FuenteDatos.objects.get(fuente="prueba").contenido, {"v": 1})
        self.assertIn("llegó vacía", aviso)

    def test_sin_copia_anterior(self):
        contenido, aviso = self._obtener(lambda: (_ for _ in ()).throw(RuntimeError("sin red")))
        self.assertIsNone(contenido)
        self.assertIn("No hay copia anterior", aviso)

    def test_recorte_guarda_procedencia(self):
        facts = {"cik": 1, "entityName": "X", "facts": {"us-gaap": {"NetIncomeLoss": {"units": {"USD": [
            {"start": "2025-01-01", "end": "2025-12-31", "val": 5, "form": "10-K", "fp": "FY",
             "filed": "2026-02-01", "accn": "0001-26-1"}]}},
            "EtiquetaQueNoSeUsa": {"units": {"USD": [{"end": "2025-12-31", "val": 1, "form": "10-K"}]}}}}}
        r = sec.recortar(facts)
        self.assertEqual(r["hechos"], {"NetIncomeLoss": {"USD": [["2025-01-01", "2025-12-31", 5, "10-K", "FY", "2026-02-01", "0001-26-1"]]}})
        self.assertIsNone(sec.validar(r))
        self.assertEqual(sec.validar(sec.recortar({"facts": {}})), "llegó vacía")
