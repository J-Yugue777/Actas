"""Registro centralizado de eventos de auditoría."""
from flask import request, session
from db import transaccion


def registrar_evento(accion, modulo, descripcion, registro_id=None, usuario_id=None):
    usuario_id = usuario_id if usuario_id is not None else session.get('usuario_id')
    try:
        with transaccion() as cur:
            cur.execute("""
                INSERT INTO auditoria_actividades
                    (usuario_id, accion, modulo, descripcion, registro_id, direccion_ip, user_agent)
                VALUES (%s,%s,%s,%s,%s,%s,%s)
            """, (usuario_id, accion, modulo, descripcion, registro_id,
                  request.headers.get('X-Forwarded-For', request.remote_addr),
                  request.user_agent.string[:500] if request.user_agent else None))
    except Exception:
        # La auditoría nunca debe tumbar la operación principal; queda en log de Flask.
        from flask import current_app
        current_app.logger.exception('No se pudo registrar evento de auditoría')
