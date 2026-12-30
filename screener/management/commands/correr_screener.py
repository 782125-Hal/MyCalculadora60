"""
Corre el screener diario de acciones.

    python manage.py correr_screener                 # corre y envía el correo
    python manage.py correr_screener --sin-correo    # corre sin enviar
    python manage.py correr_screener --si-toca       # sólo si es día hábil y son ~1:30 pm en Tijuana
    python manage.py correr_screener --limite 40     # universo recortado, para pruebas

Pensado para el servicio cron de Railway (ver railway.screener.json).
"""
from django.core.management.base import BaseCommand, CommandError
from django.db import connections

from screener.calendario import toca_correr
from screener.corrida import corrida_reciente_existente, ejecutar_corrida
from screener.models import CorridaScreener


class Command(BaseCommand):
    help = "Corre el screener diario de acciones (sólo análisis)."

    def add_arguments(self, parser):
        parser.add_argument("--sin-correo", action="store_true", help="No enviar el correo.")
        parser.add_argument("--si-toca", action="store_true",
                            help="Salir sin hacer nada si no es día hábil o no es la hora de la corrida.")
        parser.add_argument("--limite", type=int, default=None, help="Analizar sólo N acciones del universo.")

    def handle(self, *args, **opciones):
        try:
            if opciones["si_toca"]:
                correr, motivo = toca_correr()
                if not correr:
                    self.stdout.write(f"Sin corrida: {motivo}")
                    return
                if corrida_reciente_existente():
                    self.stdout.write("Sin corrida: ya hay una corrida terminada en las últimas horas.")
                    return
            corrida = ejecutar_corrida(
                origen="cron" if opciones["si_toca"] else "manual",
                limite=opciones["limite"],
                enviar=not opciones["sin_correo"],
            )
            if corrida.estado != CorridaScreener.ESTADO_OK:
                raise CommandError(f"La corrida falló: {corrida.error.splitlines()[0] if corrida.error else ''}")
            self.stdout.write(self.style.SUCCESS(
                f"Corrida {corrida.fecha}: {corrida.analizadas} analizadas, {corrida.omitidas} omitidas, "
                f"{corrida.pasan_todo} pasan todo. Correo: {corrida.correo_estado}"
            ))
        finally:
            connections.close_all()
