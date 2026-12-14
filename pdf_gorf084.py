"""
PDF del acta con el formato GOR-F-084 V02: el mismo diseño del Word "Acta de cierre".

Logo del SENA arriba, un solo cuadro con bordes (título, nombre de la reunión,
ciudad y fecha, horas, lugar, regional, agenda, objetivos, desarrollo y
conclusiones), luego COMPROMISOS, ASISTENTES Y APROBACIÓN DE DECISIONES y
ANEXOS, y el código del formato al pie de cada página.

Entrada: un diccionario con los datos del acta tal como llegan del formulario
(acta.html) o como quedan en la tabla `actas` (ver `datos_desde_fila`).
Solo usa reportlab y Pillow, que ya están en requirements.txt.
"""
import base64
import io
import json
import re
from datetime import date, datetime, time
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import cm
from reportlab.platypus import (BaseDocTemplate, CondPageBreak, Frame, Image,
                                PageTemplate, Paragraph, Table, TableStyle)

# ------------------------------------------------------------------ ajustes
CODIGO_FORMATO = "GOR-F-084 V02"
# El formulario solo guarda el número de ficha. Si quieres que el título muestre
# también el programa (como en el Word), agrégalo aquí: "número": "NOMBRE EN MAYÚSCULAS".
PROGRAMAS_POR_FICHA = {
    "3210115": "TÉCNICO EN SISTEMAS",
}
LOGO = Path(__file__).resolve().parent / "static" / "img" / "logo-sena-color.png"

# ------------------------------------------------------------------ medidas
# Tomadas del Word: carta, márgenes de 2 cm, cuadro de 9967 twips de ancho.
PAGINA_ANCHO, PAGINA_ALTO = letter
MARGEN_X = 2 * cm
MARGEN_SUPERIOR = 3.6 * cm          # el cuadro empieza debajo del logo
MARGEN_INFERIOR = 2 * cm
COLUMNAS = [2899 / 20, 2786 / 20, 2376 / 20, 1906 / 20]   # twips -> puntos
ANCHO = sum(COLUMNAS)
PAD_X, PAD_Y = 5.7, 0.5             # relleno de las celdas
LINEA = 0.5
TOPE_FILA = 300                     # alto máximo de una fila (los textos largos se parten)
ALTO_FIRMA = 34

NORMAL, NEGRITA = "Helvetica", "Helvetica-Bold"   # equivalentes a Arial


def _estilo(nombre, **kw):
    base = dict(fontName=NORMAL, fontSize=10, leading=12, textColor=colors.black)
    base.update(kw)
    return ParagraphStyle(nombre, **base)


E_ROTULO = _estilo("rotulo", fontSize=11, leading=12.6)
E_CENTRO = _estilo("centro", fontName=NEGRITA, fontSize=11, leading=12.6, alignment=TA_CENTER)
E_ANEXOS = _estilo("anexos", fontName=NEGRITA, fontSize=12, leading=13.8, alignment=TA_CENTER)
E_TEXTO = _estilo("texto")
E_ITEM_AGENDA = _estilo("item_agenda", leftIndent=18, bulletIndent=5, bulletFontName=NEGRITA)
E_ITEM_OBJ = _estilo("item_obj", leftIndent=18, bulletIndent=5)
E_TABLA_TITULO = _estilo("tabla_titulo", fontName=NEGRITA, fontSize=9, leading=10.5)
E_TABLA = _estilo("tabla", fontSize=9, leading=10.5)
E_PIE_ANEXO = _estilo("pie_anexo", fontSize=8, leading=9.5, alignment=TA_CENTER)


# ------------------------------------------------------------------ textos
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _limpiar(texto):
    """Quita caracteres de control y los que Helvetica (cp1252) no puede dibujar."""
    texto = _CONTROL.sub("", str(texto if texto is not None else "")).replace("\r\n", "\n").replace("\r", "\n")
    return texto.encode("cp1252", "replace").decode("cp1252")


def _html(texto):
    """Texto seguro para un Paragraph (escapa < > & y respeta los saltos de línea)."""
    return escape(_limpiar(texto)).replace("\n", "<br/>")


def _valor(texto):
    return f'<font size="10">{_html(texto)}</font>'


def _trozos(par, ancho):
    """Parte un párrafo muy largo en trozos que quepan en una fila (TOPE_FILA)."""
    while True:
        alto = par.wrap(ancho, 10 ** 7)[1]
        if alto <= TOPE_FILA:
            yield par
            return
        partes = par.split(ancho, TOPE_FILA)
        if len(partes) < 2:
            yield par
            return
        yield partes[0]
        par = partes[1]


def _parrafos(texto, estilo, ancho):
    """Un párrafo por línea escrita; cada uno ya partido para caber en una fila."""
    resultado = []
    for linea in _limpiar(texto).split("\n"):
        if linea.strip():
            resultado.extend(_trozos(Paragraph(escape(linea), estilo), ancho))
    return resultado


# ------------------------------------------------- normalización de los datos
def _como_fecha(valor):
    if isinstance(valor, datetime):
        return valor.date()
    if isinstance(valor, date):
        return valor
    try:
        return date.fromisoformat(str(valor).strip()[:10])
    except ValueError:
        return None


def _texto_fecha(valor):
    f = _como_fecha(valor)
    return f.strftime("%d/%m/%Y") if f else str(valor or "").strip()


def _texto_hora(valor):
    """'14:30' / time(14, 30) / 14 -> '2:30 p. m.' (con espacios que no se parten)."""
    if valor in (None, ""):
        return ""
    if isinstance(valor, (time, datetime)):
        h, m = valor.hour, valor.minute
    else:
        t = str(valor).strip()
        coincide = re.fullmatch(r"(\d{1,2})(?::(\d{2}))?(?::\d{2})?", t)
        if not coincide or int(coincide.group(1)) > 23:
            return t
        h, m = int(coincide.group(1)), int(coincide.group(2) or 0)
    sufijo = "a.\u00a0m." if h < 12 else "p.\u00a0m."
    return f"{h % 12 or 12}:{m:02d}\u00a0{sufijo}"


_MARCA_LISTA = re.compile(r"^\s*(?:\d+\s*[.)\-]|[-•*·])\s*")


def _items(valor):
    """Agenda u objetivos: una línea = un punto. Se quita la numeración que haya escrito la persona."""
    lineas = valor if isinstance(valor, (list, tuple)) else str(valor or "").replace("\r", "").split("\n")
    items = (_MARCA_LISTA.sub("", str(linea)).strip() for linea in lineas)
    return [i for i in items if i]


def _lista_json(valor):
    """La columna puede llegar como lista (jsonb) o como texto JSON."""
    if isinstance(valor, str):
        try:
            valor = json.loads(valor)
        except ValueError:
            return []
    return valor if isinstance(valor, list) else []


def _bytes(valor):
    if isinstance(valor, (bytes, bytearray, memoryview)):
        return bytes(valor)
    return b""


def _firma(valor):
    """('img', bytes) si es una imagen, ('txt', texto) si escribieron algo, None si está vacía."""
    if isinstance(valor, dict):
        try:
            crudo = base64.b64decode(valor.get("base64") or "")
        except (ValueError, TypeError):
            crudo = b""
        return ("img", crudo) if crudo else None
    if isinstance(valor, (bytes, bytearray, memoryview)):
        crudo = _bytes(valor)
        return ("img", crudo) if crudo else None
    if isinstance(valor, str) and valor.strip():
        return ("txt", valor.strip())
    return None


def _aprueba(valor):
    texto = str(valor).strip().lower() if valor is not None else ""
    if texto in ("si", "sí", "true", "1", "s"):
        return "SÍ"
    if texto in ("no", "false", "0", "n"):
        return "NO"
    return ""


def normalizar(crudo):
    """Convierte los datos del formulario / de la base en lo que necesita el PDF."""
    compromisos = []
    for c in _lista_json(crudo.get("compromisos")):
        if not isinstance(c, dict):
            continue
        fila = {"actividad": str(c.get("actividad") or "").strip(), "fecha": _texto_fecha(c.get("fecha")),
                "responsable": str(c.get("responsable") or "").strip(), "firma": _firma(c.get("firma"))}
        if any(fila.values()):
            compromisos.append(fila)

    asistentes = []
    for a in _lista_json(crudo.get("asistentes")):
        if not isinstance(a, dict):
            continue
        fila = {"nombre": str(a.get("nombre") or "").strip(), "dependencia": str(a.get("dependencia") or "").strip(),
                "aprueba": _aprueba(a.get("aprueba")),
                "observacion": str(a.get("observacion") or a.get("observaciones") or "").strip(),
                "firma": _firma(a.get("firma"))}
        if fila["nombre"] or fila["dependencia"] or fila["observacion"] or fila["firma"]:
            asistentes.append(fila)

    anexos = []
    for x in _lista_json(crudo.get("anexos")):
        if not isinstance(x, dict):
            continue
        try:
            contenido = base64.b64decode(x["base64"]) if x.get("base64") else _bytes(x.get("contenido"))
        except (ValueError, TypeError):
            contenido = b""
        anexos.append({"nombre": str(x.get("nombre") or "archivo"), "tipo": str(x.get("tipo") or ""),
                       "contenido": contenido})

    ficha = str(crudo.get("ficha") or "").strip()
    regional = str(crudo.get("direccion_regional") or "").strip()
    # El rótulo institucional ya se imprime en la celda; evita duplicarlo si
    # el usuario también lo escribió dentro del campo de dirección.
    regional = re.sub(r"^DIRECCIÓN\s+GENERAL\s*/\s*REGIONAL\s*/\s*", "", regional, flags=re.IGNORECASE)
    return {
        "id": crudo.get("id"),
        "ficha": ficha,
        "programa": PROGRAMAS_POR_FICHA.get(ficha, ""),
        "nombre": str(crudo.get("nombre_comite") or "").strip(),
        "ciudad": str(crudo.get("ciudad") or "").strip(),
        "fecha": _texto_fecha(crudo.get("fecha")),
        "hora_inicio": _texto_hora(crudo.get("hora_inicio")),
        "hora_fin": _texto_hora(crudo.get("hora_fin")),
        "lugar": str(crudo.get("lugar_enlace") or "").strip(),
        "regional": regional,
        "periodo": str(crudo.get("periodo") or "").strip(),
        "agenda": _items(crudo.get("agenda")),
        "objetivos": _items(crudo.get("objetivos_de_reunion")),
        "desarrollo": str(crudo.get("desarrollo") or ""),
        # Campo opcional: versiones futuras del formulario pueden separar el
        # desarrollo general del desarrollo detallado de cada punto de agenda.
        "desarrollo_agenda": str(crudo.get("desarrollo_agenda") or ""),
        "conclusiones": str(crudo.get("conclusiones") or ""),
        "compromisos": compromisos,
        "resultado": str(crudo.get("aprobacion_decisiones") or "").strip(),
        "asistentes": asistentes,
        "anexos": anexos,
    }


def datos_desde_fila(fila, anexos):
    """Datos de una fila de la tabla `actas` (+ sus filas de `actas_anexos`) -> entrada de generar_pdf."""
    return {
        "id": fila.get("id"), "ficha": fila.get("ficha_numero"),
        "nombre_comite": fila.get("nombre_comite"), "ciudad": fila.get("ciudad"),
        "fecha": fila.get("fecha"), "hora_inicio": fila.get("hora_inicio"), "hora_fin": fila.get("hora_fin"),
        "lugar_enlace": fila.get("lugar_enlace"), "direccion_regional": fila.get("direccion_regional"),
        "agenda": fila.get("agenda"), "objetivos_de_reunion": fila.get("objetivo_de_reunion"),
        "desarrollo": fila.get("desarrollo"), "desarrollo_agenda": fila.get("desarrollo_agenda"),
        "conclusiones": fila.get("conclusiones"),
        "compromisos": fila.get("compromisos"), "aprobacion_decisiones": fila.get("aprobacion_decisiones"),
        "asistentes": fila.get("asistentes"),
        "anexos": [{"nombre": x.get("nombre"), "tipo": x.get("tipo"), "contenido": x.get("contenido")}
                   for x in anexos],
    }


# ------------------------------------------------------------------ imágenes
def _imagen_flowable(crudo, max_ancho, max_alto):
    """Imagen lista para el PDF (orientación corregida, tamaño reducido) o None si no se puede leer."""
    try:
        from PIL import Image as PILImage
        from PIL import ImageOps

        with PILImage.open(io.BytesIO(crudo)) as original:
            im = ImageOps.exif_transpose(original)
            im.load()
        if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
            rgba = im.convert("RGBA")
            fondo = PILImage.new("RGB", rgba.size, "white")
            fondo.paste(rgba, mask=rgba.split()[-1])
            im = fondo
        elif im.mode != "RGB":
            im = im.convert("RGB")
        im.thumbnail((1600, 1600))
        ancho_px, alto_px = im.size
        escala = min(max_ancho / ancho_px, max_alto / alto_px, 1.0)   # 1 px = 1 pt como máximo
        memoria = io.BytesIO()
        im.save(memoria, "JPEG", quality=85)
        memoria.seek(0)
        return Image(memoria, width=ancho_px * escala, height=alto_px * escala)
    except Exception:  # archivo dañado, formato raro, imagen gigantesca...
        return None


def _celda_firma(firma, ancho):
    """Imagen de la firma, o el texto que escribieron (por ejemplo 'Participación virtual')."""
    if not firma:
        return ""
    tipo, contenido = firma
    if tipo == "txt":
        return Paragraph(_html(contenido), E_TABLA)
    img = _imagen_flowable(contenido, ancho - 2 * PAD_X, ALTO_FIRMA)
    return img if img is not None else Paragraph("(firma no legible)", E_TABLA)


# ------------------------------------------------------------------ tablas
class Cuadro:
    """Arma una tabla fila por fila calculando la altura de cada fila (mínimo o contenido)."""

    def __init__(self, anchos):
        self.anchos = anchos
        self.datos, self.alturas, self.estilos = [], [], []

    @property
    def n(self):
        return len(self.datos)

    def _alto(self, contenido, ancho):
        if contenido in ("", None):
            return 0
        lista = contenido if isinstance(contenido, list) else [contenido]
        return sum(f.wrap(ancho - 2 * PAD_X, 10 ** 7)[1] for f in lista) + 2 * PAD_Y

    def fila(self, celdas, minimo=0, uniones=()):
        """Agrega una fila. `uniones` = [(col_desde, col_hasta)] para combinar columnas."""
        r = self.n
        celdas = list(celdas) + [""] * (len(self.anchos) - len(celdas))
        ancho_de = {c: self.anchos[c] for c in range(len(self.anchos))}
        for a, b in uniones:
            ancho_de[a] = sum(self.anchos[a:b + 1])
            self.estilos.append(("SPAN", (a, r), (b, r)))
        alto = max([minimo] + [self._alto(celdas[c], ancho_de[c]) for c in range(len(celdas))])
        self.datos.append(celdas)
        self.alturas.append(alto)
        return r

    def completar(self, desde, minimo_total, unir=True):
        """Si las filas desde `desde` suman menos que `minimo_total`, agrega una fila en blanco."""
        falta = minimo_total - sum(self.alturas[desde:])
        if falta > 0:
            self.fila([""], minimo=falta, uniones=[(0, len(self.anchos) - 1)] if unir else [])

    def caja(self, desde, hasta, columnas=None):
        c0, c1 = columnas or (0, len(self.anchos) - 1)
        self.estilos.append(("BOX", (c0, desde), (c1, hasta), LINEA, colors.black))

    def rejilla(self, desde, hasta):
        self.estilos.append(("GRID", (0, desde), (-1, hasta), LINEA, colors.black))

    def alto_inicial(self, filas=3):
        return sum(self.alturas[:filas])

    def tabla(self):
        base = [
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), PAD_X), ("RIGHTPADDING", (0, 0), (-1, -1), PAD_X),
            ("TOPPADDING", (0, 0), (-1, -1), PAD_Y), ("BOTTOMPADDING", (0, 0), (-1, -1), PAD_Y),
        ]
        t = Table(self.datos, colWidths=self.anchos, rowHeights=self.alturas, hAlign="LEFT")
        t.setStyle(TableStyle(base + self.estilos))
        return t


def _todo(cuadro):
    return [(0, len(cuadro.anchos) - 1)]


def _titulo_acta(d):
    """Replica el encabezado del documento de referencia sin fijar datos de ejemplo."""
    nombre = _limpiar(d.get("nombre") or "").strip()
    ficha = _limpiar(d.get("ficha") or "").strip()
    # El documento entregado usa "ACTA DE CIERRE FICHA ...". Se conserva esa
    # denominación cuando el nombre de la reunión identifica un cierre; para
    # reuniones ordinarias se usa un título institucional genérico.
    if "cierre" in nombre.casefold():
        titulo = f"ACTA DE CIERRE FICHA {ficha}" if ficha else "ACTA DE CIERRE"
    else:
        titulo = "ACTA DE REUNIÓN"
        if ficha:
            titulo += f" - FICHA {ficha}"
    programa = d.get("programa") or ""
    return f"{_html(titulo)}<br/>{_html(programa)}" if programa else _html(titulo)


# --------------------------------------------------- cuadro principal (Word)
def _filas_de_texto(cuadro, texto):
    todo = _todo(cuadro)
    for par in _parrafos(texto, E_TEXTO, ANCHO - 2 * PAD_X):
        cuadro.fila([par], uniones=todo)


def _cuadro_principal(d):
    """
    Encabezado + agenda + objetivos, luego DESARROLLO y luego CONCLUSIONES. Son tablas
    pegadas una a otra (se ven como un solo cuadro) para poder pasar a la hoja siguiente
    un título que quedaría solo al final de la página.
    """
    c = Cuadro(COLUMNAS)
    todo = _todo(c)

    r = c.fila([Paragraph(_titulo_acta(d), E_CENTRO)], minimo=26, uniones=todo)
    c.caja(r, r)
    r = c.fila([Paragraph(f"<b>NOMBRE DEL COMITÉ O DE LA REUNIÓN</b>: {_valor(d['nombre'])}", E_ROTULO)],
               minimo=24, uniones=todo)
    c.caja(r, r)
    ciudad_fecha = ", ".join(x for x in (d["ciudad"], d["fecha"]) if x)
    r = c.fila([
        Paragraph("<b>CIUDAD Y FECHA:</b>", E_ROTULO),
        Paragraph(_valor(ciudad_fecha), E_ROTULO),
        Paragraph(f"<b>HORA INICIO:</b> {_valor(d['hora_inicio'])}", E_ROTULO),
        Paragraph(f"<b>HORA FIN:</b> {_valor(d['hora_fin'])}", E_ROTULO),
    ], minimo=14.4)
    c.rejilla(r, r)
    r = c.fila([
        Paragraph("<b>LUGAR Y/O ENLACE:</b>", E_ROTULO),
        Paragraph(_valor(d["lugar"]), E_ROTULO),
        Paragraph(f"<b>DIRECCIÓN GENERAL / REGIONAL /</b><br/>{_valor(d['regional'])}", E_ROTULO),
    ], minimo=34.7, uniones=[(2, 3)])
    c.rejilla(r, r)
    if d["periodo"]:
        r = c.fila([Paragraph(f"<b>PERIODO DEL ACTA:</b> {_valor(d['periodo'])}", E_ROTULO)],
                   minimo=14.4, uniones=todo)
        c.caja(r, r)

    for titulo, items, estilo, minimo in (("AGENDA O PUNTOS PARA DESARROLLAR:", d["agenda"], E_ITEM_AGENDA, 53),
                                          ("OBJETIVO(S) DE LA REUNIÓN:", d["objetivos"], E_ITEM_OBJ, 38.6)):
        ini = c.fila([Paragraph(f"<b>{titulo}</b>", E_ROTULO)], uniones=todo)
        for n, texto in enumerate(items, start=1):
            for par in _trozos(Paragraph(escape(_limpiar(texto)), estilo, bulletText=f"{n}."), ANCHO - 2 * PAD_X):
                c.fila([par], uniones=todo)
        c.completar(ini, minimo)
        c.caja(ini, c.n - 1)
    piezas = [c.tabla()]

    des = Cuadro(COLUMNAS)
    r = des.fila([Paragraph("DESARROLLO DE LA REUNIÓN", E_CENTRO)], minimo=16.4, uniones=todo)
    des.caja(r, r)
    ini = des.n
    _filas_de_texto(des, d["desarrollo"])
    des.completar(ini, 105)
    des.caja(ini, des.n - 1)
    piezas += [CondPageBreak(des.alto_inicial(3)), des.tabla()]

    # En el Word de referencia aparece un bloque adicional "DESARROLLO DE LA
    # AGENDA". No duplicamos el campo desarrollo: solo se imprime si el sistema
    # entrega explícitamente desarrollo_agenda.
    if d.get("desarrollo_agenda", "").strip():
        agenda = Cuadro(COLUMNAS)
        r = agenda.fila([Paragraph("DESARROLLO DE LA AGENDA", E_CENTRO)], minimo=16.4, uniones=todo)
        agenda.caja(r, r)
        ini_agenda = agenda.n
        _filas_de_texto(agenda, d["desarrollo_agenda"])
        agenda.completar(ini_agenda, 75)
        agenda.caja(ini_agenda, agenda.n - 1)
        piezas += [CondPageBreak(agenda.alto_inicial(3)), agenda.tabla()]

    con = Cuadro(COLUMNAS)       # sin línea inferior: debajo sigue otro bloque, como en el Word
    r = con.fila([Paragraph("CONCLUSIONES", E_CENTRO)], uniones=todo)
    con.caja(r, r)
    ini = con.n
    _filas_de_texto(con, d["conclusiones"])
    con.completar(ini, 28)
    con.estilos.append(("LINEBEFORE", (0, ini), (0, con.n - 1), LINEA, colors.black))
    con.estilos.append(("LINEAFTER", (-1, ini), (-1, con.n - 1), LINEA, colors.black))
    piezas += [CondPageBreak(con.alto_inicial(3)), con.tabla()]
    return piezas


# ---------------------------- compromisos y asistentes (mismo estilo del cuadro)
def _anchos_extra(*cm_fijos):
    """Anchos en puntos; la última columna toma lo que sobre hasta completar ANCHO."""
    fijos = [x * cm for x in cm_fijos]
    return fijos + [ANCHO - sum(fijos)]


def _bloque_compromisos(d):
    anchos = _anchos_extra(7.0, 2.6, 4.6)
    c = Cuadro(anchos)
    r = c.fila([Paragraph("COMPROMISOS", E_CENTRO)], minimo=16, uniones=_todo(c))
    c.caja(r, r)
    ini = c.fila([Paragraph(t, E_TABLA_TITULO) for t in
                  ("ACTIVIDAD / DECISIÓN", "FECHA", "RESPONSABLE", "FIRMA O PARTICIPACIÓN VIRTUAL")], minimo=14)
    for cp in d["compromisos"] or [None]:          # sin compromisos: una fila en blanco, como el formato
        if cp is None:
            c.fila([""], minimo=26)
            continue
        c.fila([Paragraph(_html(cp["actividad"]), E_TABLA), Paragraph(_html(cp["fecha"]), E_TABLA),
                Paragraph(_html(cp["responsable"]), E_TABLA), _celda_firma(cp["firma"], anchos[3])], minimo=26)
    c.rejilla(ini, c.n - 1)
    return [CondPageBreak(c.alto_inicial(3)), c.tabla()]


def _bloque_asistentes(d):
    anchos = _anchos_extra(4.6, 3.9, 2.2, 3.4)
    c = Cuadro(anchos)
    r = c.fila([Paragraph("ASISTENTES Y APROBACIÓN DE DECISIONES", E_CENTRO)], minimo=16, uniones=_todo(c))
    c.caja(r, r)
    ini = c.fila([Paragraph(t, E_TABLA_TITULO) for t in
                  ("NOMBRE", "DEPENDENCIA / EMPRESA", "APRUEBA", "OBSERVACIONES", "FIRMA O PARTICIPACIÓN VIRTUAL")],
                 minimo=14)
    for a in d["asistentes"] or [None]:
        if a is None:
            c.fila([""], minimo=26)
            continue
        c.fila([Paragraph(_html(a["nombre"]), E_TABLA), Paragraph(_html(a["dependencia"]), E_TABLA),
                Paragraph(a["aprueba"], E_TABLA), Paragraph(_html(a["observacion"]), E_TABLA),
                _celda_firma(a["firma"], anchos[4])], minimo=26)
    if d["resultado"]:
        c.fila([Paragraph(f"<b>RESULTADO GENERAL:</b> {_html(d['resultado'])}", E_TABLA)],
               minimo=16, uniones=[(0, 4)])
    c.rejilla(ini, c.n - 1)
    return [CondPageBreak(c.alto_inicial(3)), c.tabla()]


# ------------------------------------------------------------------ anexos
def _bloque_anexos(d):
    margen = 0.2 * cm
    anchos = [margen, ANCHO - 2 * margen, margen]
    ancho_util = anchos[1] - 2 * PAD_X
    c = Cuadro(anchos)

    ini = c.fila(["", Paragraph("ANEXOS", E_ANEXOS), ""], minimo=18)
    documentos, omitidas = [], []
    for x in d["anexos"]:
        if x["tipo"] and not x["tipo"].lower().startswith("image/"):
            documentos.append(x["nombre"])
            continue
        img = _imagen_flowable(x["contenido"], ancho_util, 9 * cm) if x["contenido"] else None
        if img is None:
            omitidas.append(x["nombre"])
            continue
        r = c.fila(["", img, ""])
        c.estilos.append(("ALIGN", (1, r), (1, r), "CENTER"))
        c.fila(["", Paragraph(_html(x["nombre"]), E_PIE_ANEXO), ""])

    for titulo, nombres in (("Documentos adjuntos (archivos aparte):", documentos),
                            ("No se pudieron incluir estas imágenes:", omitidas)):
        if nombres:
            c.fila(["", Paragraph(f"<b>{titulo}</b>", E_TABLA), ""])
            for nombre in nombres:
                c.fila(["", Paragraph(f"- {_html(nombre)}", E_TABLA), ""])

    c.completar(ini, 48, unir=False)
    ultimo = c.n - 1
    c.caja(ini, ultimo, columnas=(1, 1))                                           # recuadro interior
    c.estilos.append(("LINEBEFORE", (0, ini), (0, ultimo), LINEA, colors.black))   # marco exterior
    c.estilos.append(("LINEAFTER", (2, ini), (2, ultimo), LINEA, colors.black))
    c.estilos.append(("LINEBELOW", (0, ultimo), (2, ultimo), LINEA, colors.black))
    return [CondPageBreak(c.alto_inicial(3)), c.tabla()]


# ------------------------------------------------------------------ página
def _decorar(lienzo, doc):
    lienzo.saveState()
    if LOGO.is_file():
        # Logotipo institucional SENA centrado, como en el encabezado del Word.
        ancho_logo, alto_logo = 1.70 * cm, 1.70 * cm
        lienzo.drawImage(str(LOGO), (PAGINA_ANCHO - ancho_logo) / 2,
                         PAGINA_ALTO - 0.55 * cm - alto_logo,
                         width=ancho_logo, height=alto_logo, mask="auto",
                         preserveAspectRatio=True, anchor="c")
    lienzo.setFont(NORMAL, 8)
    lienzo.drawCentredString(PAGINA_ANCHO / 2, 41, getattr(doc, "codigo_formato", CODIGO_FORMATO))
    lienzo.restoreState()


def generar_pdf(crudo, codigo_formato=None):
    """Devuelve los bytes del PDF del acta. `codigo_formato` identifica la versión vigente."""
    d = normalizar(crudo)
    historia = _cuadro_principal(d) + _bloque_compromisos(d) + _bloque_asistentes(d) + _bloque_anexos(d)

    memoria = io.BytesIO()
    doc = BaseDocTemplate(
        memoria, pagesize=letter,
        leftMargin=MARGEN_X, rightMargin=MARGEN_X, topMargin=MARGEN_SUPERIOR, bottomMargin=MARGEN_INFERIOR,
        title=_limpiar(f"Acta {d['id'] or ''} - {d['nombre']}".replace("  ", " ")),
        author="SENA - Actas", subject=_limpiar(d["nombre"]), creator="Actas SENA",
    )
    marco = Frame(MARGEN_X, MARGEN_INFERIOR, ANCHO, PAGINA_ALTO - MARGEN_SUPERIOR - MARGEN_INFERIOR,
                  leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0, id="cuadro")
    doc.codigo_formato = codigo_formato or CODIGO_FORMATO
    doc.addPageTemplates([PageTemplate(id="acta", frames=[marco], onPage=_decorar)])
    doc.build(historia)
    return memoria.getvalue()