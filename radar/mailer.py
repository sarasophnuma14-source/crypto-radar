"""Envío de correos (verificación, recuperación de contraseña, avisos de renovación y recibos de pago).

Dos formas de enviar, según las variables de entorno:
  * API HTTP de Resend: RESEND_API_KEY. Recomendado en Render, donde los puertos SMTP pueden estar cerrados.
  * SMTP: SMTP_HOST, SMTP_PORT (587 con STARTTLS o 465 con SSL), SMTP_USER y SMTP_PASSWORD.
Siempre hacen falta MAIL_FROM (remitente, p. ej. "Crypto Radar <no-responder@tudominio.com>") y PUBLIC_URL
(la dirección pública del panel, p. ej. https://crypto-radar.onrender.com).

Los enlaces de los correos se arman SOLO con PUBLIC_URL, nunca con la cabecera Host de la petición: si se usara Host,
alguien podría pedir una recuperación de contraseña para otra persona con un Host falso y robar el enlace.
Sin configuración completa, enabled() es False y el resto del sistema sigue como antes (no se envía nada).
"""
from __future__ import annotations
import json
import os
import smtplib
import ssl
import urllib.request
from email.message import EmailMessage
from email.utils import formataddr, parseaddr

RESEND_API = "https://api.resend.com/emails"
_sender = None          # las pruebas lo reemplazan por una función que guarda los correos en memoria


def _env(k):
    return (os.environ.get(k) or "").strip()


def public_url():
    u = _env("PUBLIC_URL").rstrip("/")
    return u if u.startswith(("https://", "http://localhost", "http://127.0.0.1")) else ""


def transport():
    if _sender is not None:
        return "test"
    if _env("RESEND_API_KEY"):
        return "resend"
    if _env("SMTP_HOST"):
        return "smtp"
    return None


def enabled():
    return bool(transport() and _env("MAIL_FROM") and public_url())


def link(param, token):
    return f"{public_url()}/?{param}={token}"


def _send_resend(to, subject, text):
    body = json.dumps({"from": _env("MAIL_FROM"), "to": [to], "subject": subject, "text": text}).encode()
    req = urllib.request.Request(RESEND_API, data=body, method="POST", headers={
        "Authorization": "Bearer " + _env("RESEND_API_KEY"), "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        r.read()


def _send_smtp(to, subject, text):
    msg = EmailMessage()
    name, addr = parseaddr(_env("MAIL_FROM"))
    msg["From"] = formataddr((name, addr)) if name else addr
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(text)
    host, port = _env("SMTP_HOST"), int(_env("SMTP_PORT") or 587)
    ctx = ssl.create_default_context()
    if port == 465:
        s = smtplib.SMTP_SSL(host, port, timeout=20, context=ctx)
    else:
        s = smtplib.SMTP(host, port, timeout=20)
        s.starttls(context=ctx)
    try:
        if _env("SMTP_USER"):
            s.login(_env("SMTP_USER"), _env("SMTP_PASSWORD"))
        s.send_message(msg)
    finally:
        s.quit()


def send(to, subject, text):
    """Envía un correo de texto. Devuelve True si salió; False si el correo no está configurado o falló."""
    if not enabled():
        return False
    try:
        t = transport()
        if t == "test":
            _sender(to, subject, text)
        elif t == "resend":
            _send_resend(to, subject, text)
        else:
            _send_smtp(to, subject, text)
        return True
    except Exception as e:                       # un fallo del proveedor no debe tumbar la petición del usuario
        print(f"correo: no se pudo enviar «{subject}»: {type(e).__name__}", flush=True)
        return False


FOOTER = ("\n\n—\nCrypto Radar. Herramienta de análisis; no es asesoría financiera ni garantiza ganancias.\n"
          "Si no pediste este correo, puedes ignorarlo.")


def verification(to, url):
    return send(to, "Confirma tu correo en Crypto Radar",
                "Hola:\n\nPara confirmar tu correo en Crypto Radar abre este enlace (vale 48 horas):\n\n"
                f"{url}{FOOTER}")


def password_reset(to, url):
    return send(to, "Restablece tu contraseña de Crypto Radar",
                "Hola:\n\nPediste restablecer tu contraseña de Crypto Radar. Abre este enlace (vale 1 hora y sirve "
                f"una sola vez):\n\n{url}\n\nAl cambiarla se cierran todas tus sesiones abiertas.{FOOTER}")


def renewal_notice(to, plan_label, stage, until_text, url):
    if stage == "expired":
        subject = f"Tu plan {plan_label} de Crypto Radar venció"
        body = (f"Hola:\n\nTu plan {plan_label} venció el {until_text} y tu cuenta pasó al plan Libre. "
                f"Puedes renovarlo cuando quieras desde el panel:\n\n{url}")
    else:
        cuando = "mañana" if stage == "1d" else "en 7 días"
        subject = f"Tu plan {plan_label} de Crypto Radar vence {cuando}"
        body = (f"Hola:\n\nTu plan {plan_label} vence el {until_text}. El cobro no es automático: si quieres "
                f"seguir, renuévalo desde el panel antes de esa fecha y los días se suman a los que te quedan:\n\n{url}")
    return send(to, subject, body + FOOTER)


def receipt(to, plan_label, period_label, amount_text, reference, until_text):
    return send(to, f"Pago confirmado: plan {plan_label} de Crypto Radar",
                f"Hola:\n\nRecibimos tu pago y activamos tu plan {plan_label} ({period_label}).\n\n"
                f"Valor: {amount_text}\nReferencia: {reference}\nVigente hasta: {until_text}\n\n"
                "Este correo es un comprobante de pago, no una factura electrónica." + FOOTER)
