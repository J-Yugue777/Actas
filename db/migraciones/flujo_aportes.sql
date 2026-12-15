-- =====================================================================
-- Flujo de actas con aportes: personas invitadas, fechas, correcciones,
-- notificaciones y cierre.
-- Se puede correr más de una vez. No borra datos.
-- En pgAdmin: Query Tool sobre la base de Actas, abrir este archivo y F5.
-- =====================================================================
BEGIN;

ALTER TABLE usuarios ADD COLUMN IF NOT EXISTS firma_archivo VARCHAR(255);
ALTER TABLE usuarios ADD COLUMN IF NOT EXISTS firma_mime    VARCHAR(100);

-- Tablas que antes estaban solo en db/migrations/ (Docker no las aplicaba)
CREATE TABLE IF NOT EXISTS auditoria_actividades (
    id BIGSERIAL PRIMARY KEY,
    usuario_id INTEGER REFERENCES usuarios(id) ON DELETE SET NULL,
    accion VARCHAR(100) NOT NULL,
    modulo VARCHAR(80) NOT NULL,
    descripcion TEXT NOT NULL,
    registro_id BIGINT,
    direccion_ip VARCHAR(64),
    user_agent TEXT,
    creado_en TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS notificaciones (
    id BIGSERIAL PRIMARY KEY,
    usuario_id INTEGER NOT NULL REFERENCES usuarios(id) ON DELETE CASCADE,
    acta_id INTEGER REFERENCES actas(id) ON DELETE CASCADE,
    tipo VARCHAR(50) NOT NULL DEFAULT 'acta_pendiente',
    titulo VARCHAR(180) NOT NULL,
    mensaje TEXT NOT NULL,
    url_destino VARCHAR(500),
    leida BOOLEAN NOT NULL DEFAULT FALSE,
    creada_en TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    leida_en TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_notificaciones_usuario_fecha
    ON notificaciones (usuario_id, creada_en DESC);

CREATE TABLE IF NOT EXISTS solicitudes_reapertura (
    id BIGSERIAL PRIMARY KEY,
    acta_id INTEGER NOT NULL REFERENCES actas(id) ON DELETE CASCADE,
    solicitante_id INTEGER NOT NULL REFERENCES usuarios(id),
    motivo TEXT NOT NULL,
    estado VARCHAR(20) NOT NULL DEFAULT 'pendiente'
        CHECK (estado IN ('pendiente','aprobada','rechazada')),
    revisado_por INTEGER REFERENCES usuarios(id),
    creado_en TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    revisado_en TIMESTAMPTZ,
    observacion_revision TEXT
);

CREATE TABLE IF NOT EXISTS plantillas_formatos (
    id BIGSERIAL PRIMARY KEY,
    codigo VARCHAR(40) NOT NULL,
    version VARCHAR(20) NOT NULL,
    nombre_archivo VARCHAR(255) NOT NULL,
    archivo_pdf BYTEA NOT NULL,
    sha256 CHAR(64),
    paginas INTEGER,
    vigente BOOLEAN NOT NULL DEFAULT FALSE,
    usuario_id INTEGER REFERENCES usuarios(id) ON DELETE SET NULL,
    creado_en TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_plantillas_codigo_version UNIQUE (codigo, version)
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_plantillas_una_vigente
    ON plantillas_formatos (vigente) WHERE vigente = TRUE;

-- Columnas que usa el aplicativo en `actas`
ALTER TABLE actas ADD COLUMN IF NOT EXISTS nombre_comite         VARCHAR(300);
ALTER TABLE actas ADD COLUMN IF NOT EXISTS ciudad                VARCHAR(100);
ALTER TABLE actas ADD COLUMN IF NOT EXISTS fecha                 DATE;
ALTER TABLE actas ADD COLUMN IF NOT EXISTS hora_inicio           TIME;
ALTER TABLE actas ADD COLUMN IF NOT EXISTS hora_fin              TIME;
ALTER TABLE actas ADD COLUMN IF NOT EXISTS lugar_enlace          VARCHAR(300);
ALTER TABLE actas ADD COLUMN IF NOT EXISTS direccion_regional    VARCHAR(300);
ALTER TABLE actas ADD COLUMN IF NOT EXISTS agenda                TEXT;
ALTER TABLE actas ADD COLUMN IF NOT EXISTS objetivo_de_reunion   TEXT;
ALTER TABLE actas ADD COLUMN IF NOT EXISTS desarrollo            TEXT;
ALTER TABLE actas ADD COLUMN IF NOT EXISTS conclusiones          TEXT;
ALTER TABLE actas ADD COLUMN IF NOT EXISTS compromisos           JSONB;
ALTER TABLE actas ADD COLUMN IF NOT EXISTS aprobacion_decisiones TEXT;
ALTER TABLE actas ADD COLUMN IF NOT EXISTS asistentes            JSONB;
ALTER TABLE actas ADD COLUMN IF NOT EXISTS creado_por            INTEGER REFERENCES usuarios(id);
ALTER TABLE actas ADD COLUMN IF NOT EXISTS ficha_numero          VARCHAR(20);
ALTER TABLE actas ADD COLUMN IF NOT EXISTS estado                VARCHAR(10) DEFAULT 'abierta';
ALTER TABLE actas ADD COLUMN IF NOT EXISTS pdf_ruta              TEXT;
ALTER TABLE actas ADD COLUMN IF NOT EXISTS plantilla_formato_id  BIGINT
    REFERENCES plantillas_formatos(id) ON DELETE SET NULL;
-- Periodo del acta y flujo
ALTER TABLE actas ADD COLUMN IF NOT EXISTS fecha_inicio_aportes  DATE;
ALTER TABLE actas ADD COLUMN IF NOT EXISTS fecha_cierre_aportes  DATE;
ALTER TABLE actas ADD COLUMN IF NOT EXISTS enviada_en            TIMESTAMPTZ;
ALTER TABLE actas ADD COLUMN IF NOT EXISTS cerrada_en            TIMESTAMPTZ;
ALTER TABLE actas ADD COLUMN IF NOT EXISTS asistentes_externos   JSONB;

-- El esquema de db/init exige columnas que el aplicativo ya no llena:
-- se vuelven opcionales (solo si existen).
DO $$
DECLARE c TEXT;
BEGIN
    FOR c IN
        SELECT column_name FROM information_schema.columns
        WHERE table_schema = current_schema() AND table_name = 'actas' AND is_nullable = 'NO'
          AND column_name IN ('tipo_acta','consecutivo','anio','numero_acta','nombre_reunion','ciudad',
                              'fecha_reunion','hora_inicio','hora_fin','lugar_enlace','regional_id',
                              'centro_id','lider_id')
    LOOP
        EXECUTE format('ALTER TABLE actas ALTER COLUMN %I DROP NOT NULL', c);
    END LOOP;
END $$;

-- Personas agregadas a cada acta y el aporte de cada una
CREATE TABLE IF NOT EXISTS acta_invitados (
    id            SERIAL PRIMARY KEY,
    acta_id       INTEGER NOT NULL REFERENCES actas(id) ON DELETE CASCADE,
    usuario_id    INTEGER NOT NULL REFERENCES usuarios(id),
    agregado_en   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    dependencia   VARCHAR(150),
    desarrollo    TEXT,
    conclusiones  TEXT,
    compromisos   JSONB NOT NULL DEFAULT '[]'::jsonb,
    aprueba       BOOLEAN,
    observaciones TEXT,
    firma         BYTEA,
    enviado_en    TIMESTAMPTZ,
    UNIQUE (acta_id, usuario_id)
);
-- Fecha de cierre para la que ya se mandó el recordatorio (recordatorios.py)
ALTER TABLE acta_invitados ADD COLUMN IF NOT EXISTS recordatorio_cierre DATE;

CREATE TABLE IF NOT EXISTS actas_anexos (
    id        SERIAL PRIMARY KEY,
    acta_id   INTEGER NOT NULL REFERENCES actas(id) ON DELETE CASCADE,
    nombre    VARCHAR(255),
    tipo      VARCHAR(100),
    contenido BYTEA
);
ALTER TABLE actas_anexos ADD COLUMN IF NOT EXISTS subido_por INTEGER REFERENCES usuarios(id);

-- Solo estos roles crean actas. Para cambiarlo, edita roles.puede_crear_acta.
UPDATE roles SET puede_crear_acta = (
       nombre ILIKE 'administrador'
    OR nombre ILIKE 'instructor l_der%'
    OR nombre ILIKE 'l_der de equipo%'
    OR nombre ILIKE 'coordinador%'
);

COMMIT;
