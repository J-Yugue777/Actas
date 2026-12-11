"""Notificaciones internas del usuario autenticado."""
from flask import Blueprint, abort, flash, redirect, render_template, session, url_for
from db import transaccion
from seguridad import login_requerido
from auditoria import registrar_evento

notificaciones_bp = Blueprint('notificaciones', __name__)

@notificaciones_bp.route('/notificaciones')
@login_requerido
def listado():
    with transaccion() as cur:
        cur.execute("""SELECT id, acta_id, tipo, titulo, mensaje, url_destino, leida, creada_en
            FROM notificaciones WHERE usuario_id=%s ORDER BY creada_en DESC LIMIT 100""", (session['usuario_id'],))
        filas = cur.fetchall()
    return render_template('notificaciones.html', notificaciones=filas)

@notificaciones_bp.route('/notificaciones/<int:notificacion_id>/leer', methods=['POST'])
@login_requerido
def marcar_leida(notificacion_id):
    with transaccion() as cur:
        cur.execute("""UPDATE notificaciones SET leida=TRUE, leida_en=NOW()
            WHERE id=%s AND usuario_id=%s""", (notificacion_id, session['usuario_id']))
        if cur.rowcount == 0:
            abort(404)
        cur.execute('SELECT url_destino FROM notificaciones WHERE id=%s', (notificacion_id,))
        destino = cur.fetchone()['url_destino']
    registrar_evento('marcar_notificacion_leida', 'Notificaciones',
                     f'Notificación {notificacion_id} marcada como leída', notificacion_id)
    return redirect(destino or url_for('notificaciones.listado'))
