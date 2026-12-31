import test from 'node:test';
import assert from 'node:assert/strict';
import {
  ENVIOS_MAX_FILE_BYTES,
  etiquetaEstadoEnvio,
  mensajeEstadoEnvio,
  validarSolicitudEnvio,
} from './enviosManuales.js';

const catalogos = {
  areas: ['CRM', 'Comercial', 'Sellers'],
  mids: [{ nombre_mid: 'CL_Sellers', mid_id: '520000687', pais: 'CL' }],
};
const form = {
  nombre_envio: 'Campana_2026-10',
  nombre_template: 'Template semanal',
  area: 'CRM',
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

test('acepta los datos de solicitud y archivo válidos', () => {
  assert.deepEqual(validarSolicitudEnvio({ form, file: archivo, catalogos }), {});
});

test('valida campos requeridos, catálogo y formato del nombre', () => {
  const errors = validarSolicitudEnvio({
    form: {
      ...form,
      nombre_envio: 'nombre con espacios',
      nombre_template: '  ',
      area: 'Otra área',
      mid_id: '999',
      sheet_name: '',
    },
    file: archivo,
    catalogos,
  });

  assert.match(errors.nombre_envio, /sin espacios/);
  assert.match(errors.nombre_template, /obligatorio/);
  assert.match(errors.area, /área válida/);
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
