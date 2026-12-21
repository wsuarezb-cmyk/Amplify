/**
 * Rutas de Pitch.
 * Fuente única de verdad — no hardcodear rutas en los componentes.
 */

export const ROUTES = {
  REPORTERIA:       '/reporteria',
  PLANNER:          '/planner',
  TRACE:            '/trace',
  CALIBRACION:      '/calibracion',
  CALIBRACION_CASO: '/calibracion/caso/:interaction_id',
  GLOSARIO:         '/glosario',
  ENVIOS:           '/envios-manuales',
  NOT_FOUND:        '*',
};
