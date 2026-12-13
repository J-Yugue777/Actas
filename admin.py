"""Panel y operaciones exclusivas del rol Administrador."""
from functools import wraps
import io
import re
import hashlib
from werkzeug.utils import secure_filename
from flask import send_file
import psycopg2
from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, session, url_for
from db import transaccion
from seguridad import login_requerido
from auditoria import registrar_evento

admin_bp = Blueprint('admin', __name__)
MAX_PLANTILLA_PDF = 15 * 1024 * 1024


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


@admin_bp.route('/admin/plantillas')
@admin_requerido
def plantillas():
    """Historial de versiones PDF y selección de la plantilla vigente."""
    with transaccion() as cur:
        cur.execute("""SELECT p.id, p.codigo, p.version, p.nombre_archivo, p.vigente,
                            p.creado_en, p.paginas, COALESCE(u.nombre || ' ' || u.apellido, 'Administrador') AS creado_por
                     FROM plantillas_formatos p
                     LEFT JOIN usuarios u ON u.id=p.usuario_id
                     ORDER BY p.creado_en DESC, p.id DESC""")
        versiones = cur.fetchall()
    return render_template('plantillas.html', versiones=versiones)


@admin_bp.route('/admin/plantillas', methods=['POST'])
@admin_requerido
def cargar_plantilla():
    """Registra una versión nueva. No reemplaza ni elimina versiones anteriores."""
    codigo = request.form.get('codigo', '').strip().upper()
    version = request.form.get('version', '').strip()
    archivo = request.files.get('archivo_pdf')

    # VAL-023: código y versión son obligatorios.
    if not codigo or not version:
        flash('Debes escribir el código y la versión del formato.', 'error')
        return redirect(url_for('admin.plantillas'))
    if len(codigo) > 40 or len(version) > 20 or not re.fullmatch(r'[A-Za-z0-9._/-]+', version):
        flash('El código o la versión tienen un formato no válido.', 'error')
        return redirect(url_for('admin.plantillas'))
    if not archivo or not archivo.filename:
        flash('Selecciona el archivo PDF de la plantilla.', 'error')
        return redirect(url_for('admin.plantillas'))
    nombre = secure_filename(archivo.filename) or 'plantilla.pdf'
    if not nombre.lower().endswith('.pdf'):
        flash('Solo se permiten archivos PDF.', 'error')
        return redirect(url_for('admin.plantillas'))
    contenido = archivo.read(MAX_PLANTILLA_PDF + 1)
    if len(contenido) > MAX_PLANTILLA_PDF:
        flash('El PDF supera el límite permitido de 15 MB.', 'error')
        return redirect(url_for('admin.plantillas'))
    if not contenido.startswith(b'%PDF-'):
        flash('El archivo seleccionado no parece ser un PDF válido.', 'error')
        return redirect(url_for('admin.plantillas'))
    try:
        # pypdf es la biblioteca declarada en requirements.txt. Se lee desde
        # memoria para no depender de rutas temporales ni del nombre del archivo.
        from pypdf import PdfReader
        lector = PdfReader(io.BytesIO(contenido), strict=False)

        # Detecta PDF cifrados antes de acceder a sus páginas. Algunos PDF
        # protegidos permiten abrirse con contraseña vacía; esos también se
        # aceptan si pypdf puede leerlos sin solicitar una contraseña.
        if lector.is_encrypted:
            try:
                desencriptado = lector.decrypt('')
            except Exception:
                desencriptado = 0
            if not desencriptado:
                raise ValueError('El PDF está protegido con contraseña.')

        paginas_pdf = len(lector.pages)
        if paginas_pdf < 1:
            raise ValueError('El PDF no contiene páginas.')

        # Fuerza la lectura de cada página, no solamente de la primera.
        for pagina in lector.pages:
            _ = pagina.mediabox

    except ImportError:
        current_app.logger.exception(
            'No está instalada la dependencia pypdf al cargar la plantilla %s', nombre
        )
        flash('No está instalada la librería pypdf. Activa el entorno virtual y ejecuta: pip install -r requirements.txt', 'error')
        return redirect(url_for('admin.plantillas'))
    except Exception as error:
        current_app.logger.exception(
            'No se pudo leer el PDF de plantilla %s (%s bytes)', nombre, len(contenido)
        )
        flash(f'No se pudo leer el PDF: {type(error).__name__}: {str(error)[:220]}', 'error')
        return redirect(url_for('admin.plantillas'))

    try:
        with transaccion() as cur:
            cur.execute("""INSERT INTO plantillas_formatos
                (codigo, version, nombre_archivo, archivo_pdf, vigente, usuario_id, sha256, paginas)
                VALUES (%s, %s, %s, %s, FALSE, %s, %s, %s) RETURNING id""",
                (codigo, version, nombre, psycopg2.Binary(contenido), session['usuario_id'],
                 hashlib.sha256(contenido).hexdigest(), paginas_pdf))
            nuevo_id = cur.fetchone()['id']
            # La nueva versión queda vigente en una sola transacción.
            cur.execute('UPDATE plantillas_formatos SET vigente=FALSE WHERE id<>%s', (nuevo_id,))
            cur.execute('UPDATE plantillas_formatos SET vigente=TRUE WHERE id=%s', (nuevo_id,))
        registrar_evento('cargar_plantilla', 'Plantillas',
                         f'Registró y activó {codigo} versión {version}', nuevo_id)
        flash(f'Plantilla {codigo} versión {version} cargada y activada.', 'ok')
    except psycopg2.errors.UniqueViolation:
        current_app.logger.warning('Intento de cargar plantilla duplicada: %s %s', codigo, version)
        flash(f'Ya existe una plantilla con el código {codigo} y la versión {version}. Cambia la versión o consulta el historial.', 'error')
    except psycopg2.Error as error:
        current_app.logger.exception('No se pudo guardar la nueva plantilla (%s, %s)', codigo, version)
        flash(f'PostgreSQL no pudo guardar la plantilla: {error.pgerror or str(error).splitlines()[0]}. Revisa el registro de la aplicación.', 'error')
    except Exception:
        current_app.logger.exception('Error inesperado al guardar la plantilla (%s, %s)', codigo, version)
        flash('Ocurrió un error inesperado al guardar la plantilla. Revisa la terminal donde ejecutas Flask.', 'error')
    return redirect(url_for('admin.plantillas'))


@admin_bp.route('/admin/plantillas/<int:plantilla_id>/activar', methods=['POST'])
@admin_requerido
def activar_plantilla(plantilla_id):
    try:
        with transaccion() as cur:
            cur.execute('SELECT id, codigo, version FROM plantillas_formatos WHERE id=%s FOR UPDATE',
                        (plantilla_id,))
            plantilla = cur.fetchone()
            if not plantilla:
                abort(404)
            cur.execute('UPDATE plantillas_formatos SET vigente=FALSE WHERE vigente=TRUE')
            cur.execute('UPDATE plantillas_formatos SET vigente=TRUE WHERE id=%s', (plantilla_id,))
        registrar_evento('activar_plantilla', 'Plantillas',
                         f'Activó {plantilla["codigo"]} versión {plantilla["version"]}', plantilla_id)
        flash('La versión seleccionada ahora es la plantilla vigente.', 'ok')
    except psycopg2.Error:
        current_app.logger.exception('No se pudo activar la plantilla')
        flash('No se pudo activar la plantilla.', 'error')
    return redirect(url_for('admin.plantillas'))


@admin_bp.route('/admin/plantillas/<int:plantilla_id>/vista-previa')
@admin_requerido
def vista_previa_plantilla(plantilla_id):
    with transaccion() as cur:
        cur.execute('SELECT nombre_archivo, archivo_pdf FROM plantillas_formatos WHERE id=%s',
                    (plantilla_id,))
        fila = cur.fetchone()
    if not fila:
        abort(404)
    respuesta = send_file(io.BytesIO(bytes(fila['archivo_pdf'])), mimetype='application/pdf',
                          as_attachment=False, download_name=fila['nombre_archivo'])
    respuesta.headers['Cache-Control'] = 'private, no-store'
    respuesta.headers['X-Content-Type-Options'] = 'nosniff'
    return respuesta


@admin_bp.route('/admin/plantillas/<int:plantilla_id>/pdf')
@admin_requerido
def descargar_plantilla(plantilla_id):
    with transaccion() as cur:
        cur.execute('SELECT nombre_archivo, archivo_pdf FROM plantillas_formatos WHERE id=%s',
                    (plantilla_id,))
        fila = cur.fetchone()
    if not fila:
        abort(404)
    respuesta = send_file(io.BytesIO(bytes(fila['archivo_pdf'])), mimetype='application/pdf',
                          as_attachment=True, download_name=fila['nombre_archivo'])
    respuesta.headers['Cache-Control'] = 'private, no-store'
    return respuesta
