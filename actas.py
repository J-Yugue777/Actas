import base64
import io
import json
import os
from itertools import zip_longest
from xml.sax.saxutils import escape

import psycopg2
from flask import Blueprint, abort, current_app, jsonify, request, send_file, session
from PIL import Image as PILImage
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import Image, Paragraph, SimpleDocTemplate, Spacer

import pdf_gorf084
from seguridad import ROLES_ACCESO_GLOBAL, creacion_requerida, login_requerido
from db import get_connection
from auditoria import registrar_evento

actas_bp = Blueprint("actas", __name__)

# Carpeta donde se guardan los PDF (se puede cambiar con PDF_DIR en el .env)
PDF_DIR = os.getenv("PDF_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "pdfs_actas"))
os.makedirs(PDF_DIR, exist_ok=True)


def _item(lista, i):
    """Devuelve lista[i] o '' si la lista es más corta (evita IndexError)."""
    return lista[i] if i < len(lista) else ""


def _imagen_firma(firma, ancho_max=140, alto_max=60):
    """Convierte la firma subida (dict con base64) en imagen para el PDF; si no hay, texto."""
    if not firma or not isinstance(firma, dict):
        return Paragraph("Sin firma", getSampleStyleSheet()["Normal"])
    try:
        img = PILImage.open(io.BytesIO(base64.b64decode(firma.get("base64", "")))).convert("RGB")
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        buf.seek(0)
        w, h = img.size
        e = min(ancho_max / w, alto_max / h, 1)
        return Image(buf, width=w * e, height=h * e)
    except Exception:
        return Paragraph("Firma no legible", getSampleStyleSheet()["Normal"])


# ================== Clase Acta GOR-F084 V2 ==================
class GORF084V2:
    """Clase para generar el acta GOR-F084 V2 en PDF."""

    def __init__(self, Nombre_comite, ciudad, fecha, hora_inicio, hora_fin, lugar_enlace,
                 direccion_regional, agenda, objetivos_de_reunion, desarrollo, conclusiones,
                 compromisos_actividad_decision, compromiso_fechas, compromisos_responsables,
                 compromiso_firma_participacionVirtual, aprobacion_decisiones, AD_nombre,
                 AD_dependencia_empresa, AD_aprueba, AD_observaciones,
                 AD_firma_ParticipacionVirtual, anexos, ficha=""):  # AD = asistentes y aprobación decisiones
        self.ficha = ficha
        self.nombre_comite = Nombre_comite
        self.ciudad = ciudad
        self.fecha = fecha
        self.hora_inicio = hora_inicio
        self.hora_fin = hora_fin
        self.lugar_enlace = lugar_enlace
        self.direccion_regional = direccion_regional
        self.agenda = agenda
        self.objetivo_de_reunion = objetivos_de_reunion
        self.desarrollo = desarrollo
        self.conclusiones = conclusiones
        self.compromisos_actividad_decision = compromisos_actividad_decision
        self.compromiso_fechas = compromiso_fechas
        self.compromisos_responsables = compromisos_responsables
        self.compromiso_firma_participacionVirtual = compromiso_firma_participacionVirtual
        self.aprobacion_decisiones = aprobacion_decisiones
        self.AD_nombre = AD_nombre
        self.AD_dependencia_empresa = AD_dependencia_empresa
        self.AD_aprueba = AD_aprueba
        self.AD_observaciones = AD_observaciones
        self.AD_firma_ParticipacionVirtual = AD_firma_ParticipacionVirtual
        self.anexos = anexos
        self.id = None
        self.pdf_ruta = None
        self.anexos_guardados = []

    # ---------- Crear el objeto con los datos que llegan del HTML ----------
    @classmethod
    def from_html(cls, datos):
        """Toma el JSON enviado por acta.html y devuelve el objeto 'Acta v2'."""
        return cls(
            ficha=datos.get("ficha", ""),
            Nombre_comite=datos.get("Nombre_comite", ""),
            ciudad=datos.get("ciudad", ""),
            fecha=datos.get("fecha", ""),
            hora_inicio=datos.get("hora_inicio"),
            hora_fin=datos.get("hora_fin"),
            lugar_enlace=datos.get("lugar_enlace", ""),
            direccion_regional=datos.get("direccion_regional", ""),
            agenda=datos.get("agenda", ""),
            objetivos_de_reunion=datos.get("objetivos_de_reunion", ""),
            desarrollo=datos.get("desarrollo", ""),
            conclusiones=datos.get("conclusiones", ""),
            compromisos_actividad_decision=datos.get("compromisos_actividad_decision", []),
            compromiso_fechas=datos.get("compromiso_fechas", []),
            compromisos_responsables=datos.get("compromisos_responsables", []),
            compromiso_firma_participacionVirtual=datos.get(
                "compromiso_firma_participacionVirtual", []),
            aprobacion_decisiones=datos.get("aprobacion_decisiones", ""),
            AD_nombre=datos.get("AD_nombre", []),
            AD_dependencia_empresa=datos.get("AD_dependencia_empresa", []),
            AD_aprueba=datos.get("AD_aprueba", []),
            AD_observaciones=datos.get("AD_observaciones", []),
            AD_firma_ParticipacionVirtual=datos.get("AD_firma_ParticipacionVirtual", []),
            anexos=datos.get("anexos", []),
        )

    # ---------- 1) Guardar en la base de datos ----------
    def guardar_en_bd(self, usuario_id):
        compromisos = [
            {"actividad": a, "fecha": f, "responsable": r, "firma": s}
            for a, f, r, s in zip_longest(
                self.compromisos_actividad_decision, self.compromiso_fechas,
                self.compromisos_responsables, self.compromiso_firma_participacionVirtual,
                fillvalue="")
        ]
        asistentes = [
            {"nombre": n, "dependencia": d, "aprueba": ap, "observacion": o, "firma": f}
            for n, d, ap, o, f in zip_longest(
                self.AD_nombre, self.AD_dependencia_empresa, self.AD_aprueba,
                self.AD_observaciones, self.AD_firma_ParticipacionVirtual,
                fillvalue="")
        ]

        conn = get_connection()
        try:
            # "with conn" hace commit si todo sale bien y rollback si hay error
            with conn, conn.cursor() as cur:
                cur.execute("SELECT set_config('app.usuario_id', %s, TRUE)", (str(usuario_id),))
                cur.execute("""
                    INSERT INTO actas (nombre_comite, ciudad, fecha, hora_inicio, hora_fin,
                        lugar_enlace, direccion_regional, agenda, objetivo_de_reunion, desarrollo,
                        conclusiones, compromisos, aprobacion_decisiones, asistentes, creado_por, ficha_numero)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id
                """, (self.nombre_comite, self.ciudad, self.fecha or None,
                      self.hora_inicio or None, self.hora_fin or None,
                      self.lugar_enlace, self.direccion_regional, self.agenda,
                      self.objetivo_de_reunion, self.desarrollo, self.conclusiones,
                      json.dumps(compromisos), self.aprobacion_decisiones,
                      json.dumps(asistentes), usuario_id, self.ficha or None))
                # RealDictCursor -> la fila es un diccionario, no una tupla
                self.id = cur.fetchone()["id"]

                self.anexos_guardados = []
                for anexo in self.anexos:
                    cur.execute(
                        "INSERT INTO actas_anexos (acta_id, nombre, tipo, contenido) "
                        "VALUES (%s,%s,%s,%s) RETURNING id",
                        (self.id, anexo.get("nombre"), anexo.get("tipo"),
                         psycopg2.Binary(base64.b64decode(anexo.get("base64", "")))))
                    self.anexos_guardados.append(
                        {"id": cur.fetchone()["id"], "nombre": anexo.get("nombre")})
        finally:
            conn.close()
        return self.id

    # ---------- 2) Crear el PDF con el formato GOR-F-084 V02 (ver pdf_gorf084.py) ----------
    def generar_pdf(self, codigo_formato=None):
        compromisos = [
            {"actividad": a, "fecha": f, "responsable": r, "firma": s}
            for a, f, r, s in zip_longest(
                self.compromisos_actividad_decision, self.compromiso_fechas,
                self.compromisos_responsables, self.compromiso_firma_participacionVirtual,
                fillvalue="")
        ]
        asistentes = [
            {"nombre": n, "dependencia": d, "aprueba": ap, "observacion": o, "firma": f}
            for n, d, ap, o, f in zip_longest(
                self.AD_nombre, self.AD_dependencia_empresa, self.AD_aprueba,
                self.AD_observaciones, self.AD_firma_ParticipacionVirtual,
                fillvalue="")
        ]
        contenido = pdf_gorf084.generar_pdf({
            "id": self.id, "ficha": self.ficha, "nombre_comite": self.nombre_comite,
            "ciudad": self.ciudad, "fecha": self.fecha,
            "hora_inicio": self.hora_inicio, "hora_fin": self.hora_fin,
            "lugar_enlace": self.lugar_enlace, "direccion_regional": self.direccion_regional,
            "agenda": self.agenda, "objetivos_de_reunion": self.objetivo_de_reunion,
            "desarrollo": self.desarrollo, "conclusiones": self.conclusiones,
            "compromisos": compromisos, "aprobacion_decisiones": self.aprobacion_decisiones,
            "asistentes": asistentes, "anexos": self.anexos,
        }, codigo_formato=codigo_formato)
        nombre_pdf = f"acta_{self.id if self.id else 'sin_id'}.pdf"
        self.pdf_ruta = os.path.join(PDF_DIR, nombre_pdf)
        with open(self.pdf_ruta, "wb") as archivo:
            archivo.write(contenido)
        return self.pdf_ruta

    # ---------- 3) Flujo completo ----------
    def procesar(self, usuario_id):
        """Crea el acta usando y conservando la versión de plantilla vigente."""
        # VAL-022: no crear un PDF si el administrador aún no ha cargado una plantilla vigente.
        conn = get_connection()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT id, codigo, version FROM plantillas_formatos WHERE vigente=TRUE")
                plantilla = cur.fetchone()
        finally:
            conn.close()
        if not plantilla:
            raise RuntimeError("No hay una plantilla PDF vigente. Solicita al administrador que cargue una versión.")

        self.guardar_en_bd(usuario_id)
        conn = get_connection()
        try:
            with conn, conn.cursor() as cur:
                cur.execute("UPDATE actas SET plantilla_formato_id=%s WHERE id=%s",
                            (plantilla['id'], self.id))
        finally:
            conn.close()

        self.generar_pdf(codigo_formato=f"{plantilla['codigo']} {plantilla['version']}")
        conn = get_connection()
        try:
            with conn, conn.cursor() as cur:
                cur.execute("UPDATE actas SET pdf_ruta=%s WHERE id=%s",
                            (self.pdf_ruta, self.id))
        finally:
            conn.close()
        return self.id, self.pdf_ruta


def _puede_ver(creado_por):
    """Quien creó el acta, o los roles con acceso global."""
    return creado_por == session["usuario_id"] or session.get("rol") in ROLES_ACCESO_GLOBAL


# ======================= rutas =======================
@actas_bp.route("/api/actas", methods=["POST"])
@creacion_requerida
def recibir_acta():
    datos = request.get_json(silent=True)
    if not datos:
        return jsonify({"error": "No llegaron datos"}), 400
    try:
        acta_v2 = GORF084V2.from_html(datos)
        acta_id, pdf = acta_v2.procesar(session["usuario_id"])
        # Notificar a los integrantes de la ficha cuando la ficha existe en los catálogos.
        # Si la ficha aún no está relacionada con un equipo, el acta se crea normalmente.
        try:
            conn = get_connection()
            try:
                with conn, conn.cursor() as cur:
                    cur.execute("""INSERT INTO notificaciones
                        (usuario_id, acta_id, tipo, titulo, mensaje, url_destino)
                        SELECT DISTINCT ei.usuario_id, %s, 'acta_pendiente',
                               'Nuevo aporte de acta',
                               'Hay un acta disponible para diligenciar en tu ficha ' || %s,
                               '/notificaciones'
                        FROM fichas f
                        JOIN equipo_ficha ef ON ef.ficha_id=f.id
                        JOIN equipo_integrantes ei ON ei.equipo_ejecutor_id=ef.equipo_ejecutor_id
                        JOIN usuarios u ON u.id=ei.usuario_id AND u.activo=TRUE
                        WHERE f.numero=%s AND ei.usuario_id<>%s""",
                        (acta_id, acta_v2.ficha, acta_v2.ficha, session["usuario_id"]))
            finally:
                conn.close()
        except Exception:
            current_app.logger.exception("El acta se creó, pero no se pudieron generar sus notificaciones")
        registrar_evento("crear_acta", "Actas", f"Creó el acta {acta_id}", acta_id)
        return jsonify({"id": acta_id, "pdf": os.path.basename(pdf),
                        "anexos": acta_v2.anexos_guardados})
    except RuntimeError as error:
        return jsonify({"error": str(error)}), 409
    except Exception:
        current_app.logger.exception("Error al procesar el acta")
        return jsonify({"error": "No pudimos guardar el acta. Revisa los datos e intenta de nuevo."}), 500


@actas_bp.route("/api/actas/<int:acta_id>/pdf")
@login_requerido
def descargar_pdf(acta_id):
    try:
        conn = get_connection()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM actas WHERE id=%s", (acta_id,))
                fila = cur.fetchone()
                anexos = []
                plantilla = None
                if fila and fila.get("plantilla_formato_id"):
                    cur.execute("SELECT codigo, version FROM plantillas_formatos WHERE id=%s",
                                (fila["plantilla_formato_id"],))
                    plantilla = cur.fetchone()
                if fila:
                    cur.execute("SELECT nombre, tipo, contenido FROM actas_anexos "
                                "WHERE acta_id=%s ORDER BY id", (acta_id,))
                    anexos = cur.fetchall()
        finally:
            conn.close()
    except psycopg2.Error:
        current_app.logger.exception("Error consultando el PDF")
        abort(503)

    if not fila:
        abort(404)
    if not _puede_ver(fila["creado_por"]):
        abort(403)

    # RF-014: el PDF guardado es la instantánea del acta y de la versión
    # vigente en el momento de su creación. No se reconstruye con una versión
    # posterior, porque eso alteraría visualmente un documento histórico.
    ruta = fila.get("pdf_ruta")
    if ruta and os.path.isfile(ruta):
        respuesta = send_file(ruta, as_attachment=True,
                              download_name=f"acta_{acta_id}.pdf", mimetype="application/pdf")
        respuesta.headers["Cache-Control"] = "private, no-store"
        return respuesta

    # Recuperación para instalaciones antiguas donde el PDF guardado ya no exista.
    try:
        contenido = pdf_gorf084.generar_pdf(
            pdf_gorf084.datos_desde_fila(fila, anexos),
            codigo_formato=(f"{plantilla['codigo']} {plantilla['version']}" if plantilla else None),
        )
    except Exception:
        current_app.logger.exception("No se pudo reconstruir el PDF del acta %s", acta_id)
        abort(500)

    respuesta = send_file(io.BytesIO(contenido), as_attachment=True,
                          download_name=f"acta_{acta_id}.pdf", mimetype="application/pdf")
    respuesta.headers["Cache-Control"] = "private, no-store"
    return respuesta


@actas_bp.route("/api/actas/<int:acta_id>/anexos/<int:anexo_id>")
@login_requerido
def descargar_anexo(acta_id, anexo_id):
    try:
        conn = get_connection()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT x.nombre, x.tipo, x.contenido, a.creado_por "
                            "FROM actas_anexos x JOIN actas a ON a.id = x.acta_id "
                            "WHERE x.id=%s AND x.acta_id=%s", (anexo_id, acta_id))
                fila = cur.fetchone()
        finally:
            conn.close()
    except psycopg2.Error:
        current_app.logger.exception("Error consultando el anexo")
        abort(503)

    if not fila:
        abort(404)
    if not _puede_ver(fila["creado_por"]):
        abort(403)
    respuesta = send_file(io.BytesIO(bytes(fila["contenido"])),
                          mimetype=fila["tipo"] or "application/octet-stream",
                          as_attachment=True, download_name=fila["nombre"] or "anexo")
    respuesta.headers["X-Content-Type-Options"] = "nosniff"
    return respuesta