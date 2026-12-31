import test from 'node:test';
import assert from 'node:assert/strict';
import {
  ENVIOS_MAX_FILE_BYTES,
  etiquetaEstadoEnvio,
  mensajeEstadoEnvio,
  obtenerMidsPorPais,
  partesDetalleEvento,
  tonoMensajeEstadoEnvio,
  validarSolicitudEnvio,
  validarMotivoDecision,
} from './enviosManuales.js';

const mids = [
  { nombre_mid: 'CL_Sellers', mid_id: '520000687', pais: 'CL' },
  { nombre_mid: 'CL_Operacionales_Sellers', mid_id: '520002550', pais: 'CL' },
  { nombre_mid: 'CL_Sellers_TRX', mid_id: '520005382', pais: 'CL' },
  { nombre_mid: 'CO_Sellers', mid_id: '520000690', pais: 'CO' },
  { nombre_mid: 'CO_Operacionales_Sellers', mid_id: '520002569', pais: 'CO' },
  { nombre_mid: 'PE_Sellers', mid_id: '520000688', pais: 'PE' },
  { nombre_mid: 'PE_Operacionales_Sellers', mid_id: '520002551', pais: 'PE' },
];
const catalogos = {
  areas: ['CRM', 'Comercial', 'Sellers'],
  paises: ['CL', 'CO', 'PE'],
  mids,
};
const form = {
  nombre_envio: 'Campana_2026-10',
  nombre_template: 'Template semanal',
  area: 'CRM',
  pais: 'CL',
  mid_id: '520000687',
  sheet_name: 'Hoja1',
};
const archivo = { name: 'solicitud.xlsx', size: 1024 };

test('interpreta los estados de Envíos y explica los errores y la cola', () => {
  assert.equal(etiquetaEstadoEnvio('RECIBIDO'), 'En cola para procesamiento');
  assert.match(mensajeEstadoEnvio('RECIBIDO'), /siguiente ciclo/);
  assert.match(mensajeEstadoEnvio('ERROR'), /soporte/);
  assert.match(mensajeEstadoEnvio('QA_ERROR'), /QA/);
  assert.equal(etiquetaEstadoEnvio('ESTADO_NUEVO'), 'ESTADO_NUEVO');
  assert.equal(mensajeEstadoEnvio('CARGADO'), '');
});

test('separa el detalle de bitácora y asigna tonos legibles por estado', () => {
  assert.deepEqual(partesDetalleEvento('Filas: 1206 | Sellers: 280 | Alcanzables: 274'), [
    'Filas: 1206',
    'Sellers: 280',
    'Alcanzables: 274',
  ]);
  assert.deepEqual(partesDetalleEvento('Detalle sin separador'), ['Detalle sin separador']);
  assert.equal(tonoMensajeEstadoEnvio('RECIBIDO'), 'neutral');
  assert.equal(tonoMensajeEstadoEnvio('QA_ALERTA'), 'warning');
  assert.equal(tonoMensajeEstadoEnvio('QA_ERROR'), 'error');
  assert.equal(tonoMensajeEstadoEnvio('ERROR'), 'error');
  assert.equal(tonoMensajeEstadoEnvio('ERROR_ENVIO'), 'error');
});

test('muestra la decisión manual como aprobación o rechazo y valida el motivo', () => {
  assert.equal(etiquetaEstadoEnvio('QA_ALERTA', 'APROBAR'), 'Aprobado manualmente');
  assert.equal(mensajeEstadoEnvio('QA_ALERTA', 'APROBAR'), 'La solicitud quedó habilitada para envío. Los sellers no válidos se excluyen.');
  assert.equal(tonoMensajeEstadoEnvio('QA_ALERTA', 'APROBAR'), 'success');
  assert.equal(etiquetaEstadoEnvio('RECHAZADO'), 'Rechazado');
  assert.equal(tonoMensajeEstadoEnvio('RECHAZADO'), 'error');

  assert.match(validarMotivoDecision('corto'), /10 caracteres/);
  assert.match(validarMotivoDecision('motivo con\nsalto'), /saltos de línea/);
  assert.match(validarMotivoDecision('a'.repeat(501)), /500 caracteres/);
  assert.equal(validarMotivoDecision('Revisión manual válida'), '');
});

test('acepta los datos de solicitud y archivo válidos', () => {
  assert.deepEqual(validarSolicitudEnvio({ form, file: archivo, catalogos }), {});
});

test('filtra los MIDs por país y exige que país y MID coincidan', () => {
  assert.equal(obtenerMidsPorPais(mids, 'CL').length, 3);
  assert.equal(obtenerMidsPorPais(mids, 'CO').length, 2);
  assert.equal(obtenerMidsPorPais(mids, 'PE').length, 2);
  assert.deepEqual(obtenerMidsPorPais(mids, ''), []);

  const errors = validarSolicitudEnvio({
    form: { ...form, pais: 'CO' },
    file: archivo,
    catalogos,
  });
  assert.match(errors.mid_id, /corresponda al país/);
});

test('valida campos requeridos, catálogo y formato del nombre', () => {
  const errors = validarSolicitudEnvio({
    form: {
      ...form,
      nombre_envio: 'nombre con espacios',
      nombre_template: '  ',
      area: 'Otra área',
      pais: '',
      mid_id: '999',
      sheet_name: '',
    },
    file: archivo,
    catalogos,
  });

  assert.match(errors.nombre_envio, /sin espacios/);
  assert.match(errors.nombre_template, /obligatorio/);
  assert.match(errors.area, /área válida/);
  assert.match(errors.pais, /país válido/);
  assert.match(errors.mid_id, /MID válido/);
  assert.match(errors.sheet_name, /hoja es obligatorio/);
});

test('limita el nombre del envío a 64 caracteres', () => {
  assert.deepEqual(validarSolicitudEnvio({
    form: { ...form, nombre_envio: 'A'.repeat(64) },
    file: archivo,
    catalogos,
  }), {});
  assert.match(validarSolicitudEnvio({
    form: { ...form, nombre_envio: 'A'.repeat(65) },
    file: archivo,
    catalogos,
  }).nombre_envio, /64 caracteres/);
});

test('acepta el límite de 20 MB y rechaza el primer byte sobre el límite', () => {
  assert.deepEqual(validarSolicitudEnvio({
    form,
    file: { name: 'limite.xlsx', size: ENVIOS_MAX_FILE_BYTES },
    catalogos,
  }), {});
  assert.match(validarSolicitudEnvio({
    form,
    file: { name: 'grande.xlsx', size: ENVIOS_MAX_FILE_BYTES + 1 },
    catalogos,
  }).archivo, /20 MB/);
});

test('rechaza archivos vacíos y extensiones distintas de xlsx, incluido csv', () => {
  assert.match(validarSolicitudEnvio({
    form,
    file: null,
    catalogos,
  }).archivo, /Adjunta/);
  assert.match(validarSolicitudEnvio({
    form,
    file: { name: 'vacio.xlsx', size: 0 },
    catalogos,
  }).archivo, /vacío/);
  assert.match(validarSolicitudEnvio({
    form,
    file: { name: 'solicitud.xlsm', size: 1024 },
    catalogos,
  }).archivo, /\.xlsx/);
  assert.match(validarSolicitudEnvio({
    form,
    file: { name: 'solicitud.csv', size: 1024 },
    catalogos,
  }).archivo, /\.xlsx/);
});
