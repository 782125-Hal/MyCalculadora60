"""
Calendario bursátil de EE. UU. y horario de la corrida.

La corrida es a la 1:30 pm hora de Tijuana. Railway programa en UTC y no sabe
de horario de verano, así que el cron dispara a las 20:30 y a las 21:30 UTC de
lunes a viernes; el comando sólo corre en el disparo que cae a la 1:30 pm en
Tijuana (20:30 UTC en verano, 21:30 UTC en invierno) y en día hábil de NYSE.
"""
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

TZ_TIJUANA = ZoneInfo("America/Tijuana")
TZ_NUEVA_YORK = ZoneInfo("America/New_York")

HORA_CORRIDA = (13, 30)
# Margen para que un arranque tardío del cron todavía cuente.
VENTANA_MINUTOS = 45


def _domingo_pascua(anio):
    """Algoritmo gregoriano anónimo (Meeus/Jones/Butcher)."""
    a = anio % 19
    b, c = divmod(anio, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    mes, dia = divmod(h + l - 7 * m + 114, 31)
    return date(anio, mes, dia + 1)


def _nesimo_dia_semana(anio, mes, dia_semana, n):
    primero = date(anio, mes, 1)
    desplazamiento = (dia_semana - primero.weekday()) % 7
    return primero + timedelta(days=desplazamiento + 7 * (n - 1))


def _ultimo_dia_semana(anio, mes, dia_semana):
    siguiente = date(anio + (mes == 12), mes % 12 + 1, 1)
    ultimo = siguiente - timedelta(days=1)
    return ultimo - timedelta(days=(ultimo.weekday() - dia_semana) % 7)


def _observado(dia):
    """Sábado se recorre al viernes; domingo, al lunes."""
    if dia.weekday() == 5:
        return dia - timedelta(days=1)
    if dia.weekday() == 6:
        return dia + timedelta(days=1)
    return dia


def feriados_nyse(anio):
    feriados = {
        _observado(date(anio, 1, 1)),
        _nesimo_dia_semana(anio, 1, 0, 3),    # Martin Luther King Jr.
        _nesimo_dia_semana(anio, 2, 0, 3),    # Presidentes
        _domingo_pascua(anio) - timedelta(days=2),  # Viernes Santo
        _ultimo_dia_semana(anio, 5, 0),       # Memorial Day
        _observado(date(anio, 7, 4)),
        _nesimo_dia_semana(anio, 9, 0, 1),    # Día del Trabajo
        _nesimo_dia_semana(anio, 11, 3, 4),   # Acción de Gracias
        _observado(date(anio, 12, 25)),
    }
    if anio >= 2022:
        feriados.add(_observado(date(anio, 6, 19)))  # Juneteenth
    # Si el 1 de enero cae en sábado, NYSE no cierra el viernes anterior.
    feriados.discard(date(anio - 1, 12, 31))
    return feriados


def es_dia_habil(dia):
    if dia.weekday() >= 5:
        return False
    feriados = feriados_nyse(dia.year) | feriados_nyse(dia.year + 1)
    return dia not in feriados


def toca_correr(ahora_utc=None):
    """
    (correr, motivo). `ahora_utc` debe traer zona horaria.
    """
    ahora_utc = ahora_utc or datetime.now(ZoneInfo("UTC"))
    local = ahora_utc.astimezone(TZ_TIJUANA)
    if not es_dia_habil(local.date()):
        return False, f"{local:%Y-%m-%d} no es día hábil en la bolsa de EE. UU."
    objetivo = local.replace(hour=HORA_CORRIDA[0], minute=HORA_CORRIDA[1], second=0, microsecond=0)
    diferencia = (local - objetivo).total_seconds() / 60
    if not (0 <= diferencia <= VENTANA_MINUTOS):
        return False, f"Son las {local:%H:%M} en Tijuana; la corrida es a la 1:30 pm."
    return True, "Horario de corrida."


def fecha_bursatil(ahora_utc=None):
    ahora_utc = ahora_utc or datetime.now(ZoneInfo("UTC"))
    return ahora_utc.astimezone(TZ_NUEVA_YORK).date()
