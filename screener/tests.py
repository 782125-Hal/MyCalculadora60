from datetime import date, datetime, timezone
from unittest import mock

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from . import analisis, corrida
from .calendario import es_dia_habil, feriados_nyse, toca_correr
from .defaults import umbrales_por_defecto
from .fundamentales import _serie_sec
from .models import AccionSeguimiento, ConfiguracionScreener, CorridaScreener


def _anios(n=5, **cambios):
    base = {
        "ingresos": 1000, "utilidad_bruta": 550, "utilidad_operativa": 250, "utilidad_neta": 200,
        "capital": 800, "deuda_total": 100, "efectivo": 150, "flujo_operativo": 260, "capex": 40,
        "fcf": 300, "ebitda": 300, "recompras": 50, "dividendos": 0, "impuestos": 50,
        "utilidad_antes_impuestos": 240,
    }
    base.update(cambios)
    anios = []
    for i in range(n):
        a = dict(base)
        a["fecha"] = f"{2025 - i}-12-31"
        a["fcf"] = base["fcf"] - i * 10
        anios.append(a)
    return anios


class CalendarioTests(TestCase):
    def test_feriados_2026(self):
        f = feriados_nyse(2026)
        for dia in (date(2026, 1, 1), date(2026, 1, 19), date(2026, 4, 3), date(2026, 6, 19),
                    date(2026, 7, 3), date(2026, 11, 26), date(2026, 12, 25)):
            self.assertIn(dia, f)
        self.assertFalse(es_dia_habil(date(2026, 11, 26)))
        self.assertTrue(es_dia_habil(date(2026, 12, 29)))

    def test_horario_respeta_el_horario_de_verano(self):
        # Invierno (UTC−8): 21:30 UTC = 1:30 pm en Tijuana.
        self.assertTrue(toca_correr(datetime(2026, 12, 29, 21, 30, tzinfo=timezone.utc))[0])
        self.assertFalse(toca_correr(datetime(2026, 12, 29, 20, 30, tzinfo=timezone.utc))[0])
        # Verano (UTC−7): 20:30 UTC = 1:30 pm en Tijuana.
        self.assertTrue(toca_correr(datetime(2026, 7, 7, 20, 30, tzinfo=timezone.utc))[0])
        self.assertFalse(toca_correr(datetime(2026, 7, 7, 21, 30, tzinfo=timezone.utc))[0])
        # Feriado.
        self.assertFalse(toca_correr(datetime(2026, 11, 26, 21, 30, tzinfo=timezone.utc))[0])


class AnalisisTests(TestCase):
    def setUp(self):
        self.u = umbrales_por_defecto()

    def test_empresa_de_calidad_pasa_los_filtros(self):
        fund = {"fuente": "prueba", "anios": _anios()}
        m = analisis.calcular_metricas(fund, precio=50, acciones=100)
        mercado = {"precio": 50, "caida_desde_maximo": 25, "forward_pe": 12, "sector": "Tech"}
        filtros = analisis.evaluar_filtros(m, mercado, self.u, {"Tech": {"forward_pe": 20, "p_fcf": 30}})
        fallas = [f["clave"] for f in filtros if not f["pasa"]]
        self.assertEqual(fallas, [])
        v = analisis.valuar(m, self.u)
        self.assertGreater(v["valor_intrinseco"], 0)
        self.assertAlmostEqual(v["precio_entrada"], v["valor_intrinseco"] * 0.75)

    def test_roe_bajo_un_solo_anio_no_pasa(self):
        anios = _anios()
        anios[3]["utilidad_neta"] = 50  # ROE 6%
        m = analisis.calcular_metricas({"fuente": "p", "anios": anios}, 50, 100)
        filtros = analisis.evaluar_filtros(m, {"sector": ""}, self.u, {})
        self.assertFalse(next(f for f in filtros if f["clave"] == "roe")["pasa"])

    def test_sin_flujo_positivo_no_hay_valuacion(self):
        anios = _anios(fcf=-10, flujo_operativo=10)
        m = analisis.calcular_metricas({"fuente": "p", "anios": anios}, 50, 100)
        self.assertIsNone(analisis.valuar(m, self.u)["valor_intrinseco"])
        self.assertIn("negativo", analisis.riesgo_principal(m, {}))

    def test_alerta_voo(self):
        hist = {"fechas": [f"d{i}" for i in range(7)], "cierres": [100, 101, 102, 100, 99, 98, 96]}
        alerta = analisis.alerta_voo(hist, self.u)
        self.assertTrue(alerta["activa"])
        hist["cierres"][-1] = 99
        self.assertFalse(analisis.alerta_voo(hist, self.u)["activa"])

    def test_serie_sec_toma_el_reporte_mas_reciente(self):
        facts = {"facts": {"us-gaap": {"NetIncomeLoss": {"units": {"USD": [
            {"start": "2024-01-01", "end": "2024-12-31", "val": 10, "form": "10-K", "fp": "FY", "filed": "2025-02-01"},
            {"start": "2024-01-01", "end": "2024-12-31", "val": 12, "form": "10-K/A", "fp": "FY", "filed": "2025-06-01"},
            {"start": "2024-10-01", "end": "2024-12-31", "val": 3, "form": "10-K", "fp": "FY", "filed": "2025-02-01"},
        ]}}}}}
        self.assertEqual(_serie_sec(facts, ["NetIncomeLoss"], False), {"2024-12-31": 12, "_unidad": "USD"})

    def test_serie_sec_combina_etiquetas_de_distintos_anios(self):
        facts = {"facts": {"us-gaap": {
            "NetIncomeLoss": {"units": {"USD": [
                {"start": "2014-01-01", "end": "2014-12-31", "val": 5, "form": "10-K", "fp": "FY", "filed": "2015-02-01"}]}},
            "ProfitLoss": {"units": {"USD": [
                {"start": "2024-01-01", "end": "2024-12-31", "val": 9, "form": "10-K", "fp": "FY", "filed": "2025-02-01"}]}},
        }}}
        serie = _serie_sec(facts, ["NetIncomeLoss", "ProfitLoss"], False)
        self.assertEqual(serie["2024-12-31"], 9)
        self.assertEqual(serie["2014-12-31"], 5)


def _falso_analisis(ticker, base, historial, u, mapa, con_historia):
    fund = {"fuente": "prueba", "anios": _anios(), "acciones": 100}
    m = analisis.calcular_metricas(fund, 50, 100)
    datos = {**{"precio": 50, "fecha_precio": "2026-12-29", "maximo_52s": 70, "caida_desde_maximo": 28.6},
             "forward_pe": 12, "sector": base.get("sector") or "Tech", "nombre": ticker, "moneda": "USD"}
    return m, datos


class CorridaTests(TestCase):
    def _historiales(self, tickers):
        return {t: {"fechas": ["2026-12-29"], "cierres": [50.0], "maximos": [70.0]} for t in tickers}

    @mock.patch("screener.corrida.precios.cierres_mensuales", return_value={})
    @mock.patch("screener.corrida.fundamentales.mapa_cik", return_value={})
    @mock.patch("screener.corrida.cargar_universo")
    @mock.patch("screener.corrida.precios.descargar_historial")
    @mock.patch("screener.corrida._analizar_ticker", side_effect=_falso_analisis)
    def test_corrida_completa_sin_correo(self, *_):
        universo = {f"T{i}": {"ticker": f"T{i}", "nombre": f"T{i}", "sector": "Tech"} for i in range(20)}
        corrida.cargar_universo.return_value = (universo, [])
        corrida.precios.descargar_historial.side_effect = lambda ts: self._historiales(ts)
        c = corrida.ejecutar_corrida(enviar=False)
        self.assertEqual(c.estado, CorridaScreener.ESTADO_OK, c.error)
        # Todas son iguales y ninguna pasa el filtro de valuación: el ranking queda vacío.
        self.assertEqual(c.resultado["ranking"], [])
        self.assertEqual(len(c.resultado["seguimiento"]), 12)
        deck = next(f for f in c.resultado["seguimiento"] if f["ticker"] == "DECK")
        self.assertTrue(deck["en_entrada"])  # precio 50 ≤ 87

    @mock.patch("screener.corrida.analisis.evaluar_filtros",
                side_effect=lambda m, datos, u, med: [{"clave": "x", "nombre": "x", "valor": 1, "detalle": "",
                                                       "pasa": datos["nombre"] in ("T3", "T7")}])
    @mock.patch("screener.corrida.precios.cierres_mensuales", return_value={})
    @mock.patch("screener.corrida.fundamentales.mapa_cik", return_value={})
    @mock.patch("screener.corrida.cargar_universo")
    @mock.patch("screener.corrida.precios.descargar_historial")
    @mock.patch("screener.corrida._analizar_ticker", side_effect=_falso_analisis)
    def test_ranking_no_se_rellena(self, *_):
        universo = {f"T{i}": {"ticker": f"T{i}", "nombre": f"T{i}", "sector": "Tech"} for i in range(20)}
        corrida.cargar_universo.return_value = (universo, [])
        corrida.precios.descargar_historial.side_effect = lambda ts: self._historiales(ts)
        c = corrida.ejecutar_corrida(enviar=False)
        self.assertEqual(sorted(f["ticker"] for f in c.resultado["ranking"]), ["T3", "T7"])

    def test_correo_dice_en_revision(self):
        c = CorridaScreener(fecha=date(2026, 12, 30), resultado={"ranking": [], "seguimiento": [], "voo": {}})
        with mock.patch("screener.correo._enviar", side_effect=lambda asunto, html: (asunto, html)):
            asunto, html = corrida.enviar_corrida(c)
        self.assertTrue(asunto.startswith("[En revisión]"))
        self.assertIn("no usar para decidir compras", html)
        self.assertIn("Ninguna acción pasó todos los filtros", html)

    @mock.patch("screener.corrida.enviar_falla", return_value="Enviado")
    @mock.patch("screener.corrida.cargar_universo", return_value=({}, ["sin listas"]))
    def test_falla_manda_correo_corto(self, _universo, enviar_falla):
        AccionSeguimiento.objects.all().delete()
        c = corrida.ejecutar_corrida(enviar=True)
        self.assertEqual(c.estado, CorridaScreener.ESTADO_ERROR)
        enviar_falla.assert_called_once()


class VistasTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("hal", password="clave-de-prueba")

    def test_requiere_sesion(self):
        respuesta = self.client.get(reverse("screener:inicio"))
        self.assertEqual(respuesta.status_code, 302)

    def test_paginas_cargan(self):
        self.client.force_login(self.user)
        for nombre in ("inicio", "historial", "ajustes", "metodologia"):
            self.assertEqual(self.client.get(reverse(f"screener:{nombre}")).status_code, 200)

    def test_guardar_umbral(self):
        self.client.force_login(self.user)
        datos = {k: str(v) for k, v in umbrales_por_defecto().items()}
        datos["roe_minimo"] = "18"
        datos["enviar_correo"] = "on"
        self.client.post(reverse("screener:ajustes"), datos)
        self.assertEqual(ConfiguracionScreener.obtener().valor("roe_minimo"), 18.0)

    def test_ranking_se_muestra(self):
        self.client.force_login(self.user)
        CorridaScreener.objects.create(
            fecha=date(2026, 12, 29), estado="ok", analizadas=1,
            resultado={"ranking": [{"ticker": "DECK", "nombre": "Deckers", "precio": 74.1, "puntaje": 80,
                                    "pasa_todo": False, "casi": True, "filtros_pasados": 7, "filtros_totales": 9,
                                    "riesgo": "Sector sensible al ciclo económico."}],
                       "seguimiento": [], "voo": {"disponible": False}},
        )
        respuesta = self.client.get(reverse("screener:inicio"))
        self.assertContains(respuesta, "DECK")
        self.assertContains(respuesta, "No es asesoría de inversión")
        self.assertContains(respuesta, "En revisión: no usar para decidir compras")
