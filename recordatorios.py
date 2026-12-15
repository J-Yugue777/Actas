"""
Recordatorio de cierre: a quien fue agregado a un acta y todavía no envía su
aporte le llega un aviso (en Notificaciones y por correo) cuando faltan
DIAS_RECORDATORIO días o menos para que el acta cierre (por defecto, 1).

Llega una sola vez por fecha de cierre: si el líder cambia la fecha o reabre el
acta con un plazo nuevo, vuelve a llegar antes de la nueva fecha.

El aplicativo lo revisa solo cada hora mientras el servidor está encendido.
También se puede correr a mano o desde una tarea programada:
    python recordatorios.py
"""
import logging
import os
import threading
import time
from datetime import datetime, timedelta, timezone

import psycopg2

import correo
from db import transaccion

log = logging.getLogger(__name__)

HORA_COLOMBIA = timezone(timedelta(hours=-5))
CADA_SEGUNDOS = 3600


def _dias_de_aviso():
    try:
        return max(0, int(os.getenv("DIAS_RECORDATORIO", "1")))
    except ValueError:
        return 1


def enviar_recordatorios():
    """Deja el aviso a quien le falta su aporte y manda los correos. Devuelve cuántas personas."""
    hoy = datetime.now(HORA_COLOMBIA).date()
    with transaccion() as cur:
        # Marcar y leer en un solo UPDATE: dos servidores a la vez no mandan el aviso dos veces.
        cur.execute(
            """
            UPDATE acta_invitados AS i
            SET recordatorio_cierre = a.fecha_cierre_aportes
            FROM actas AS a, usuarios AS u
            WHERE a.id = i.acta_id
              AND u.id = i.usuario_id
              AND u.activo
              AND i.usuario_id IS DISTINCT FROM a.creado_por
              AND i.enviado_en IS NULL
              AND a.enviada_en IS NOT NULL
              AND LOWER(COALESCE(a.estado, '')) <> 'cerrada'
              AND (a.fecha_inicio_aportes IS NULL OR a.fecha_inicio_aportes <= %(hoy)s)
              AND a.fecha_cierre_aportes BETWEEN %(hoy)s AND %(hoy)s + %(dias)s
              AND i.recordatorio_cierre IS DISTINCT FROM a.fecha_cierre_aportes
            RETURNING i.acta_id, i.usuario_id, u.nombre, u.correo,
                      a.nombre_comite, a.ficha_numero, a.fecha_cierre_aportes
            """,
            {"hoy": hoy, "dias": _dias_de_aviso()},
        )
        filas = cur.fetchall()
        correos = []
        for f in filas:
            cierre = f["fecha_cierre_aportes"]
            cuando = "hoy" if cierre == hoy else f"el {cierre:%d/%m/%Y}"
            ficha = f' (ficha {f["ficha_numero"]})' if f["ficha_numero"] else ""
            ruta = f'/actas/{f["acta_id"]}'
            titulo = f'El acta N.º {f["acta_id"]} cierra {cuando}'
            mensaje = (f'Todavía no envías tu aporte al acta N.º {f["acta_id"]} «{f["nombre_comite"]}»{ficha}. '
                       f'Diligéncialo y envíalo antes de que se cierre: el plazo vence {cuando}. '
                       "La encuentras en Compromisos > Actas por diligenciar.")
            cur.execute(
                "INSERT INTO notificaciones (usuario_id, acta_id, tipo, titulo, mensaje, url_destino) "
                "VALUES (%s,%s,'recordatorio_cierre',%s,%s,%s)",
                (f["usuario_id"], f["acta_id"], titulo, mensaje, ruta),
            )
            correos.append(correo.armar(f["correo"], f["nombre"], titulo, mensaje, ruta))
    # Los correos salen después de guardar: si la base falla, no se manda nada.
    correo.enviar(correos)
    return len(filas)


def _revisar_cada_hora():
    while True:
        try:
            enviar_recordatorios()
        except psycopg2.errors.UndefinedColumn:
            log.error("Falta la columna acta_invitados.recordatorio_cierre: "
                      "corre db/migraciones/flujo_aportes.sql sobre la base.")
        except Exception:
            log.exception("No se pudieron revisar los recordatorios de cierre")
        time.sleep(CADA_SEGUNDOS)


_arrancado = False
_candado = threading.Lock()


def iniciar(app):
    """Arranca la revisión con la primera visita (no al importar: el modo debug carga app.py dos veces)."""
    @app.before_request
    def arrancar_recordatorios():
        global _arrancado
        if _arrancado:
            return
        with _candado:
            if _arrancado:
                return
            _arrancado = True
        threading.Thread(target=_revisar_cada_hora, daemon=True, name="recordatorios").start()


if __name__ == "__main__":
    print(f"Personas avisadas: {enviar_recordatorios()}")
