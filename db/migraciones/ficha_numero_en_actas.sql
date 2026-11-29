-- Ficha elegida en el formulario "Crear acta" (3210115 o 2958734)
ALTER TABLE actas ADD COLUMN IF NOT EXISTS ficha_numero VARCHAR(20);
