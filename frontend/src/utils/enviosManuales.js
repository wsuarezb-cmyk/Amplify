export const ENVIOS_MAX_FILE_BYTES = 20 * 1024 * 1024;
export const ENVIOS_MAX_NOMBRE_LENGTH = 64;

const NOMBRE_ENVIO_PATTERN = /^[A-Za-z0-9_-]+$/;

const ESTADO_LABELS = {
  RECIBIDO: 'En cola para procesamiento',
  CARGADO: 'Archivo cargado',
  QA_OK: 'QA aprobado',
  QA_ALERTA: 'QA con alertas',
  QA_ERROR: 'Error en QA',
  ERROR: 'Error de procesamiento',
  SUBIDO: 'Enviado',
  ERROR_ENVIO: 'Error de envío',
};

const ESTADO_MESSAGES = {
  RECIBIDO: 'La solicitud está en cola y será procesada en el siguiente ciclo.',
  QA_ALERTA: 'Se detectaron alertas de QA; la solicitud requiere revisión.',
  QA_ERROR: 'El proceso de QA encontró errores. Contacta al equipo de soporte.',
  ERROR: 'No se pudo procesar la solicitud. Contacta al equipo de soporte.',
  ERROR_ENVIO: 'No se pudo completar el envío. Contacta al equipo de soporte.',
};

export function etiquetaEstadoEnvio(estado) {
  return ESTADO_LABELS[estado] ?? estado ?? 'Estado no disponible';
}

export function mensajeEstadoEnvio(estado) {
  return ESTADO_MESSAGES[estado] ?? '';
}

export function tonoMensajeEstadoEnvio(estado) {
  if (['QA_ERROR', 'ERROR', 'ERROR_ENVIO'].includes(estado)) return 'error';
  if (estado === 'QA_ALERTA') return 'warning';
  if (estado === 'RECIBIDO') return 'neutral';
  return 'success';
}

export function partesDetalleEvento(detalle) {
  return detalle ? detalle.split(' | ') : [];
}

export function obtenerMidsPorPais(mids, pais) {
  if (!pais || !Array.isArray(mids)) return [];
  return mids.filter(mid => mid.pais === pais);
}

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
  if (!Array.isArray(catalogos?.paises) || !catalogos.paises.includes(form.pais)) {
    errors.pais = 'Selecciona un país válido.';
  }
  const selectedMid = Array.isArray(catalogos?.mids)
    ? catalogos.mids.find(mid => mid.mid_id === form.mid_id)
    : undefined;
  if (!selectedMid) {
    errors.mid_id = 'Selecciona un MID válido.';
  } else if (selectedMid.pais !== form.pais) {
    errors.mid_id = 'Selecciona un MID que corresponda al país elegido.';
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
