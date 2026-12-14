"""
Sesión y permisos compartidos por app.py, actas.py y secciones.py.

Quién hace qué:
- Crear actas: Administrador, Instructor líder de ficha / de equipo ejecutor y
  Coordinadores (columna roles.puede_crear_acta, o líder en algún equipo ejecutor).
- Gestionar un acta (enviar, reabrir, cerrar, descargar el PDF final): quien la
  creó, el líder de esa ficha, un Coordinador o el Administrador.
"""
from functools import wraps

import psycopg2
from flask import abort, current_app, redirect, session, url_for

from db import transaccion

# Patrones (ILIKE) de los roles de líder; "_" cubre la í con o sin tilde.
PATRONES_LIDER = ["instructor l_der%", "l_der de equipo%"]


def es_rol_global(nombre_rol):
    """Administrador y cualquier Coordinador ven y gestionan todas las actas."""
    nombre = (nombre_rol or "").strip().lower()
    return nombre == "administrador" or nombre.startswith("coordinador")


def login_requerido(vista):
    @wraps(vista)
    def envoltura(*args, **kwargs):
        if "usuario_id" not in session:
            return redirect(url_for("login"))
        return vista(*args, **kwargs)

    return envoltura


def datos_de_usuario(cur, usuario_id):
    """Rol actual (leído de la base) o None si el usuario no existe o está inactivo."""
    cur.execute(
        "SELECT r.nombre AS rol, r.puede_crear_acta FROM usuarios u "
        "JOIN roles r ON r.id = u.rol_id WHERE u.id = %s AND u.activo",
        (usuario_id,),
    )
    return cur.fetchone()


def fichas_que_lidera(cur, usuario_id):
    """Números de las fichas en cuyo equipo ejecutor la persona es líder."""
    cur.execute(
        """
        SELECT DISTINCT f.numero
        FROM equipo_integrantes ei
        JOIN roles r ON r.id = ei.rol_id
        JOIN equipo_ficha ef ON ef.equipo_ejecutor_id = ei.equipo_ejecutor_id
        JOIN fichas f ON f.id = ef.ficha_id
        WHERE ei.usuario_id = %s AND r.nombre ILIKE ANY(%s)
        ORDER BY f.numero
        """,
        (usuario_id, PATRONES_LIDER),
    )
    return [fila["numero"] for fila in cur.fetchall()]


def puede_crear_acta(usuario_id):
    try:
        with transaccion() as cur:
            usuario = datos_de_usuario(cur, usuario_id)
            if not usuario:
                return False
            if usuario["puede_crear_acta"] or es_rol_global(usuario["rol"]):
                return True
            return bool(fichas_que_lidera(cur, usuario_id))
    except psycopg2.Error:
        current_app.logger.exception("No se pudo comprobar el permiso de crear actas")
        return False


def puede_gestionar(cur, acta, usuario_id):
    """acta: fila con creado_por y ficha_numero."""
    usuario = datos_de_usuario(cur, usuario_id)
    if not usuario:
        return False
    if acta["creado_por"] == usuario_id or es_rol_global(usuario["rol"]):
        return True
    return bool(acta["ficha_numero"]) and acta["ficha_numero"] in fichas_que_lidera(cur, usuario_id)


def creacion_requerida(vista):
    """Exige sesión iniciada y permiso para crear actas."""
    @wraps(vista)
    def envoltura(*args, **kwargs):
        if "usuario_id" not in session:
            return redirect(url_for("login"))
        if not puede_crear_acta(session["usuario_id"]):
            abort(403)
        return vista(*args, **kwargs)

    return envoltura
