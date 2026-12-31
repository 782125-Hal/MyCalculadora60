import re

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from .defaults import FUENTES_METRICAS, UMBRALES
from .models import AccionSeguimiento, ConfiguracionScreener, CorridaScreener, EmisoraAdicional
from .universo import normalizar_ticker

# AAPL, BRK-B, CEMEXCPO.MX, PE&OLES.MX
TICKER_VALIDO = re.compile(r"^[A-Z][A-Z0-9&\-]{0,14}(\.MX)?$")


def _ultima_corrida_ok():
    return CorridaScreener.objects.filter(estado=CorridaScreener.ESTADO_OK).first()


@login_required
def inicio(request):
    corrida = _ultima_corrida_ok()
    ultima = CorridaScreener.objects.first()
    return render(request, "screener/inicio.html", {
        "corrida": corrida,
        "r": corrida.resultado if corrida else None,
        "ultima": ultima,
    })


@login_required
def historial(request):
    corridas = CorridaScreener.objects.all()[:120]
    return render(request, "screener/historial.html", {"corridas": corridas})


@login_required
def detalle(request, pk):
    corrida = get_object_or_404(CorridaScreener, pk=pk)
    return render(request, "screener/inicio.html", {
        "corrida": corrida if corrida.estado == CorridaScreener.ESTADO_OK else None,
        "r": corrida.resultado if corrida.estado == CorridaScreener.ESTADO_OK else None,
        "ultima": corrida,
        "historica": True,
    })


@login_required
def accion(request, ticker):
    ticker = normalizar_ticker(ticker)
    corrida = _ultima_corrida_ok()
    fila = None
    if corrida:
        r = corrida.resultado
        candidatas = list(r.get("ranking", [])) + list(r.get("seguimiento", []))
        fila = next((f for f in candidatas if f.get("ticker") == ticker), None)
    return render(request, "screener/accion.html", {"ticker": ticker, "fila": fila, "corrida": corrida})


@login_required
def ajustes(request):
    config = ConfiguracionScreener.obtener()
    if request.method == "POST":
        nuevos, errores = {}, []
        for clave, etiqueta, _, _, tipo in UMBRALES:
            crudo = request.POST.get(clave, "").replace(",", ".").strip()
            try:
                valor = int(crudo) if tipo == "entero" else float(crudo)
            except ValueError:
                errores.append(f"«{etiqueta}» debe ser un número.")
                continue
            if valor < 0:
                errores.append(f"«{etiqueta}» no puede ser negativo.")
                continue
            nuevos[clave] = valor
        if "tamano_ranking" in nuevos and not 10 <= nuevos["tamano_ranking"] <= 15:
            errores.append("«Acciones en el ranking diario» debe estar entre 10 y 15.")
        if errores:
            for e in errores:
                messages.error(request, e)
        else:
            config.umbrales.update(nuevos)
            config.enviar_correo = request.POST.get("enviar_correo") == "on"
            config.save()
            messages.success(request, "Ajustes guardados. Se aplican en la siguiente corrida.")
            return redirect("screener:ajustes")

    campos = [
        {"clave": c, "etiqueta": e, "ayuda": a, "valor": config.umbrales.get(c, v)}
        for c, e, a, v, _ in UMBRALES
    ]
    return render(request, "screener/ajustes.html", {
        "campos": campos,
        "config": config,
        "seguimiento": AccionSeguimiento.objects.all(),
        "adicionales": EmisoraAdicional.objects.all(),
        "fuentes": FUENTES_METRICAS,
    })


def _decimal(texto):
    texto = (texto or "").replace(",", ".").replace("$", "").strip()
    if not texto:
        return None
    valor = float(texto)
    if valor <= 0:
        raise ValueError
    return valor


@login_required
@require_POST
def agregar_seguimiento(request):
    ticker = normalizar_ticker(request.POST.get("ticker", ""))
    if not TICKER_VALIDO.match(ticker):
        messages.error(request, "Escribe un ticker válido, por ejemplo AAPL.")
        return redirect("screener:ajustes")
    try:
        entrada_min = _decimal(request.POST.get("entrada_min"))
        entrada_max = _decimal(request.POST.get("entrada_max"))
    except ValueError:
        messages.error(request, "El precio de entrada debe ser un número mayor que cero.")
        return redirect("screener:ajustes")
    if entrada_min and entrada_max and entrada_min > entrada_max:
        entrada_min, entrada_max = entrada_max, entrada_min
    if entrada_min and not entrada_max:
        entrada_max = entrada_min
    AccionSeguimiento.objects.update_or_create(ticker=ticker, defaults={
        "entrada_min": entrada_min, "entrada_max": entrada_max,
        "nota": request.POST.get("nota", "")[:200],
    })
    messages.success(request, f"{ticker} guardada en la lista de seguimiento.")
    return redirect("screener:ajustes")


@login_required
@require_POST
def quitar_seguimiento(request, pk):
    accion_ = get_object_or_404(AccionSeguimiento, pk=pk)
    ticker = accion_.ticker
    accion_.delete()
    messages.success(request, f"{ticker} se quitó de la lista de seguimiento.")
    return redirect("screener:ajustes")


@login_required
@require_POST
def agregar_emisora(request):
    ticker = normalizar_ticker(request.POST.get("ticker", ""))
    mercado = request.POST.get("mercado")
    if mercado == EmisoraAdicional.MERCADO_BMV and not ticker.endswith(".MX"):
        ticker += ".MX"
    if mercado not in dict(EmisoraAdicional.MERCADOS) or not TICKER_VALIDO.match(ticker):
        messages.error(request, "Escribe un ticker válido y elige el mercado, por ejemplo GCC (BMV) o AAPL (EE. UU.).")
        return redirect("screener:ajustes")
    EmisoraAdicional.objects.update_or_create(ticker=ticker, defaults={
        "mercado": mercado, "nota": request.POST.get("nota", "")[:200],
    })
    messages.success(request, f"{ticker} se agregó al universo. Entra en la siguiente corrida.")
    return redirect("screener:ajustes")


@login_required
@require_POST
def quitar_emisora(request, pk):
    emisora = get_object_or_404(EmisoraAdicional, pk=pk)
    ticker = emisora.ticker
    emisora.delete()
    messages.success(request, f"{ticker} se quitó del universo.")
    return redirect("screener:ajustes")


@login_required
def metodologia(request):
    return render(request, "screener/metodologia.html", {"fuentes": FUENTES_METRICAS})
