export const ENVIOS_MAX_FILE_BYTES = 20 * 1024 * 1024;
export const ENVIOS_MAX_NOMBRE_LENGTH = 64;

const NOMBRE_ENVIO_PATTERN = /^[A-Za-z0-9_-]+$/;

export function validarSolicitudEnvio({ form, file, catalogos }) {
  const errors = {};
  const nombreEnvio = String(form.nombre_envio ?? '').trim();
  const nombreTemplate = String(form.nombre_template ?? '').trim();
  const sheetName = String(form.sheet_name ?? '').trim();

  if (!nombreEnvio) {
    errors.nombre_envio = 'El nombre del envío es obligatorio.';
  } else if (nombreEnvio.length > ENVIOS_MAX_NOMBRE_LENGTH) {
    errors.nombre_envio = `Usa hasta ${ENVIOS_MAX_NOMBRE_LENGTH} caracteres.`;
  } else if (!NOMBRE_ENVIO_PATTERN.test(nombreEnvio)) {
    errors.nombre_envio = 'Usa solo letras, números, guion y guion bajo, sin espacios.';
  }

  if (!nombreTemplate) errors.nombre_template = 'El nombre del template es obligatorio.';
  if (!Array.isArray(catalogos?.areas) || !catalogos.areas.includes(form.area)) {
    errors.area = 'Selecciona un área válida.';
  }
  if (!Array.isArray(catalogos?.mids)
    || !catalogos.mids.some(mid => mid.mid_id === form.mid_id)) {
    errors.mid_id = 'Selecciona un MID válido.';
  }
  if (!sheetName) errors.sheet_name = 'El nombre de la hoja es obligatorio.';

  if (!file) {
    errors.archivo = 'Adjunta un archivo Excel .xlsx.';
  } else if (!/\.xlsx$/i.test(file.name || '')) {
    errors.archivo = 'El archivo debe tener extensión .xlsx.';
  } else if (!file.size) {
    errors.archivo = 'El archivo está vacío.';
  } else if (file.size > ENVIOS_MAX_FILE_BYTES) {
    errors.archivo = 'El archivo no puede superar 20 MB.';
  }

  return errors;
}
