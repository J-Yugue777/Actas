"""
Flujo de las actas.

1. Preparación: quien puede crear actas elige la ficha, el periodo y las personas
   (se les notifica) y diligencia la información general.
2. Aportes: al "Enviar", cada persona agregada diligencia su parte dentro del
   periodo y la envía. Si se equivoca, pide la corrección y el líder la reabre.
3. Cierre: el líder, un coordinador o el administrador cierra el acta, se genera
   el PDF con todos los aportes y queda disponible para descargar.
"""
import base64
import io
import json
import os
from datetime import date, datetime, timedelta, timezone

import psycopg2
from flask import (Blueprint, abort, current_app, flash, redirect, render_template,
                   request, send_file, session, url_for)

import adjuntos as adj
import correo
import pdf_gorf084
from auditoria import registrar_evento
from db import transaccion
from seguridad import (PATRONES_LIDER, creacion_requerida, datos_de_usuario, es_rol_global,
                       fichas_que_lidera, login_requerido, puede_gestionar)

actas_bp = Blueprint("actas", __name__)

# Carpeta donde se guardan los PDF (se puede cambiar con PDF_DIR en el .env)
PDF_DIR = os.getenv("PDF_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "pdfs_actas"))
os.makedirs(PDF_DIR, exist_ok=True)

HORA_COLOMBIA = timezone(timedelta(hours=-5))   # Colombia no cambia de horario
FICHAS_POR_DEFECTO = ["3210115", "2958734"]     # solo si la tabla `fichas` está vacía
MAX_BYTES_FIRMA = 2 * 1024 * 1024
MAX_TEXTO = 10000
MAX_FILAS = 40

CAMPOS_GENERALES = {      # nombre del campo del formulario = columna -> largo máximo
    "nombre_comite": 200, "ciudad": 100, "lugar_enlace": 300, "direccion_regional": 200,
    "agenda": MAX_TEXTO, "objetivo_de_reunion": MAX_TEXTO,
    "desarrollo": MAX_TEXTO, "conclusiones": MAX_TEXTO,
}
OBLIGATORIOS = {
    "nombre_comite": "nombre de la reunión", "ciudad": "ciudad", "fecha": "fecha de la reunión",
    "hora_inicio": "hora de inicio", "hora_fin": "hora de fin", "lugar_enlace": "lugar o enlace",
    "direccion_regional": "dirección regional",
}


def hoy():
    return datetime.now(HORA_COLOMBIA).date()


# ----------------------------------------------------------------- utilidades
def _fecha(texto):
    try:
        return date.fromisoformat((texto or "").strip())
    except ValueError:
        return None


def _hora(texto):
    try:
        return datetime.strptime((texto or "").strip()[:5], "%H:%M").time()
    except ValueError:
        return None


def _texto(nombre, maximo):
    return request.form.get(nombre, "").replace("\r\n", "\n").strip()[:maximo]


def _nombre(fila):
    return f'{fila["nombre"]} {fila["apellido"]}'


def fase(acta):
    """preparacion | por_iniciar | en_plazo | vencida | cerrada"""
    if (acta["estado"] or "").lower() == "cerrada":
        return "cerrada"
    if not acta["enviada_en"]:
        return "preparacion"
    if acta["fecha_inicio_aportes"] and hoy() < acta["fecha_inicio_aportes"]:
        return "por_iniciar"
    if acta["fecha_cierre_aportes"] and hoy() > acta["fecha_cierre_aportes"]:
        return "vencida"
    return "en_plazo"


NOMBRES_FASE = {
    "preparacion": ("En preparación", "gris"), "por_iniciar": ("Aún no inicia", "amarillo"),
    "en_plazo": ("Recibiendo aportes", "azul"), "vencida": ("Plazo vencido", "rojo"),
    "cerrada": ("Cerrada", "verde"),
}


def notificar(cur, usuarios, acta_id, tipo, titulo, mensaje):
    """Deja el aviso a cada persona (menos a quien está haciendo la acción) y se lo manda al correo."""
    url = url_for("actas.ver", acta_id=acta_id)
    destinatarios = set(usuarios) - {session.get("usuario_id"), None}
    for usuario_id in destinatarios:
        cur.execute(
            "INSERT INTO notificaciones (usuario_id, acta_id, tipo, titulo, mensaje, url_destino) "
            "VALUES (%s,%s,%s,%s,%s,%s)",
            (usuario_id, acta_id, tipo, titulo[:180], mensaje, url),
        )
    correo.encolar(cur, destinatarios, titulo, mensaje, url)


def _acta(cur, acta_id, bloquear=False):
    cur.execute("SELECT * FROM actas WHERE id = %s" + (" FOR UPDATE" if bloquear else ""), (acta_id,))
    fila = cur.fetchone()
    if not fila:
        abort(404)
    return fila


def _invitados(cur, acta_id):
    cur.execute(
        """
        SELECT i.*, u.nombre, u.apellido, r.nombre AS rol
        FROM acta_invitados i
        JOIN usuarios u ON u.id = i.usuario_id
        JOIN roles r ON r.id = u.rol_id
        WHERE i.acta_id = %s
        ORDER BY u.apellido, u.nombre
        """,
        (acta_id,),
    )
    return cur.fetchall()


def _acceso(cur, acta_id, bloquear=False):
    """(acta, puede_gestionar, mi_fila). 403 si la persona no tiene que ver con el acta."""
    acta = _acta(cur, acta_id, bloquear)
    usuario_id = session["usuario_id"]
    gestiona = puede_gestionar(cur, acta, usuario_id)
    cur.execute("SELECT * FROM acta_invitados WHERE acta_id = %s AND usuario_id = %s", (acta_id, usuario_id))
    mia = cur.fetchone()
    if not gestiona and not mia:
        abort(403)
    return acta, gestiona, mia


def _lideres_de(cur, acta):
    """Quien creó el acta y los líderes de su ficha (a ellos les llegan las solicitudes)."""
    cur.execute(
        """
        SELECT DISTINCT ei.usuario_id FROM fichas f
        JOIN equipo_ficha ef ON ef.ficha_id = f.id
        JOIN equipo_integrantes ei ON ei.equipo_ejecutor_id = ef.equipo_ejecutor_id
        JOIN roles r ON r.id = ei.rol_id
        JOIN usuarios u ON u.id = ei.usuario_id AND u.activo
        WHERE f.numero = %s AND r.nombre ILIKE ANY(%s)
        """,
        (acta["ficha_numero"], PATRONES_LIDER),
    )
    return [f["usuario_id"] for f in cur.fetchall()] + [acta["creado_por"]]


def _etiqueta(acta):
    ficha = f' (ficha {acta["ficha_numero"]})' if acta["ficha_numero"] else ""
    return f'el acta N.º {acta["id"]} «{acta["nombre_comite"]}»{ficha}'


def _periodo(acta):
    return (f'del {acta["fecha_inicio_aportes"]:%d/%m/%Y} al {acta["fecha_cierre_aportes"]:%d/%m/%Y}'
            if acta["fecha_inicio_aportes"] and acta["fecha_cierre_aportes"] else "")


def _volver(acta_id, ancla=""):
    return redirect(url_for("actas.ver", acta_id=acta_id) + (f"#{ancla}" if ancla else ""))


# ------------------------------------------------------------------- archivos
def _leer_firma(campo):
    """Imagen de firma subida -> (bytes, mime) o None. Lanza ValueError si no sirve."""
    archivo = request.files.get(campo)
    if not archivo or not archivo.filename:
        return None
    _ext, mime, es_imagen, tamano = adj.validar_archivo(archivo)
    if not es_imagen:
        raise ValueError("la firma debe ser una imagen JPG o PNG.")
    if tamano > MAX_BYTES_FIRMA:
        raise ValueError("la firma pesa más de 2 MB.")
    return archivo.read(), mime


def _guardar_firma(cur, acta_id):
    try:
        firma = _leer_firma("firma")
    except ValueError as error:
        flash(f"No se guardó la firma: {error}", "error")
        return
    if firma:
        cur.execute("UPDATE acta_invitados SET firma = %s WHERE acta_id = %s AND usuario_id = %s",
                    (psycopg2.Binary(firma[0]), acta_id, session["usuario_id"]))


def _guardar_anexos(cur, acta_id):
    archivos = [a for a in request.files.getlist("anexos") if a and a.filename]
    if not archivos:
        return
    cur.execute("SELECT COUNT(*) AS n FROM actas_anexos WHERE acta_id = %s AND subido_por = %s",
                (acta_id, session["usuario_id"]))
    cuantos = cur.fetchone()["n"]
    for archivo in archivos:
        nombre = adj.nombre_para_mostrar(archivo)
        if cuantos >= adj.MAX_POR_PERSONA:
            flash(f"Solo puedes adjuntar {adj.MAX_POR_PERSONA} archivos por acta.", "error")
            break
        try:
            _ext, mime, _img, _tam = adj.validar_archivo(archivo)
        except ValueError as error:
            flash(f"No se adjuntó {nombre}: {error}", "error")
            continue
        cur.execute(
            "INSERT INTO actas_anexos (acta_id, nombre, tipo, contenido, subido_por) VALUES (%s,%s,%s,%s,%s)",
            (acta_id, nombre, mime, psycopg2.Binary(archivo.read()), session["usuario_id"]),
        )
        cuantos += 1


def _compromisos_del_formulario():
    filas = []
    columnas = zip(request.form.getlist("c_actividad"), request.form.getlist("c_fecha"),
                   request.form.getlist("c_responsable"))
    for actividad, fecha, responsable in list(columnas)[:MAX_FILAS]:
        actividad = " ".join(actividad.split())[:300]
        if not actividad:
            continue
        f = _fecha(fecha)
        filas.append({"actividad": actividad, "fecha": f.isoformat() if f else "",
                      "responsable": responsable.strip()[:150]})
    return filas


def _externos_del_formulario(anteriores):
    """Asistentes sin usuario en el aplicativo. Conserva la firma ya cargada de cada fila."""
    filas = []
    for clave in request.form.getlist("ext_clave")[:MAX_FILAS]:
        nombre = request.form.get(f"ext_nombre_{clave}", "").strip()[:150]
        if not nombre:
            continue
        previa = request.form.get(f"ext_previa_{clave}", "")
        firma = ""
        if previa.isdigit() and int(previa) < len(anteriores):
            firma = anteriores[int(previa)].get("firma") or ""
        try:
            nueva = _leer_firma(f"ext_firma_{clave}")
            if nueva:
                firma = {"base64": base64.b64encode(nueva[0]).decode(), "tipo": nueva[1]}
        except ValueError as error:
            flash(f"No se guardó la firma de {nombre}: {error}", "error")
        filas.append({
            "nombre": nombre,
            "dependencia": request.form.get(f"ext_dependencia_{clave}", "").strip()[:150],
            "aprueba": "no" if request.form.get(f"ext_aprueba_{clave}") == "no" else "si",
            "observacion": request.form.get(f"ext_observacion_{clave}", "").strip()[:500],
            "firma": firma,
        })
    return filas


# ---------------------------------------------------------- armado del acta
def compilar(cur, acta):
    """Une la información general con los aportes enviados (lo que va al PDF)."""
    personas = _invitados(cur, acta["id"])
    # Quien creó el acta va siempre y de primero; los demás, solo si enviaron su aporte.
    incluidos = sorted((p for p in personas if p["enviado_en"] or p["usuario_id"] == acta["creado_por"]),
                       key=lambda p: p["usuario_id"] != acta["creado_por"])
    desarrollo = [acta["desarrollo"] or ""]
    conclusiones = [acta["conclusiones"] or ""]
    compromisos, asistentes = [], []
    for p in incluidos:
        firma = {"base64": base64.b64encode(bytes(p["firma"])).decode()} if p["firma"] else ""
        if p["usuario_id"] != acta["creado_por"]:
            if p["desarrollo"]:
                desarrollo.append(f'Aporte de {_nombre(p)}:\n{p["desarrollo"]}')
            if p["conclusiones"]:
                conclusiones.append(f'Aporte de {_nombre(p)}:\n{p["conclusiones"]}')
        compromisos += [{**c, "firma": firma} for c in p["compromisos"] or []]
        asistentes.append({
            "nombre": _nombre(p), "dependencia": p["dependencia"] or p["rol"],
            "aprueba": {True: "si", False: "no"}.get(p["aprueba"], ""),
            "observacion": p["observaciones"] or "", "firma": firma,
        })
    asistentes += acta["asistentes_externos"] or []
    votos = [a["aprueba"] for a in asistentes if a["aprueba"]]
    if not votos:
        resultado = ""
    elif all(v == "si" for v in votos):
        resultado = "Aprobadas por todos"
    else:
        resultado = "Hay asistentes que no aprueban"
    return {
        "desarrollo": "\n\n".join(t for t in desarrollo if t),
        "conclusiones": "\n\n".join(t for t in conclusiones if t),
        "compromisos": compromisos, "asistentes": asistentes, "aprobacion_decisiones": resultado,
    }


def _construir_pdf(cur, acta):
    cur.execute("SELECT codigo, version FROM plantillas_formatos WHERE id = %s", (acta["plantilla_formato_id"],))
    plantilla = cur.fetchone()
    cur.execute("SELECT nombre, tipo, contenido FROM actas_anexos WHERE acta_id = %s ORDER BY id", (acta["id"],))
    anexos = cur.fetchall()
    partes = compilar(cur, acta)
    datos = pdf_gorf084.datos_desde_fila({**acta, **partes}, anexos)
    if _periodo(acta):
        cierre = (acta["cerrada_en"] or datetime.now(HORA_COLOMBIA)).astimezone(HORA_COLOMBIA)
        datos["periodo"] = f"{_periodo(acta)}. Cerrada el {cierre:%d/%m/%Y}."
    contenido = pdf_gorf084.generar_pdf(
        datos, codigo_formato=f'{plantilla["codigo"]} {plantilla["version"]}' if plantilla else None)
    return contenido, partes


# ------------------------------------------------------------ 1. crear acta
def _opciones_de_creacion(cur):
    usuario_id = session["usuario_id"]
    rol = datos_de_usuario(cur, usuario_id)["rol"]
    fichas = [] if es_rol_global(rol) else fichas_que_lidera(cur, usuario_id)
    if not fichas:   # global, o líder que todavía no tiene equipo cargado
        cur.execute("SELECT numero FROM fichas ORDER BY numero")
        fichas = [f["numero"] for f in cur.fetchall()] or FICHAS_POR_DEFECTO
    return fichas


def _personas_disponibles(cur):
    """Usuarios activos, con las fichas de cuyo equipo ejecutor hacen parte."""
    cur.execute(
        """
        SELECT u.id, u.nombre, u.apellido, r.nombre AS rol,
               COALESCE(ARRAY_AGG(DISTINCT f.numero) FILTER (WHERE f.numero IS NOT NULL), '{}') AS fichas
        FROM usuarios u
        JOIN roles r ON r.id = u.rol_id
        LEFT JOIN equipo_integrantes ei ON ei.usuario_id = u.id
        LEFT JOIN equipo_ficha ef ON ef.equipo_ejecutor_id = ei.equipo_ejecutor_id
        LEFT JOIN fichas f ON f.id = ef.ficha_id
        WHERE u.activo
        GROUP BY u.id, u.nombre, u.apellido, r.nombre
        ORDER BY u.apellido, u.nombre
        """
    )
    return cur.fetchall()


def _ids_elegidos(cur):
    pedidos = [int(x) for x in request.form.getlist("personas") if x.isdigit()]
    cur.execute("SELECT id FROM usuarios WHERE activo AND id = ANY(%s)", (pedidos,))
    return {f["id"] for f in cur.fetchall()}


def _error_de_periodo(inicio, cierre):
    if not inicio or not cierre:
        return "Escribe desde qué fecha y hasta qué fecha estará abierta el acta."
    if cierre < inicio:
        return "La fecha de cierre no puede ser anterior a la de inicio."
    if cierre < hoy():
        return "La fecha de cierre no puede estar en el pasado."
    return ""


@actas_bp.route("/actas/nueva", methods=["GET", "POST"])
@creacion_requerida
def nueva():
    usuario_id = session["usuario_id"]
    with transaccion() as cur:
        fichas = _opciones_de_creacion(cur)
        cur.execute("SELECT id FROM plantillas_formatos WHERE vigente")
        plantilla = cur.fetchone()

        if request.method == "POST":
            ficha = request.form.get("ficha", "")
            nombre = " ".join(request.form.get("nombre_comite", "").split())[:200]
            inicio = _fecha(request.form.get("fecha_inicio_aportes"))
            cierre = _fecha(request.form.get("fecha_cierre_aportes"))
            elegidos = _ids_elegidos(cur) - {usuario_id}
            error = ""
            if not plantilla:     # VAL-022
                error = "No hay una plantilla PDF vigente. Pide al administrador que cargue una."
            elif ficha not in fichas:
                error = "Selecciona una de tus fichas."
            elif not nombre:
                error = "Escribe el nombre de la reunión."
            elif not elegidos:
                error = "Selecciona al menos una persona."
            else:
                error = _error_de_periodo(inicio, cierre)
            if not error:
                cur.execute(
                    "INSERT INTO actas (nombre_comite, ficha_numero, fecha_inicio_aportes, fecha_cierre_aportes, "
                    "creado_por, estado, plantilla_formato_id) VALUES (%s,%s,%s,%s,%s,'abierta',%s) RETURNING *",
                    (nombre, ficha, inicio, cierre, usuario_id, plantilla["id"]),
                )
                acta = cur.fetchone()
                for persona in elegidos | {usuario_id}:
                    cur.execute("INSERT INTO acta_invitados (acta_id, usuario_id) VALUES (%s,%s)",
                                (acta["id"], persona))
                notificar(cur, elegidos, acta["id"], "acta_agregado",
                          f"Te agregaron a la ficha {ficha}, acta N.º {acta['id']}",
                          f"{session['nombre']} te agregó a {_etiqueta(acta)}, abierta {_periodo(acta)}. "
                          "Te avisaremos cuando puedas hacer tu aporte.")
            if error:
                flash(error, "error")
            else:
                registrar_evento("crear_acta", "Actas", f"Creó el acta {acta['id']}", acta["id"])
                flash("Acta creada y personas notificadas. Ahora diligencia la información general.", "ok")
                return redirect(url_for("actas.general", acta_id=acta["id"]))

        personas = [p for p in _personas_disponibles(cur) if p["id"] != usuario_id]

    return render_template("acta_nueva.html", fichas=fichas, personas=personas, hay_plantilla=bool(plantilla),
                           hoy=hoy(), en_una_semana=hoy() + timedelta(days=7))


@actas_bp.route("/actas/<int:acta_id>/personas", methods=["POST"])
@login_requerido
def cambiar_personas(acta_id):
    """Ajusta el periodo y las personas mientras el acta está abierta."""
    with transaccion() as cur:
        acta, gestiona, _ = _acceso(cur, acta_id, bloquear=True)
        if not gestiona:
            abort(403)
        if fase(acta) == "cerrada":
            flash("El acta está cerrada. Reábrela para cambiarla.", "error")
            return _volver(acta_id)
        inicio = _fecha(request.form.get("fecha_inicio_aportes"))
        cierre = _fecha(request.form.get("fecha_cierre_aportes"))
        fechas_cambiaron = (inicio, cierre) != (acta["fecha_inicio_aportes"], acta["fecha_cierre_aportes"])
        error = _error_de_periodo(inicio, cierre) if fechas_cambiaron else ""
        if error:
            flash(error, "error")
            return _volver(acta_id, "personas")
        cur.execute("UPDATE actas SET fecha_inicio_aportes = %s, fecha_cierre_aportes = %s "
                    "WHERE id = %s RETURNING *", (inicio, cierre, acta_id))
        acta = cur.fetchone()

        actuales = {p["usuario_id"]: p for p in _invitados(cur, acta_id)}
        elegidos = _ids_elegidos(cur) | {acta["creado_por"]}
        nuevos = elegidos - set(actuales)
        for persona in nuevos:
            cur.execute("INSERT INTO acta_invitados (acta_id, usuario_id) VALUES (%s,%s)", (acta_id, persona))
        # Quien ya envió su aporte no se puede quitar: se perdería su trabajo.
        quitar = [u for u, p in actuales.items() if u not in elegidos and not p["enviado_en"]]
        cur.execute("DELETE FROM acta_invitados WHERE acta_id = %s AND usuario_id = ANY(%s)", (acta_id, quitar))

        notificar(cur, nuevos, acta_id, "acta_agregado",
                  f"Te agregaron al acta N.º {acta_id}",
                  f"{session['nombre']} te agregó a {_etiqueta(acta)}, abierta {_periodo(acta)}."
                  + (" Ya puedes hacer tu aporte desde Compromisos." if acta["enviada_en"] else ""))
        if fechas_cambiaron:
            notificar(cur, set(actuales) & elegidos, acta_id, "acta_fechas",
                      f"Cambiaron las fechas del acta N.º {acta_id}",
                      f"Ahora {_etiqueta(acta)} está abierta {_periodo(acta)}.")
    registrar_evento("editar_personas_acta", "Actas", f"Actualizó personas o fechas del acta {acta_id}", acta_id)
    flash("Personas y fechas actualizadas.", "ok")
    return _volver(acta_id, "personas")


# ------------------------------------------------- 2. información general
@actas_bp.route("/actas/<int:acta_id>/general", methods=["GET", "POST"])
@login_requerido
def general(acta_id):
    with transaccion() as cur:
        acta, gestiona, mia = _acceso(cur, acta_id, bloquear=request.method == "POST")
        if not gestiona:
            abort(403)
        if fase(acta) == "cerrada":
            flash("El acta está cerrada. Reábrela para cambiarla.", "error")
            return _volver(acta_id)

        if request.method == "GET":
            personas = _invitados(cur, acta_id)
            creador = next((p for p in personas if p["usuario_id"] == acta["creado_por"]), None)
            cur.execute("SELECT id, nombre FROM actas_anexos WHERE acta_id = %s ORDER BY id", (acta_id,))
            return render_template(
                "acta_general.html", acta=acta, mia=mia, nombres=[_nombre(p) for p in personas],
                compromisos=(creador["compromisos"] if creador else []),
                externos=acta["asistentes_externos"] or [], anexos=cur.fetchall(), accept=adj.ACCEPT_HTML)

        valores = {campo: _texto(campo, largo) for campo, largo in CAMPOS_GENERALES.items()}
        valores["fecha"] = _fecha(request.form.get("fecha"))
        valores["hora_inicio"] = _hora(request.form.get("hora_inicio"))
        valores["hora_fin"] = _hora(request.form.get("hora_fin"))
        valores["asistentes_externos"] = json.dumps(_externos_del_formulario(acta["asistentes_externos"] or []))
        asignaciones = ", ".join(f"{columna} = %({columna})s" for columna in valores)
        cur.execute(f"UPDATE actas SET {asignaciones} WHERE id = %(id)s RETURNING *", {**valores, "id": acta_id})
        acta = cur.fetchone()
        cur.execute("UPDATE acta_invitados SET compromisos = %s WHERE acta_id = %s AND usuario_id = %s",
                    (json.dumps(_compromisos_del_formulario()), acta_id, acta["creado_por"]))
        if mia:
            cur.execute(
                "UPDATE acta_invitados SET dependencia = %s, aprueba = %s, observaciones = %s "
                "WHERE acta_id = %s AND usuario_id = %s",
                (_texto("dependencia", 150), request.form.get("aprueba") != "no",
                 _texto("observaciones", 500), acta_id, session["usuario_id"]))
            _guardar_firma(cur, acta_id)
        _guardar_anexos(cur, acta_id)

        if request.form.get("accion") != "enviar":
            flash("Borrador guardado.", "ok")
            return redirect(url_for("actas.general", acta_id=acta_id))

        faltan = [etiqueta for campo, etiqueta in OBLIGATORIOS.items() if not acta[campo]]
        if acta["hora_inicio"] and acta["hora_fin"] and acta["hora_fin"] <= acta["hora_inicio"]:
            faltan.append("una hora de fin posterior a la de inicio")
        if faltan:
            flash("Se guardó el borrador, pero para enviar falta: " + ", ".join(faltan) + ".", "error")
            return redirect(url_for("actas.general", acta_id=acta_id))

        primera_vez = not acta["enviada_en"]
        if primera_vez:
            cur.execute("UPDATE actas SET enviada_en = NOW() WHERE id = %s", (acta_id,))
            notificar(cur, [p["usuario_id"] for p in _invitados(cur, acta_id)], acta_id, "acta_pendiente",
                      f"Haz tu aporte al acta N.º {acta_id}",
                      f"{session['nombre']} envió {_etiqueta(acta)}. Diligencia tu aporte {_periodo(acta)}. "
                      "La encuentras en Compromisos.")
    if primera_vez:
        registrar_evento("enviar_acta", "Actas", f"Envió a aportes el acta {acta_id}", acta_id)
        flash("Acta enviada. Las personas agregadas ya recibieron la notificación.", "ok")
    else:
        flash("Información general actualizada.", "ok")
    return _volver(acta_id)


# ------------------------------------------------------------- ver el acta
@actas_bp.route("/actas/<int:acta_id>")
@login_requerido
def ver(acta_id):
    with transaccion() as cur:
        acta, gestiona, mia = _acceso(cur, acta_id)
        personas = _invitados(cur, acta_id)
        cur.execute(
            "SELECT s.*, u.nombre, u.apellido FROM solicitudes_reapertura s "
            "JOIN usuarios u ON u.id = s.solicitante_id WHERE s.acta_id = %s ORDER BY s.id DESC", (acta_id,))
        solicitudes = cur.fetchall()
        cur.execute("SELECT id, nombre, subido_por FROM actas_anexos WHERE acta_id = %s ORDER BY id", (acta_id,))
        anexos = cur.fetchall()
        cur.execute("SELECT nombre, apellido FROM usuarios WHERE id = %s", (acta["creado_por"],))
        creador = cur.fetchone()
        disponibles = _personas_disponibles(cur) if gestiona else []

    momento = fase(acta)
    otros = [p for p in personas if p["usuario_id"] != acta["creado_por"]]
    pendientes = [p for p in otros if not p["enviado_en"]]
    abiertas = [s for s in solicitudes if s["estado"] == "pendiente"]
    mis_solicitudes = [s for s in solicitudes if s["solicitante_id"] == session["usuario_id"]]
    soy_creador = session["usuario_id"] == acta["creado_por"]
    puede_aportar = bool(mia and not soy_creador and not mia["enviado_en"]
                         and momento in ("por_iniciar", "en_plazo", "vencida"))
    motivo_no_cierra = ""
    if momento == "preparacion":
        motivo_no_cierra = "Primero envía el acta a las personas."
    elif abiertas:
        motivo_no_cierra = "Responde las solicitudes de cambio pendientes."
    elif pendientes and momento != "vencida":
        motivo_no_cierra = (f"Faltan {len(pendientes)} aporte(s). Podrás cerrar cuando lleguen todos "
                            "o cuando venza el plazo.")
    return render_template(
        "acta_detalle.html", acta=acta, fase=momento, nombre_fase=NOMBRES_FASE[momento], gestiona=gestiona,
        mia=mia, soy_creador=soy_creador, personas=personas, otros=otros, pendientes=pendientes,
        solicitudes=abiertas, mis_solicitudes=mis_solicitudes, anexos=anexos,
        creador=_nombre(creador) if creador else "—", disponibles=disponibles,
        elegidos={p["usuario_id"] for p in personas}, puede_aportar=puede_aportar,
        puede_pedir=bool(mia and not soy_creador and momento != "preparacion"
                         and (mia["enviado_en"] or momento in ("vencida", "cerrada"))
                         and not any(s["estado"] == "pendiente" for s in mis_solicitudes)),
        motivo_no_cierra=motivo_no_cierra, accept=adj.ACCEPT_HTML, hoy=hoy())


# ---------------------------------------------------------------- 3. aportes
@actas_bp.route("/actas/<int:acta_id>/aporte", methods=["POST"])
@login_requerido
def aportar(acta_id):
    usuario_id = session["usuario_id"]
    enviar = request.form.get("accion") == "enviar"
    with transaccion() as cur:
        acta, _gestiona, mia = _acceso(cur, acta_id, bloquear=True)
        momento = fase(acta)
        if not mia or usuario_id == acta["creado_por"]:
            abort(403)
        if momento in ("preparacion", "cerrada") or mia["enviado_en"]:
            flash("Tu aporte ya no se puede modificar. Puedes solicitar un cambio al líder.", "error")
            return _volver(acta_id, "aporte")
        desarrollo, conclusiones = _texto("desarrollo", MAX_TEXTO), _texto("conclusiones", MAX_TEXTO)
        voto = {"si": True, "no": False}.get(request.form.get("aprueba"))
        cur.execute(
            "UPDATE acta_invitados SET dependencia = %s, desarrollo = %s, conclusiones = %s, compromisos = %s, "
            "aprueba = %s, observaciones = %s WHERE acta_id = %s AND usuario_id = %s",
            (_texto("dependencia", 150), desarrollo, conclusiones, json.dumps(_compromisos_del_formulario()),
             voto, _texto("observaciones", 500), acta_id, usuario_id))
        _guardar_firma(cur, acta_id)
        _guardar_anexos(cur, acta_id)

        problema = ""
        if enviar:
            if momento == "por_iniciar":
                problema = f"Podrás enviarlo desde el {acta['fecha_inicio_aportes']:%d/%m/%Y}."
            elif momento == "vencida":
                problema = "El plazo venció. Solicita al líder que lo amplíe."
            elif not desarrollo:
                problema = "Escribe tu aporte al desarrollo."
            elif voto is None:
                problema = "Indica si apruebas las decisiones."
        if not enviar or problema:
            flash(f"Se guardó tu borrador. {problema}".strip(), "error" if problema else "ok")
            return _volver(acta_id, "aporte")

        cur.execute("UPDATE acta_invitados SET enviado_en = NOW() WHERE acta_id = %s AND usuario_id = %s",
                    (acta_id, usuario_id))
        cur.execute("SELECT COUNT(*) AS n FROM acta_invitados "
                    "WHERE acta_id = %s AND usuario_id <> %s AND enviado_en IS NULL",
                    (acta_id, acta["creado_por"]))
        if cur.fetchone()["n"]:
            notificar(cur, [acta["creado_por"]], acta_id, "aporte_recibido",
                      f"Llegó un aporte al acta N.º {acta_id}",
                      f"{session['nombre']} envió su aporte a {_etiqueta(acta)}.")
        else:
            notificar(cur, _lideres_de(cur, acta), acta_id, "aportes_completos",
                      f"Llegaron todos los aportes del acta N.º {acta_id}",
                      f"Ya puedes cerrar {_etiqueta(acta)} y descargar el PDF.")
    registrar_evento("enviar_aporte", "Actas", f"Envió su aporte al acta {acta_id}", acta_id)
    flash("Tu aporte fue enviado.", "ok")
    return _volver(acta_id, "aporte")


# ----------------------------------------------------- correcciones y reapertura
@actas_bp.route("/actas/<int:acta_id>/solicitudes", methods=["POST"])
@login_requerido
def pedir_cambio(acta_id):
    motivo = _texto("motivo", 1000)
    with transaccion() as cur:
        acta, _gestiona, mia = _acceso(cur, acta_id, bloquear=True)
        if not mia or session["usuario_id"] == acta["creado_por"] or fase(acta) == "preparacion":
            abort(403)
        cur.execute("SELECT 1 FROM solicitudes_reapertura WHERE acta_id = %s AND solicitante_id = %s "
                    "AND estado = 'pendiente'", (acta_id, session["usuario_id"]))
        if cur.fetchone():
            flash("Ya tienes una solicitud esperando respuesta.", "error")
        elif not motivo:
            flash("Escribe qué necesitas cambiar.", "error")
        else:
            cur.execute("INSERT INTO solicitudes_reapertura (acta_id, solicitante_id, motivo) VALUES (%s,%s,%s)",
                        (acta_id, session["usuario_id"], motivo))
            notificar(cur, _lideres_de(cur, acta), acta_id, "solicitud_cambio",
                      f"Piden un cambio en el acta N.º {acta_id}",
                      f"{session['nombre']} pide cambiar {_etiqueta(acta)}: {motivo}")
            flash("Tu mensaje fue enviado al líder del acta.", "ok")
    return _volver(acta_id, "cambios")


def _reabrir(cur, acta, nueva_fecha):
    """Deja el acta abierta otra vez y con plazo vigente."""
    cierre = nueva_fecha or acta["fecha_cierre_aportes"]
    if not cierre or cierre < hoy():
        cierre = hoy() + timedelta(days=2)
    cur.execute("UPDATE actas SET estado = 'abierta', cerrada_en = NULL, pdf_ruta = NULL, "
                "fecha_cierre_aportes = %s WHERE id = %s RETURNING *", (cierre, acta["id"]))
    return cur.fetchone()


@actas_bp.route("/actas/<int:acta_id>/solicitudes/<int:solicitud_id>", methods=["POST"])
@login_requerido
def responder_solicitud(acta_id, solicitud_id):
    aprobar = request.form.get("decision") == "aprobar"
    nota = _texto("observacion", 500)
    with transaccion() as cur:
        acta, gestiona, _ = _acceso(cur, acta_id, bloquear=True)
        if not gestiona:
            abort(403)
        cur.execute("UPDATE solicitudes_reapertura SET estado = %s, revisado_por = %s, revisado_en = NOW(), "
                    "observacion_revision = %s WHERE id = %s AND acta_id = %s AND estado = 'pendiente' "
                    "RETURNING solicitante_id",
                    ("aprobada" if aprobar else "rechazada", session["usuario_id"], nota, solicitud_id, acta_id))
        fila = cur.fetchone()
        if not fila:
            flash("Esa solicitud ya fue respondida.", "error")
            return _volver(acta_id)
        if aprobar:
            acta = _reabrir(cur, acta, _fecha(request.form.get("nueva_fecha_cierre")))
            cur.execute("UPDATE acta_invitados SET enviado_en = NULL WHERE acta_id = %s AND usuario_id = %s",
                        (acta_id, fila["solicitante_id"]))
        mensaje = (f"Ya puedes corregir tu aporte en {_etiqueta(acta)} hasta el "
                   f"{acta['fecha_cierre_aportes']:%d/%m/%Y} y volver a enviarlo."
                   if aprobar else f"No se reabrió tu aporte en {_etiqueta(acta)}.")
        notificar(cur, [fila["solicitante_id"]], acta_id, "solicitud_respondida",
                  f"{'Aprobaron' if aprobar else 'Rechazaron'} tu cambio en el acta N.º {acta_id}",
                  mensaje + (f" Nota: {nota}" if nota else ""))
    registrar_evento("responder_solicitud", "Actas",
                     f"{'Aprobó' if aprobar else 'Rechazó'} una solicitud de cambio del acta {acta_id}", acta_id)
    flash("Solicitud respondida.", "ok")
    return _volver(acta_id)


@actas_bp.route("/actas/<int:acta_id>/reabrir", methods=["POST"])
@login_requerido
def reabrir(acta_id):
    with transaccion() as cur:
        acta, gestiona, _ = _acceso(cur, acta_id, bloquear=True)
        if not gestiona:
            abort(403)
        if fase(acta) != "cerrada":
            return _volver(acta_id)
        acta = _reabrir(cur, acta, None)
        notificar(cur, [p["usuario_id"] for p in _invitados(cur, acta_id)], acta_id, "acta_reabierta",
                  f"Se reabrió el acta N.º {acta_id}",
                  f"{session['nombre']} reabrió {_etiqueta(acta)}. Si necesitas corregir tu aporte, solicítalo.")
    registrar_evento("reabrir_acta", "Actas", f"Reabrió el acta {acta_id}", acta_id)
    flash("Acta reabierta. Cuando termines los cambios, vuelve a cerrarla.", "ok")
    return _volver(acta_id)


# ------------------------------------------------------------------ 4. cierre
@actas_bp.route("/actas/<int:acta_id>/cerrar", methods=["POST"])
@login_requerido
def cerrar(acta_id):
    ruta = os.path.join(PDF_DIR, f"acta_{acta_id}.pdf")
    with transaccion() as cur:
        acta, gestiona, _ = _acceso(cur, acta_id, bloquear=True)
        if not gestiona:
            abort(403)
        momento = fase(acta)
        if momento in ("preparacion", "cerrada"):
            flash("El acta no se puede cerrar en este momento.", "error")
            return _volver(acta_id)
        cur.execute("SELECT 1 FROM solicitudes_reapertura WHERE acta_id = %s AND estado = 'pendiente'", (acta_id,))
        if cur.fetchone():
            flash("Responde primero las solicitudes de cambio pendientes.", "error")
            return _volver(acta_id)
        sin_llenar = [etiqueta for campo, etiqueta in OBLIGATORIOS.items() if not acta[campo]]
        if sin_llenar:
            flash("Antes de cerrar completa la información general: " + ", ".join(sin_llenar) + ".", "error")
            return _volver(acta_id)
        personas = _invitados(cur, acta_id)
        if momento != "vencida" and any(
                not p["enviado_en"] and p["usuario_id"] != acta["creado_por"] for p in personas):
            flash("Todavía faltan aportes y el plazo no ha vencido.", "error")
            return _volver(acta_id)

        cur.execute("UPDATE actas SET estado = 'cerrada', cerrada_en = NOW() WHERE id = %s RETURNING *",
                    (acta_id,))
        acta = cur.fetchone()
        contenido, partes = _construir_pdf(cur, acta)
        with open(ruta, "wb") as archivo:
            archivo.write(contenido)
        # Compromisos y asistentes quedan en `actas` para las secciones y los reportes.
        cur.execute("UPDATE actas SET pdf_ruta = %s, compromisos = %s, asistentes = %s, "
                    "aprobacion_decisiones = %s WHERE id = %s",
                    (ruta, json.dumps(partes["compromisos"]), json.dumps(partes["asistentes"]),
                     partes["aprobacion_decisiones"], acta_id))
        notificar(cur, [p["usuario_id"] for p in personas] + [acta["creado_por"]], acta_id, "acta_cerrada",
                  f"Se cerró el acta N.º {acta_id}", f"{session['nombre']} cerró {_etiqueta(acta)}.")
    registrar_evento("cerrar_acta", "Actas", f"Cerró el acta {acta_id}", acta_id)
    flash("Acta cerrada. Ya puedes descargar el PDF final.", "ok")
    return _volver(acta_id)


# ------------------------------------------------------------------ descargas
def _enviar_binario(contenido_o_ruta, nombre, tipo):
    origen = io.BytesIO(contenido_o_ruta) if isinstance(contenido_o_ruta, bytes) else contenido_o_ruta
    respuesta = send_file(origen, as_attachment=True, download_name=nombre, mimetype=tipo)
    respuesta.headers["Cache-Control"] = "private, no-store"
    respuesta.headers["X-Content-Type-Options"] = "nosniff"
    return respuesta


@actas_bp.route("/api/actas/<int:acta_id>/pdf")
@login_requerido
def descargar_pdf(acta_id):
    with transaccion() as cur:
        acta = _acta(cur, acta_id)
        if not puede_gestionar(cur, acta, session["usuario_id"]):
            abort(403)
        cur.execute("SELECT 1 FROM acta_invitados WHERE acta_id = %s LIMIT 1", (acta_id,))
        con_flujo = cur.fetchone() is not None
        if con_flujo and fase(acta) != "cerrada":
            flash("El PDF final se genera al cerrar el acta.", "error")
            return _volver(acta_id)
        # El PDF guardado es la instantánea del acta al cerrarla (RF-014).
        ruta = acta["pdf_ruta"]
        if ruta and os.path.isfile(ruta):
            return _enviar_binario(ruta, f"acta_{acta_id}.pdf", "application/pdf")
        if con_flujo:
            contenido, _ = _construir_pdf(cur, acta)
        else:   # actas creadas antes de este flujo
            cur.execute("SELECT nombre, tipo, contenido FROM actas_anexos WHERE acta_id = %s ORDER BY id",
                        (acta_id,))
            contenido = pdf_gorf084.generar_pdf(pdf_gorf084.datos_desde_fila(acta, cur.fetchall()))
    return _enviar_binario(contenido, f"acta_{acta_id}.pdf", "application/pdf")


@actas_bp.route("/api/actas/<int:acta_id>/anexos/<int:anexo_id>")
@login_requerido
def descargar_anexo(acta_id, anexo_id):
    with transaccion() as cur:
        _acceso(cur, acta_id)
        cur.execute("SELECT nombre, tipo, contenido FROM actas_anexos WHERE id = %s AND acta_id = %s",
                    (anexo_id, acta_id))
        fila = cur.fetchone()
    if not fila:
        abort(404)
    return _enviar_binario(bytes(fila["contenido"]), fila["nombre"] or "anexo",
                           fila["tipo"] or "application/octet-stream")


@actas_bp.route("/actas/<int:acta_id>/anexos/<int:anexo_id>/eliminar", methods=["POST"])
@login_requerido
def eliminar_anexo(acta_id, anexo_id):
    with transaccion() as cur:
        acta, gestiona, mia = _acceso(cur, acta_id, bloquear=True)
        cur.execute("SELECT subido_por FROM actas_anexos WHERE id = %s AND acta_id = %s", (anexo_id, acta_id))
        fila = cur.fetchone()
        if not fila:
            abort(404)
        propio = (fila["subido_por"] == session["usuario_id"] and mia and not mia["enviado_en"])
        if fase(acta) == "cerrada" or not (gestiona or propio):
            abort(403)
        cur.execute("DELETE FROM actas_anexos WHERE id = %s", (anexo_id,))
    flash("Archivo eliminado.", "ok")
    return _volver(acta_id, "anexos")
