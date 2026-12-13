-- RF-014: almacenamiento histórico de versiones de plantillas PDF.
-- Ejecutar una sola vez sobre la base existente; no elimina ni modifica actas/usuarios.
BEGIN;

CREATE TABLE IF NOT EXISTS plantillas_formatos (
    id BIGSERIAL PRIMARY KEY,
    codigo VARCHAR(40) NOT NULL,
    version VARCHAR(20) NOT NULL,
    nombre_archivo VARCHAR(255) NOT NULL,
    archivo_pdf BYTEA NOT NULL,
    sha256 CHAR(64),
    paginas INTEGER CHECK (paginas IS NULL OR paginas > 0),
    vigente BOOLEAN NOT NULL DEFAULT FALSE,
    usuario_id INTEGER REFERENCES usuarios(id) ON DELETE SET NULL,
    creado_en TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_plantillas_codigo_version UNIQUE (codigo, version),
    CONSTRAINT ck_plantillas_pdf_no_vacio CHECK (octet_length(archivo_pdf) > 5)
);

-- Garantiza como máximo una plantilla vigente.
CREATE UNIQUE INDEX IF NOT EXISTS uq_plantillas_una_vigente
    ON plantillas_formatos (vigente) WHERE vigente = TRUE;

-- Cada acta conserva la versión usada cuando se creó/generó su PDF.
ALTER TABLE actas
    ADD COLUMN IF NOT EXISTS plantilla_formato_id BIGINT
    REFERENCES plantillas_formatos(id) ON DELETE SET NULL;

ALTER TABLE plantillas_formatos ADD COLUMN IF NOT EXISTS sha256 CHAR(64);
ALTER TABLE plantillas_formatos ADD COLUMN IF NOT EXISTS paginas INTEGER;

CREATE INDEX IF NOT EXISTS idx_plantillas_formatos_creado
    ON plantillas_formatos (creado_en DESC);

COMMIT;
