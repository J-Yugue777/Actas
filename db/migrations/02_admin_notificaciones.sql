ALTER TABLE usuarios ADD COLUMN IF NOT EXISTS firma_archivo VARCHAR(255);
ALTER TABLE usuarios ADD COLUMN IF NOT EXISTS firma_mime VARCHAR(100);

-- Migración aditiva para la base PostgreSQL ACTUAL del aplicativo.
-- No elimina ni modifica filas existentes. Ejecutar una sola vez (es idempotente).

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
CREATE INDEX IF NOT EXISTS idx_auditoria_fecha ON auditoria_actividades (creado_en DESC);
CREATE INDEX IF NOT EXISTS idx_auditoria_usuario ON auditoria_actividades (usuario_id, creado_en DESC);
CREATE INDEX IF NOT EXISTS idx_auditoria_modulo ON auditoria_actividades (modulo, creado_en DESC);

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
CREATE INDEX IF NOT EXISTS idx_notificaciones_pendientes
    ON notificaciones (usuario_id, leida) WHERE leida = FALSE;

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
CREATE INDEX IF NOT EXISTS idx_reapertura_estado ON solicitudes_reapertura (estado, creado_en DESC);

-- Auditoría automática de cambios de datos sensibles (sin copiar datos personales al log).
CREATE OR REPLACE FUNCTION registrar_cambio_auditoria() RETURNS trigger AS $$
DECLARE
    v_usuario INTEGER;
    v_id BIGINT;
    v_accion TEXT;
BEGIN
    v_usuario := NULLIF(current_setting('app.usuario_id', TRUE), '')::INTEGER;
    v_accion := TG_OP;
    IF TG_OP = 'DELETE' THEN
        v_id := NULLIF(to_jsonb(OLD)->>'id', '')::BIGINT;
    ELSE
        v_id := NULLIF(to_jsonb(NEW)->>'id', '')::BIGINT;
    END IF;
    INSERT INTO auditoria_actividades(usuario_id, accion, modulo, descripcion, registro_id)
    VALUES (v_usuario, lower(v_accion), TG_TABLE_NAME,
            'Operación ' || v_accion || ' sobre ' || TG_TABLE_NAME, v_id);
    IF TG_OP = 'DELETE' THEN RETURN OLD; ELSE RETURN NEW; END IF;
END;
$$ LANGUAGE plpgsql;

DO $$
DECLARE t TEXT;
BEGIN
    FOREACH t IN ARRAY ARRAY['usuarios','actas','acta_participantes','acta_compromisos'] LOOP
        IF to_regclass('public.' || t) IS NOT NULL THEN
            EXECUTE format('DROP TRIGGER IF EXISTS trg_auditoria_%I ON public.%I', t, t);
            EXECUTE format('CREATE TRIGGER trg_auditoria_%I AFTER INSERT OR UPDATE OR DELETE ON public.%I FOR EACH ROW EXECUTE FUNCTION registrar_cambio_auditoria()', t, t);
        END IF;
    END LOOP;
END $$;
