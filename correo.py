"""
Correos del aplicativo: cada aviso de un acta (Notificaciones) también llega al
correo de la persona, y el recordatorio de cierre sale por aquí (recordatorios.py).

Se configura en el .env (ver env.ejemplo). Si SMTP_HOST está vacío no se envía
ningún correo y los avisos quedan solo en Notificaciones.
"""
import logging
import os
import smtplib
import ssl
import threading
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid

from flask import g

log = logging.getLogger(__name__)


def configurado():
    return bool(os.getenv("SMTP_HOST", "").strip())


def enlace(ruta):
    """Dirección completa de una página del aplicativo (APP_URL + ruta)."""
    return os.getenv("APP_URL", "http://localhost:5000").strip().rstrip("/") + ruta


def armar(para, nombre, asunto, mensaje, ruta):
    """Correo de un aviso, o None si la persona no tiene un correo válido."""
    para = (para or "").strip()
    if para.count("@") != 1 or any(c.isspace() or c in ',;<>"' for c in para):
        return None
    correo = EmailMessage()
    correo["To"] = para
    correo["Subject"] = " ".join(asunto.split())[:180]   # sin saltos de línea en el encabezado
    correo["Date"] = formatdate(localtime=True)
    correo["Message-ID"] = make_msgid()
    correo.set_content(
        f"Hola, {nombre}:\n\n{mensaje}\n\n"
        f"Abre el acta aquí: {enlace(ruta)}\n\n"
        "Este correo lo envía el Aplicativo de Actas. No lo respondas."
    )
    return correo


def enviar(correos):
    """Envía los correos por una sola conexión. Devuelve cuántos salieron. Nunca lanza errores."""
    correos = [c for c in correos if c is not None]
    if not correos or not configurado():
        return 0
    host = os.getenv("SMTP_HOST", "").strip()
    puerto = int(os.getenv("SMTP_PORT", "587") or 587)
    seguridad = os.getenv("SMTP_SEGURIDAD", "starttls").strip().lower()
    usuario = os.getenv("SMTP_USUARIO", "").strip()
    remitente = os.getenv("CORREO_REMITENTE", "").strip() or usuario
    enviados = 0
    try:
        if seguridad == "ssl":
            servidor = smtplib.SMTP_SSL(host, puerto, timeout=30, context=ssl.create_default_context())
        else:
            servidor = smtplib.SMTP(host, puerto, timeout=30)
        with servidor:
            if seguridad == "starttls":
                servidor.starttls(context=ssl.create_default_context())
            if usuario:
                servidor.login(usuario, os.getenv("SMTP_CLAVE", ""))
            for correo in correos:
                del correo["From"]
                correo["From"] = formataddr(("Aplicativo de Actas", remitente))
                try:
                    servidor.send_message(correo)
                    enviados += 1
                except smtplib.SMTPException:
                    log.exception("No se pudo enviar el correo a %s", correo["To"])
    except (OSError, smtplib.SMTPException):
        log.exception("No se pudo conectar con el servidor de correo %s:%s", host, puerto)
    return enviados


def enviar_en_segundo_plano(correos):
    """Envía sin hacer esperar a la persona que está usando el aplicativo."""
    if correos and configurado():
        threading.Thread(target=enviar, args=(list(correos),), daemon=True, name="correos").start()


def encolar(cur, usuarios, asunto, mensaje, ruta):
    """Prepara el correo de un aviso. Sale cuando la petición termina bien (ya guardada en la base)."""
    usuarios = [u for u in usuarios if u is not None]
    if not usuarios or not configurado():
        return
    cur.execute("SELECT nombre, correo FROM usuarios WHERE id = ANY(%s) AND activo", (usuarios,))
    pendientes = g.setdefault("correos_por_enviar", [])
    for fila in cur.fetchall():
        pendientes.append(armar(fila["correo"], fila["nombre"], asunto, mensaje, ruta))


def registrar(app):
    @app.after_request
    def enviar_pendientes(respuesta):
        pendientes = g.pop("correos_por_enviar", None)
        if pendientes and respuesta.status_code < 400:
            enviar_en_segundo_plano(pendientes)
        return respuesta
