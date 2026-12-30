"""
Envío del reporte diario con la API transaccional de Brevo (plan gratuito).

Variables de entorno:
    BREVO_API_KEY          clave de la API
    BREVO_REMITENTE        correo remitente verificado en Brevo
    BREVO_REMITENTE_NOMBRE nombre que aparece como remitente (opcional)
    SCREENER_DESTINATARIO  destinatario (por defecto hlarreta@gmail.com)
"""
import logging
import os

import requests
from django.template.loader import render_to_string

logger = logging.getLogger("screener")

URL_BREVO = "https://api.brevo.com/v3/smtp/email"
DESTINATARIO_POR_DEFECTO = "hlarreta@gmail.com"


def _config():
    return {
        "clave": os.environ.get("BREVO_API_KEY", "").strip(),
        "remitente": os.environ.get("BREVO_REMITENTE", "").strip(),
        "nombre": os.environ.get("BREVO_REMITENTE_NOMBRE", "MyC60 Screener").strip(),
        "destinatario": os.environ.get("SCREENER_DESTINATARIO", DESTINATARIO_POR_DEFECTO).strip(),
    }


def _enviar(asunto, html):
    cfg = _config()
    if not cfg["clave"] or not cfg["remitente"]:
        return "No se envió: faltan BREVO_API_KEY o BREVO_REMITENTE."
    respuesta = requests.post(
        URL_BREVO,
        headers={"api-key": cfg["clave"], "accept": "application/json", "content-type": "application/json"},
        json={
            "sender": {"email": cfg["remitente"], "name": cfg["nombre"]},
            "to": [{"email": cfg["destinatario"]}],
            "subject": asunto,
            "htmlContent": html,
        },
        timeout=30,
    )
    if respuesta.status_code >= 300:
        logger.warning("Brevo respondió %s: %s", respuesta.status_code, respuesta.text[:300])
        return f"Brevo rechazó el envío (código {respuesta.status_code})."
    return f"Enviado a {cfg['destinatario']}."


def enviar_corrida(corrida):
    html = render_to_string("screener/correo.html", {"corrida": corrida, "r": corrida.resultado})
    voo = corrida.resultado.get("voo") or {}
    prefijo = "[En revisión] " + ("ALERTA VOO · " if voo.get("activa") else "")
    return _enviar(f"{prefijo}Screener de acciones {corrida.fecha:%d/%m/%Y}", html)


def enviar_falla(corrida):
    html = render_to_string("screener/correo_falla.html", {"corrida": corrida})
    return _enviar(f"Falló el screener de acciones {corrida.fecha:%d/%m/%Y}", html)
