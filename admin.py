"""Panel y operaciones exclusivas del rol Administrador."""
from functools import wraps
import psycopg2
from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, session, url_for
from db import transaccion
from seguridad import login_requerido
from auditoria import registrar_evento

admin_bp = Blueprint('admin', __name__)


def admin_requerido(view):
    @wraps(view)
    @login_requerido
    def wrapped(*args, **kwargs):
        # Se valida contra PostgreSQL, no solo contra el dato de sesión.
        try:
            with transaccion() as cur:
                cur.execute("""SELECT r.nombre, u.activo FROM usuarios u
                               JOIN roles r ON r.id=u.rol_id WHERE u.id=%s""",
                            (session['usuario_id'],))
                row = cur.fetchone()
        except psycopg2.Error:
            current_app.logger.exception('No se pudo validar el rol administrador')
            abort(503)
        if not row or not row['activo'] or row['nombre'] != 'Administrador':
            abort(403)
        return view(*args, **kwargs)
    return wrapped


@admin_bp.route('/admin')
@admin_requerido
def dashboard():
    with transaccion() as cur:
        cur.execute("""SELECT COUNT(*) total,
            COUNT(*) FILTER (WHERE activo) activos,
            COUNT(*) FILTER (WHERE NOT activo) inactivos FROM usuarios""")
        usuarios = cur.fetchone()
        cur.execute("""SELECT COUNT(*) total,
            COUNT(*) FILTER (WHERE LOWER(COALESCE(estado,''))='abierta') abiertas,
            COUNT(*) FILTER (WHERE LOWER(COALESCE(estado,''))='cerrada') cerradas
            FROM actas""")
        actas = cur.fetchone()
        cur.execute("""SELECT COUNT(*) total,
            COUNT(*) FILTER (WHERE creado_en::date=CURRENT_DATE) hoy
            FROM auditoria_actividades""")
        actividad = cur.fetchone()
        cur.execute("""SELECT a.id, a.accion, a.modulo, a.descripcion, a.creado_en,
            COALESCE(u.nombre || ' ' || u.apellido, 'Usuario eliminado') usuario
            FROM auditoria_actividades a LEFT JOIN usuarios u ON u.id=a.usuario_id
            ORDER BY a.creado_en DESC LIMIT 12""")
        recientes = cur.fetchall()
    return render_template('admin.html', usuarios=usuarios, actas=actas,
                           actividad=actividad, recientes=recientes)


@admin_bp.route('/admin/usuarios/<int:usuario_id>/estado', methods=['POST'])
@admin_requerido
def cambiar_estado_usuario(usuario_id):
    if usuario_id == session['usuario_id']:
        flash('No puedes desactivar tu propia cuenta.', 'error')
        return redirect(url_for('usuarios'))
    activo = request.form.get('activo') == '1'
    try:
        with transaccion() as cur:
            cur.execute('SELECT id, nombre, apellido, activo FROM usuarios WHERE id=%s FOR UPDATE', (usuario_id,))
            user = cur.fetchone()
            if not user:
                abort(404)
            if not activo:
                cur.execute("SELECT COUNT(*) n FROM usuarios u JOIN roles r ON r.id=u.rol_id WHERE u.activo=TRUE AND r.nombre='Administrador'")
                admins = cur.fetchone()['n']
                cur.execute("SELECT r.nombre FROM usuarios u JOIN roles r ON r.id=u.rol_id WHERE u.id=%s", (usuario_id,))
                role = cur.fetchone()['nombre']
                if role == 'Administrador' and admins <= 1:
                    flash('No puedes desactivar al último administrador activo.', 'error')
                    return redirect(url_for('usuarios'))
            cur.execute('UPDATE usuarios SET activo=%s WHERE id=%s', (activo, usuario_id))
        registrar_evento('activar_usuario' if activo else 'desactivar_usuario', 'Usuarios',
                         f"{'Activó' if activo else 'Desactivó'} la cuenta de {user['nombre']} {user['apellido']}", usuario_id)
        flash('Estado del usuario actualizado.', 'ok')
    except psycopg2.Error:
        current_app.logger.exception('No se pudo cambiar el estado del usuario')
        flash('No se pudo actualizar el usuario.', 'error')
    return redirect(url_for('usuarios'))


@admin_bp.route('/admin/auditoria')
@admin_requerido
def auditoria():
    q = request.args.get('q', '').strip()
    with transaccion() as cur:
        cur.execute("""SELECT a.id, a.accion, a.modulo, a.descripcion, a.registro_id,
            a.direccion_ip, a.creado_en, COALESCE(u.nombre || ' ' || u.apellido, 'Usuario eliminado') usuario
            FROM auditoria_actividades a LEFT JOIN usuarios u ON u.id=a.usuario_id
            WHERE (%s='' OR a.modulo ILIKE %s OR a.accion ILIKE %s OR
                   a.descripcion ILIKE %s OR u.nombre ILIKE %s OR u.apellido ILIKE %s)
            ORDER BY a.creado_en DESC LIMIT 500""",
            (q, f'%{q}%', f'%{q}%', f'%{q}%', f'%{q}%', f'%{q}%'))
        filas = cur.fetchall()
    return render_template('auditoria.html', eventos=filas, q=q)
