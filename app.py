import os

import psycopg2
from dotenv import load_dotenv
from flask import Flask, flash, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash

from actas import actas_bp
from seguridad import login_requerido
from db import buscar_usuario_por_correo, transaccion
import secciones
from admin import admin_bp
from notificaciones import notificaciones_bp
from auditoria import registrar_evento
from correo import registrar as registrar_correos
from recordatorios import iniciar as iniciar_recordatorios

load_dotenv()

app = Flask(__name__)
app.secret_key = os.environ["SECRET_KEY"]
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    MAX_CONTENT_LENGTH=50 * 1024 * 1024,  # tope de la petición (las imágenes viajan en base64)
    # SESSION_COOKIE_SECURE=True,  # actívalo cuando uses HTTPS en producción
)
app.register_blueprint(actas_bp)
app.register_blueprint(admin_bp)
app.register_blueprint(notificaciones_bp)
secciones.registrar(app)
registrar_correos(app)        # cada aviso también llega al correo
iniciar_recordatorios(app)    # aviso antes del cierre a quien no ha enviado su aporte


@app.route("/", methods=["GET", "POST"])
@app.route("/login", methods=["GET", "POST"])
def login():
    if "usuario_id" in session:
        return redirect(url_for("inicio"))

    if request.method == "POST":
        correo = request.form.get("correo", "").strip()
        password = request.form.get("password", "")

        if not correo or not password:
            flash("Escribe tu correo y tu contraseña.")
            return render_template("Login.html", correo=correo)

        try:
            usuario = buscar_usuario_por_correo(correo)
        except (psycopg2.Error, UnicodeDecodeError) as error:
            # UnicodeDecodeError: en Windows, PostgreSQL en español rechaza la conexión
            # (clave o base equivocada) con un mensaje que psycopg2 no puede leer.
            app.logger.error("Error de base de datos: %s", error)
            flash("No pudimos conectar con el servidor. Intenta de nuevo en unos minutos.")
            return render_template("Login.html", correo=correo)

        credenciales_validas = (
            usuario is not None
            and usuario["password_hash"]
            and check_password_hash(usuario["password_hash"], password)
        )

        if not credenciales_validas:
            # Mensaje genérico: no revela si el correo existe o no
            flash("Correo o contraseña incorrectos.")
            return render_template("Login.html", correo=correo)

        if not usuario["activo"]:
            flash("Tu cuenta está desactivada. Contacta al administrador.")
            return render_template("Login.html", correo=correo)

        session.clear()
        session["usuario_id"] = usuario["id"]
        session["nombre"] = f'{usuario["nombre"]} {usuario["apellido"]}'
        session["rol"] = usuario["rol"]
        registrar_evento("inicio_sesion", "Autenticación", "El usuario inició sesión correctamente", usuario_id=usuario["id"])
        return redirect(url_for("inicio"))

    return render_template("Login.html", correo="")


@app.route("/inicio")
@login_requerido
def inicio():
    """Panel conectado al esquema legado real: actas.creado_por y compromisos JSONB."""
    from datetime import date, datetime

    usuario_id = session["usuario_id"]
    try:
        with transaccion() as cur:
            cur.execute(
                "SELECT tipo_vinculacion FROM usuarios WHERE id = %s AND activo = TRUE",
                (usuario_id,),
            )
            usuario = cur.fetchone() or {}

            cur.execute(
                """
                SELECT COUNT(*) AS total,
                       COUNT(*) FILTER (WHERE LOWER(COALESCE(estado, '')) = 'abierta') AS abiertas,
                       COUNT(*) FILTER (WHERE LOWER(COALESCE(estado, '')) = 'cerrada') AS cerradas
                FROM actas
                WHERE creado_por = %s
                """,
                (usuario_id,),
            )
            resumen_bd = cur.fetchone()

            cur.execute(
                """
                SELECT id, nombre_comite, fecha, ciudad, estado
                FROM actas
                WHERE creado_por = %s
                ORDER BY fecha DESC NULLS LAST, id DESC
                LIMIT 5
                """,
                (usuario_id,),
            )
            ultimas_actas = cur.fetchall()

            cur.execute(
                """
                SELECT c->>'actividad' AS actividad,
                       NULLIF(BTRIM(c->>'fecha'), '') AS fecha,
                       NULLIF(BTRIM(c->>'responsable'), '') AS responsable
                FROM actas AS a
                CROSS JOIN LATERAL jsonb_array_elements(
                    CASE WHEN jsonb_typeof(a.compromisos) = 'array'
                         THEN a.compromisos ELSE '[]'::jsonb END
                ) AS c
                WHERE a.creado_por = %s
                  AND NULLIF(BTRIM(c->>'actividad'), '') IS NOT NULL
                """,
                (usuario_id,),
            )
            filas_compromisos = cur.fetchall()

    except (psycopg2.Error, UnicodeDecodeError):
        app.logger.exception("No se pudieron cargar los datos del panel de inicio")
        return "No fue posible cargar el panel. Revisa la conexión y las columnas de PostgreSQL.", 503

    resumen = [
        {"titulo": "Total de actas", "valor": resumen_bd["total"], "icono": "file-text", "color": "verde"},
        {"titulo": "Actas abiertas", "valor": resumen_bd["abiertas"], "icono": "eye", "color": "azul"},
        {"titulo": "Actas cerradas", "valor": resumen_bd["cerradas"], "icono": "check-circle", "color": "verde"},
        {"titulo": "Compromisos registrados", "valor": len(filas_compromisos), "icono": "clock", "color": "rojo"},
    ]

    for acta in ultimas_actas:
        acta["num"] = str(acta["id"]).zfill(3)
        acta["fecha"] = acta["fecha"].strftime("%d/%m/%Y") if acta["fecha"] else "—"
        acta["programa"] = acta["nombre_comite"] or "Sin nombre"
        acta["ficha"] = "—"
        estado = (acta["estado"] or "abierta").strip().lower()
        acta["clase"] = "verde" if estado == "cerrada" else "azul"
        acta["estado_texto"] = estado.capitalize()

    hoy = date.today()
    proximos = []
    for fila in filas_compromisos:
        try:
            fecha = date.fromisoformat(fila["fecha"]) if fila["fecha"] else None
        except ValueError:
            fecha = None
        if fecha and fecha >= hoy:
            proximos.append({
                "titulo": fila["actividad"],
                "fecha": fecha.strftime("%d/%m/%Y"),
                "estado": "Próximo",
                "clase": "amarillo",
                "color": "amarillo",
                "icono": "clock",
                "responsable": fila["responsable"] or "Sin asignar",
            })
    proximos.sort(key=lambda c: datetime.strptime(c["fecha"], "%d/%m/%Y"))
    proximos = proximos[:3]

    return render_template(
        "inicio.html",
        nombre=session["nombre"],
        rol=session["rol"],
        tipo_vinculacion=usuario.get("tipo_vinculacion"),
        resumen=resumen,
        actas=ultimas_actas,
        compromisos=proximos,
    )


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.context_processor
def notificaciones_contexto():
    if "usuario_id" not in session:
        return {}
    try:
        with transaccion() as cur:
            cur.execute("SELECT COUNT(*) AS n FROM notificaciones WHERE usuario_id=%s AND leida=FALSE", (session["usuario_id"],))
            return {"notificaciones_pendientes": cur.fetchone()["n"]}
    except Exception:
        app.logger.exception("No se pudo consultar el contador de notificaciones")
        return {"notificaciones_pendientes": 0}


# ************ INICIO DEL SERVIDOR ***********
if __name__ == "__main__":
    print("Iniciando servidor ...")
    app.run(debug=True, host="0.0.0.0", port=5000)