import os
from contextlib import contextmanager

import psycopg2
from dotenv import load_dotenv
from psycopg2.extras import RealDictCursor

load_dotenv()


def get_connection():
    """Abre una conexión nueva a PostgreSQL con los datos del archivo .env."""
    return psycopg2.connect(
        host=os.getenv("DB_HOST", "localhost"),
        port=os.getenv("DB_PORT", "5432"),
        dbname=os.environ["DB_NAME"],
        user=os.environ["DB_USER"],
        password=os.environ["DB_PASSWORD"],
        cursor_factory=RealDictCursor,
        options="-c lc_messages=C",
    )


@contextmanager
def transaccion():
    """Abre una conexión, confirma al terminar (o revierte si hay error) y la cierra."""
    conn = get_connection()
    try:
        with conn:
            with conn.cursor() as cur:
                # Permite que los triggers de auditoría identifiquen al usuario autenticado.
                try:
                    from flask import has_request_context, session
                    if has_request_context() and session.get("usuario_id"):
                        cur.execute("SELECT set_config('app.usuario_id', %s, TRUE)", (str(session["usuario_id"]),))
                except (ImportError, RuntimeError):
                    pass
                yield cur
    finally:
        conn.close()


def buscar_usuario_por_correo(correo):
    """Devuelve el usuario (con el nombre de su rol) o None si no existe."""
    sql = """
        SELECT u.id, u.nombre, u.apellido, u.correo,
               u.password_hash, u.activo, r.nombre AS rol
        FROM usuarios u
        JOIN roles r ON r.id = u.rol_id
        WHERE LOWER(u.correo) = LOWER(%s)
    """
    with transaccion() as cur:
        cur.execute(sql, (correo,))
        return cur.fetchone()