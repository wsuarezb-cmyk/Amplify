import { useEffect, useRef, useState } from 'react';
import {
  ArrowClockwiseRegular,
  ArrowDownloadRegular,
  CheckmarkCircleRegular,
  CopyRegular,
  DocumentRegular,
} from '@fluentui/react-icons';
import {
  createEnviosSolicitud,
  decidirEnviosSolicitud,
  descargarEnviosDataExtension,
  getEnviosCatalogos,
  getEnviosSolicitud,
  getEnviosSolicitudes,
  getEnviosSolicitudesPorAprobar,
} from '../services/api.js';
import { useAuth } from '../contexts/AuthContext.jsx';
import {
  etiquetaEstadoEnvio,
  mensajeEstadoEnvio,
  obtenerMidsPorPais,
  partesDetalleEvento,
  tonoMensajeEstadoEnvio,
  validarMotivoDecision,
  validarSolicitudEnvio,
} from '../utils/enviosManuales.js';
import './EnviosManuales.css';

const EMPTY_FORM = {
  nombre_envio: '',
  nombre_template: '',
  area: '',
  pais: '',
  mid_id: '',
  sheet_name: '',
};

function formatFileSize(bytes) {
  if (bytes < 1024 * 1024) return `${Math.max(1, Math.round(bytes / 1024))} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function formatDateTime(value) {
  if (!value) return 'Fecha no disponible';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return 'Fecha no disponible';
  return new Intl.DateTimeFormat('es-CL', {
    dateStyle: 'medium',
    timeStyle: 'short',
  }).format(date);
}

function CopyRequestId({ requestId }) {
  const [copyStatus, setCopyStatus] = useState('');
  const statusTimerRef = useRef(null);

  useEffect(() => {
    return () => window.clearTimeout(statusTimerRef.current);
  }, []);

  function showCopyStatus(status) {
    setCopyStatus(status);
    window.clearTimeout(statusTimerRef.current);
    statusTimerRef.current = window.setTimeout(() => setCopyStatus(''), 2000);
  }

  async function copyRequestId() {
    try {
      if (typeof navigator === 'undefined' || !navigator.clipboard?.writeText) {
        throw new Error('Clipboard API no disponible');
      }
      await navigator.clipboard.writeText(requestId);
      showCopyStatus('Copiado');
    } catch {
      showCopyStatus('No se pudo copiar');
    }
  }

  return (
    <span className="envios-copy-request">
      <button
        type="button"
        className="envios-copy-request-button"
        aria-label="Copiar número de solicitud"
        title="Copiar número de solicitud"
        onClick={copyRequestId}
      >
        <CopyRegular aria-hidden="true" />
      </button>
      <span className="envios-copy-request-status" aria-live="polite">{copyStatus}</span>
    </span>
  );
}

function DownloadDataExtension({ requestId }) {
  const [downloading, setDownloading] = useState(false);
  const [error, setError] = useState('');

  async function download() {
    setDownloading(true);
    setError('');
    try {
      const { blob, filename } = await descargarEnviosDataExtension(requestId);
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      link.download = filename;
      document.body.append(link);
      link.click();
      link.remove();
      URL.revokeObjectURL(url);
    } catch (downloadError) {
      setError(downloadError.message || 'No se pudo descargar la Data Extension.');
    } finally {
      setDownloading(false);
    }
  }

  return (
    <div className="envios-decision-actions">
      <button type="button" className="envios-secondary" onClick={download} disabled={downloading}>
        <ArrowDownloadRegular aria-hidden="true" />
        {downloading ? 'Descargando…' : 'Descargar Data Extension'}
      </button>
      {error && <p className="envios-message error" role="alert">{error}</p>}
    </div>
  );
}

export default function EnviosManuales() {
  const { user } = useAuth();
  const isAdmin = user?.role === 'ADMIN';
  const [activeView, setActiveView] = useState('form');
  const [form, setForm] = useState(EMPTY_FORM);
  const [file, setFile] = useState(null);
  const [draggingFile, setDraggingFile] = useState(false);
  const [catalogos, setCatalogos] = useState(null);
  const [catalogosLoading, setCatalogosLoading] = useState(true);
  const [catalogosError, setCatalogosError] = useState('');
  const [catalogosAttempt, setCatalogosAttempt] = useState(0);
  const [errors, setErrors] = useState({});
  const [requestError, setRequestError] = useState('');
  const [submission, setSubmission] = useState(null);
  const [submitting, setSubmitting] = useState(false);
  const [progress, setProgress] = useState(0);
  const [requests, setRequests] = useState([]);
  const [requestsLoading, setRequestsLoading] = useState(false);
  const [requestsError, setRequestsError] = useState('');
  const [requestsHasMore, setRequestsHasMore] = useState(false);
  const [selectedRequestId, setSelectedRequestId] = useState(null);
  const [selectedRequest, setSelectedRequest] = useState(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState('');
  const [decisionAction, setDecisionAction] = useState('');
  const [decisionReason, setDecisionReason] = useState('');
  const [decisionError, setDecisionError] = useState('');
  const [decisionSubmitting, setDecisionSubmitting] = useState(false);
  const submittingRef = useRef(false);
  const detailRequestRef = useRef(0);
  const fileInputRef = useRef(null);
  const decisionDialogRef = useRef(null);

  useEffect(() => {
    if (activeView !== 'form' || submission) return undefined;

    function preventBrowserFileDrop(event) {
      if (Array.from(event.dataTransfer?.types ?? []).includes('Files')) {
        event.preventDefault();
      }
    }

    window.addEventListener('dragover', preventBrowserFileDrop);
    window.addEventListener('drop', preventBrowserFileDrop);
    return () => {
      window.removeEventListener('dragover', preventBrowserFileDrop);
      window.removeEventListener('drop', preventBrowserFileDrop);
    };
  }, [activeView, submission]);

  useEffect(() => {
    let active = true;
    setCatalogosLoading(true);
    setCatalogosError('');
    getEnviosCatalogos()
      .then(data => {
        if (active) setCatalogos(data);
      })
      .catch(() => {
        if (active) setCatalogosError('No fue posible cargar las opciones del formulario.');
      })
      .finally(() => {
        if (active) setCatalogosLoading(false);
      });
    return () => { active = false; };
  }, [catalogosAttempt]);

  useEffect(() => {
    const dialog = decisionDialogRef.current;
    if (!dialog) return;
    if (decisionAction && !dialog.open) dialog.showModal();
    if (!decisionAction && dialog.open) dialog.close();
  }, [decisionAction]);

  const countryMids = obtenerMidsPorPais(catalogos?.mids, form.pais);
  const formDisabled = submitting || catalogosLoading || Boolean(catalogosError);
  const selectedLatestEvent = selectedRequest?.eventos?.[
    (selectedRequest.eventos?.length ?? 0) - 1
  ] ?? null;

  async function loadRequests({ append = false, source = activeView } = {}) {
    setRequestsLoading(true);
    setRequestsError('');
    const offset = append ? requests.length : 0;
    try {
      const requestOptions = { limit: 25, offset };
      const result = source === 'approvals'
        ? await getEnviosSolicitudesPorAprobar(requestOptions)
        : await getEnviosSolicitudes(requestOptions);
      setRequests(current => append ? [...current, ...result.items] : result.items);
      setRequestsHasMore(result.has_more);
      return true;
    } catch (error) {
      setRequestsError(error.message || 'No se pudieron cargar las solicitudes.');
      return false;
    } finally {
      setRequestsLoading(false);
    }
  }

  async function loadRequestDetail(requestId) {
    const currentRequest = ++detailRequestRef.current;
    setSelectedRequestId(requestId);
    setSelectedRequest(null);
    setDetailLoading(true);
    setDetailError('');
    try {
      const detail = await getEnviosSolicitud(requestId);
      if (currentRequest === detailRequestRef.current) setSelectedRequest(detail);
    } catch (error) {
      if (currentRequest === detailRequestRef.current) {
        setDetailError(error.message || 'No se pudo cargar el historial de la solicitud.');
      }
    } finally {
      if (currentRequest === detailRequestRef.current) setDetailLoading(false);
    }
  }

  async function refreshTracking() {
    const refreshed = await loadRequests({ source: activeView });
    if (refreshed && selectedRequestId) await loadRequestDetail(selectedRequestId);
  }

  function openTracking() {
    setActiveView('tracking');
    setSelectedRequestId(null);
    setSelectedRequest(null);
    void loadRequests({ source: 'tracking' });
  }

  function openApprovals() {
    setActiveView('approvals');
    setSelectedRequestId(null);
    setSelectedRequest(null);
    setDecisionError('');
    void loadRequests({ source: 'approvals' });
  }

  function openDecision(action) {
    setDecisionAction(action);
    setDecisionReason('');
    setDecisionError('');
  }

  function closeDecision() {
    if (decisionSubmitting) return;
    setDecisionAction('');
    setDecisionReason('');
    setDecisionError('');
  }

  async function submitDecision(event) {
    event.preventDefault();
    if (!selectedRequest || !decisionAction || decisionSubmitting) return;
    const reasonError = validarMotivoDecision(decisionReason);
    if (reasonError) {
      setDecisionError(reasonError);
      return;
    }

    setDecisionSubmitting(true);
    setDecisionError('');
    try {
      await decidirEnviosSolicitud(selectedRequest.request_id, {
        accion: decisionAction,
        motivo: decisionReason,
        estado_esperado: selectedRequest.estado,
        ts_esperado: selectedRequest.estado_ts,
      });
      setDecisionAction('');
      setDecisionReason('');
      await refreshTracking();
    } catch (error) {
      if (error.status === 409) {
        setDecisionAction('');
        setDecisionReason('');
        setDecisionError('El estado cambió; se actualizó el detalle. Revisa antes de decidir nuevamente.');
        await refreshTracking();
      } else {
        setDecisionError(error.message || 'No se pudo registrar la decisión.');
      }
    } finally {
      setDecisionSubmitting(false);
    }
  }

  function updateForm(event) {
    const { name, value } = event.target;
    setForm(current => ({
      ...current,
      [name]: value,
      ...(name === 'pais' ? { mid_id: '' } : {}),
    }));
    setErrors(current => ({
      ...current,
      [name]: undefined,
      ...(name === 'pais' ? { mid_id: undefined } : {}),
    }));
    setRequestError('');
  }

  function updateFile(files) {
    const selectedFiles = Array.from(files ?? []);
    setRequestError('');
    if (selectedFiles.length > 1) {
      setFile(null);
      setErrors(current => ({ ...current, archivo: 'Adjunta un solo archivo.' }));
      if (fileInputRef.current) fileInputRef.current.value = '';
      return;
    }

    const selectedFile = selectedFiles[0] ?? null;
    setFile(selectedFile);
    const validationErrors = validarSolicitudEnvio({ form, file: selectedFile, catalogos });
    setErrors(current => ({ ...current, archivo: validationErrors.archivo }));
  }

  function handleFileDragOver(event) {
    event.preventDefault();
    if (formDisabled) {
      event.dataTransfer.dropEffect = 'none';
      return;
    }
    event.dataTransfer.dropEffect = 'copy';
    if (Array.from(event.dataTransfer.types ?? []).includes('Files')) {
      setDraggingFile(true);
    }
  }

  function handleFileDrop(event) {
    event.preventDefault();
    event.stopPropagation();
    setDraggingFile(false);
    if (!formDisabled) updateFile(event.dataTransfer.files);
  }

  async function submitRequest(event) {
    event.preventDefault();
    if (submittingRef.current) return;

    const validationErrors = validarSolicitudEnvio({ form, file, catalogos });
    setErrors(validationErrors);
    if (Object.keys(validationErrors).length > 0) return;

    submittingRef.current = true;
    setSubmitting(true);
    setProgress(0);
    setRequestError('');

    const payload = new FormData();
    payload.append('nombre_envio', form.nombre_envio.trim());
    payload.append('nombre_template', form.nombre_template.trim());
    payload.append('area', form.area);
    payload.append('mid_id', form.mid_id);
    payload.append('sheet_name', form.sheet_name.trim());
    payload.append('archivo', file, file.name);

    try {
      setSubmission(await createEnviosSolicitud(payload, setProgress));
    } catch (error) {
      setRequestError(error.message || 'No se pudo registrar la solicitud.');
    } finally {
      submittingRef.current = false;
      setSubmitting(false);
    }
  }

  function resetForm() {
    setForm(EMPTY_FORM);
    setFile(null);
    setErrors({});
    setRequestError('');
    setSubmission(null);
    setProgress(0);
    if (fileInputRef.current) fileInputRef.current.value = '';
  }

  return (
    <section className="envios-page">
      <header className="envios-heading">
        <div>
          <p className="envios-eyebrow"><DocumentRegular /> OPERACIÓN DE COMUNICACIONES</p>
          <h1>Envíos manuales</h1>
          <p>Registra una solicitud y adjunta el archivo Excel para iniciar su procesamiento.</p>
        </div>
      </header>

      <div className="envios-tabs" role="tablist" aria-label="Envíos manuales">
        <button
          type="button"
          role="tab"
          aria-selected={activeView === 'form'}
          className={activeView === 'form' ? 'active' : ''}
          onClick={() => setActiveView('form')}
        >
          Nueva solicitud
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={activeView === 'tracking'}
          className={activeView === 'tracking' ? 'active' : ''}
          onClick={openTracking}
        >
          Mis solicitudes
        </button>
        {isAdmin && (
          <button
            type="button"
            role="tab"
            aria-selected={activeView === 'approvals'}
            className={activeView === 'approvals' ? 'active' : ''}
            onClick={openApprovals}
          >
            Por aprobar
          </button>
        )}
      </div>

      {activeView === 'form' && catalogosError && (
        <div className="envios-message error" role="alert">
          <span>{catalogosError}</span>
          <button type="button" onClick={() => setCatalogosAttempt(value => value + 1)}>
            Reintentar
          </button>
        </div>
      )}

      {activeView === 'tracking' || activeView === 'approvals' ? (
        <section className="envios-tracking">
          <div className="envios-tracking-heading">
            <div>
              <h2>{activeView === 'approvals' ? 'Por aprobar' : 'Mis solicitudes'}</h2>
              <p>
                {activeView === 'approvals'
                  ? 'Solicitudes en QA_ERROR o QA_ALERTA que esperan una decisión.'
                  : 'Los estados se actualizan cuando el proceso externo registra un nuevo evento.'}
              </p>
            </div>
            <button
              type="button"
              className="envios-secondary"
              onClick={refreshTracking}
              disabled={requestsLoading}
            >
              <ArrowClockwiseRegular />
              {requestsLoading
                ? 'Actualizando…'
                : activeView === 'approvals' ? 'Actualizar cola' : 'Actualizar estados'}
            </button>
          </div>

          {requestsError && <p className="envios-message error" role="alert">{requestsError}</p>}
          {decisionError && !decisionAction && (
            <p className="envios-message error" role="alert">{decisionError}</p>
          )}
          {requestsLoading && requests.length === 0 && (
            <p className="envios-loading" role="status">
              {activeView === 'approvals' ? 'Cargando solicitudes por aprobar…' : 'Cargando tus solicitudes…'}
            </p>
          )}
          {!requestsLoading && !requestsError && requests.length === 0 && (
            <p className="envios-empty">
              {activeView === 'approvals'
                ? 'No hay solicitudes por aprobar.'
                : 'Aún no tienes solicitudes registradas.'}
            </p>
          )}

          {requests.length > 0 && (
            <div className="envios-tracking-layout">
              <div
                className="envios-request-list"
                aria-label={activeView === 'approvals' ? 'Solicitudes por aprobar' : 'Solicitudes registradas'}
              >
                {requests.map(request => (
                  <button
                    type="button"
                    key={request.request_id}
                    className={`envios-request-item${selectedRequestId === request.request_id ? ' active' : ''}`}
                    onClick={() => loadRequestDetail(request.request_id)}
                  >
                    <span className="envios-request-item-top">
                      <strong>{request.nombre_envio || 'Solicitud manual'}</strong>
                      <span className="envios-state">
                        {etiquetaEstadoEnvio(request.estado, request.decision_manual)}
                      </span>
                    </span>
                    <code>{request.request_id}</code>
                    <span>{[request.area, request.pais, request.mid].filter(Boolean).join(' · ')}</span>
                    <small>Creada: {formatDateTime(request.created_at)}</small>
                  </button>
                ))}
                {requestsHasMore && (
                  <button
                    type="button"
                    className="envios-load-more"
                    onClick={() => loadRequests({ append: true })}
                    disabled={requestsLoading}
                  >
                    {requestsLoading ? 'Cargando…' : 'Ver más solicitudes'}
                  </button>
                )}
              </div>

              <section className="envios-history" aria-live="polite">
                {!selectedRequestId && (
                  <p className="envios-empty">Selecciona una solicitud para ver su línea de tiempo.</p>
                )}
                {detailLoading && <p className="envios-loading" role="status">Cargando historial…</p>}
                {detailError && <p className="envios-message error" role="alert">{detailError}</p>}
                {selectedRequest && (
                  <>
                    <div className="envios-history-heading">
                      <div>
                        <div className="envios-request-id-inline">
                          <code>{selectedRequest.request_id}</code>
                          <CopyRequestId requestId={selectedRequest.request_id} />
                        </div>
                        <h3>{selectedRequest.nombre_envio || 'Solicitud manual'}</h3>
                        <p>{[selectedRequest.area, selectedRequest.pais, selectedRequest.mid].filter(Boolean).join(' · ')}</p>
                      </div>
                      <span className="envios-state">
                        {etiquetaEstadoEnvio(
                          selectedRequest.estado,
                          selectedLatestEvent?.decision_manual,
                        )}
                      </span>
                    </div>
                    {mensajeEstadoEnvio(
                      selectedRequest.estado,
                      selectedLatestEvent?.decision_manual,
                    ) && (
                      <p
                        className={`envios-state-message envios-state-message--${tonoMensajeEstadoEnvio(
                          selectedRequest.estado,
                          selectedLatestEvent?.decision_manual,
                        )}`}
                        role="status"
                      >
                        {mensajeEstadoEnvio(
                          selectedRequest.estado,
                          selectedLatestEvent?.decision_manual,
                        )}
                      </p>
                    )}
                    {selectedRequest.puede_descargar_de && (
                      <DownloadDataExtension
                        key={selectedRequest.request_id}
                        requestId={selectedRequest.request_id}
                      />
                    )}
                    {selectedRequest.puede_decidir && (
                      <div className="envios-decision-actions">
                        <button
                          type="button"
                          className="envios-primary"
                          onClick={() => openDecision('APROBAR')}
                        >
                          Aprobar
                        </button>
                        <button
                          type="button"
                          className="envios-secondary envios-reject-button"
                          onClick={() => openDecision('RECHAZAR')}
                        >
                          Rechazar
                        </button>
                      </div>
                    )}
                    <h4>Línea de tiempo</h4>
                    {selectedRequest.eventos.length ? (
                      <ol className="envios-timeline">
                        {selectedRequest.eventos.map((event, index) => (
                          <li key={`${event.estado}-${event.ts || index}`}>
                            <span className="envios-timeline-dot" />
                            <div>
                              <strong>{etiquetaEstadoEnvio(event.estado, event.decision_manual)}</strong>
                              <time>{formatDateTime(event.ts)}</time>
                              {mensajeEstadoEnvio(event.estado, event.decision_manual) && (
                                <p className={`envios-event-message envios-event-message--${tonoMensajeEstadoEnvio(event.estado, event.decision_manual)}`}>
                                  {mensajeEstadoEnvio(event.estado, event.decision_manual)}
                                </p>
                              )}
                              {event.estado !== 'RECIBIDO' && event.detalle && (
                                <div className="envios-event-detail">
                                  {partesDetalleEvento(event.detalle).map((part, partIndex) => (
                                    <span key={`${part}-${partIndex}`}>{part}</span>
                                  ))}
                                </div>
                              )}
                            </div>
                          </li>
                        ))}
                      </ol>
                    ) : (
                      <p className="envios-empty">No hay eventos de estado registrados.</p>
                    )}
                  </>
                )}
              </section>
            </div>
          )}
          <dialog
            ref={decisionDialogRef}
            className="envios-decision-dialog"
            onCancel={event => {
              event.preventDefault();
              closeDecision();
            }}
          >
            <form onSubmit={submitDecision}>
              <h2>{decisionAction === 'APROBAR' ? 'Aprobar solicitud' : 'Rechazar solicitud'}</h2>
              {selectedRequest && (
                <>
                  <p>Solicitud <code>{selectedRequest.request_id}</code></p>
                  <p className="envios-decision-summary">
                    Resumen QA: {selectedLatestEvent?.detalle || 'No hay detalle adicional.'}
                  </p>
                </>
              )}
              {decisionAction === 'APROBAR' ? (
                <p>La solicitud quedará habilitada para envío. Los sellers no válidos se excluyen.</p>
              ) : (
                <p>La solicitud quedará rechazada y no se enviará.</p>
              )}
              <label htmlFor="envios-decision-reason">Motivo obligatorio</label>
              <textarea
                id="envios-decision-reason"
                rows="4"
                maxLength={500}
                value={decisionReason}
                onChange={event => {
                  setDecisionReason(event.target.value);
                  setDecisionError('');
                }}
                aria-describedby="envios-decision-reason-hint"
                disabled={decisionSubmitting}
              />
              <small id="envios-decision-reason-hint">
                Al menos 10 caracteres sin contar espacios; máximo 500, sin saltos de línea.
              </small>
              {decisionError && decisionAction && (
                <p className="envios-message error" role="alert">{decisionError}</p>
              )}
              <div className="envios-decision-dialog-actions">
                <button
                  type="button"
                  className="envios-secondary"
                  onClick={closeDecision}
                  disabled={decisionSubmitting}
                >
                  Cancelar
                </button>
                <button
                  type="submit"
                  className={decisionAction === 'APROBAR' ? 'envios-primary' : 'envios-danger'}
                  disabled={decisionSubmitting || Boolean(validarMotivoDecision(decisionReason))}
                >
                  {decisionSubmitting
                    ? 'Registrando…'
                    : decisionAction === 'APROBAR' ? 'Confirmar aprobación' : 'Confirmar rechazo'}
                </button>
              </div>
            </form>
          </dialog>
        </section>
      ) : submission ? (
        <section className="envios-confirmation" role="status" aria-live="polite">
          <CheckmarkCircleRegular className="envios-confirmation-icon" />
          <p className="envios-eyebrow">SOLICITUD RECIBIDA</p>
          <h2>{submission.existente ? 'Esta solicitud ya estaba registrada' : 'Solicitud registrada'}</h2>
          <p>
            {submission.existente
              ? 'Encontramos una solicitud idéntica reciente y conservamos su registro.'
              : 'El archivo y los datos fueron recibidos. Puedes guardar este identificador para futuras consultas.'}
          </p>
          <div className="envios-request-id">
            <span>Número de solicitud</span>
            <div className="envios-request-id-inline">
              <code>{submission.request_id}</code>
              <CopyRequestId requestId={submission.request_id} />
            </div>
          </div>
          <p className="envios-confirmation-state">Estado inicial: <strong>{submission.estado}</strong></p>
          <button className="envios-primary" type="button" onClick={resetForm}>
            Crear otra solicitud
          </button>
        </section>
      ) : (
        <div className="envios-content">
          <form className="envios-card" onSubmit={submitRequest} noValidate>
            <div className="envios-card-heading">
              <h2>Datos de la solicitud</h2>
              <p>Completa todos los campos marcados como obligatorios.</p>
            </div>

            {catalogosLoading ? (
              <p className="envios-loading" role="status">Cargando opciones del formulario…</p>
            ) : (
              <>
                <div className="envios-fields">
                  <label className="envios-field" htmlFor="envios-nombre">
                    Nombre del envío <span>*</span>
                    <input
                      id="envios-nombre"
                      name="nombre_envio"
                      value={form.nombre_envio}
                      onChange={updateForm}
                      maxLength={64}
                      placeholder="Ej. Campana_Sellers_Oct"
                      required
                      aria-invalid={Boolean(errors.nombre_envio)}
                      aria-describedby={errors.nombre_envio ? 'envios-nombre-error' : 'envios-nombre-hint'}
                      disabled={formDisabled}
                    />
                    {errors.nombre_envio
                      ? <small id="envios-nombre-error" className="envios-field-error">{errors.nombre_envio}</small>
                      : <small id="envios-nombre-hint">Hasta 64 caracteres; sin espacios ni caracteres especiales.</small>}
                  </label>

                  <label className="envios-field" htmlFor="envios-template">
                    Nombre del template <span>*</span>
                    <input
                      id="envios-template"
                      name="nombre_template"
                      value={form.nombre_template}
                      onChange={updateForm}
                      placeholder="Nombre del template"
                      required
                      aria-invalid={Boolean(errors.nombre_template)}
                      aria-describedby={errors.nombre_template ? 'envios-template-error' : undefined}
                      disabled={formDisabled}
                    />
                    {errors.nombre_template && <small id="envios-template-error" className="envios-field-error">{errors.nombre_template}</small>}
                  </label>

                  <label className="envios-field" htmlFor="envios-area">
                    Área <span>*</span>
                    <select
                      id="envios-area"
                      name="area"
                      value={form.area}
                      onChange={updateForm}
                      required
                      aria-invalid={Boolean(errors.area)}
                      aria-describedby={errors.area ? 'envios-area-error' : undefined}
                      disabled={formDisabled}
                    >
                      <option value="">Selecciona un área</option>
                      {catalogos?.areas?.map(area => <option value={area} key={area}>{area}</option>)}
                    </select>
                    {errors.area && <small id="envios-area-error" className="envios-field-error">{errors.area}</small>}
                  </label>

                  <label className="envios-field" htmlFor="envios-pais">
                    País <span>*</span>
                    <select
                      id="envios-pais"
                      name="pais"
                      value={form.pais}
                      onChange={updateForm}
                      required
                      aria-invalid={Boolean(errors.pais)}
                      aria-describedby={errors.pais ? 'envios-pais-error' : undefined}
                      disabled={formDisabled}
                    >
                      <option value="">Selecciona un país</option>
                      {catalogos?.paises?.map(pais => (
                        <option value={pais} key={pais}>{pais}</option>
                      ))}
                    </select>
                    {errors.pais && <small id="envios-pais-error" className="envios-field-error">{errors.pais}</small>}
                  </label>

                  <label className="envios-field" htmlFor="envios-mid">
                    MID <span>*</span>
                    <select
                      id="envios-mid"
                      name="mid_id"
                      value={form.mid_id}
                      onChange={updateForm}
                      required
                      aria-invalid={Boolean(errors.mid_id)}
                      aria-describedby={errors.mid_id ? 'envios-mid-error' : undefined}
                      disabled={formDisabled || !form.pais}
                    >
                      <option value="">{form.pais ? 'Selecciona un MID' : 'Selecciona primero un país'}</option>
                      {countryMids.map(mid => (
                        <option value={mid.mid_id} key={mid.mid_id}>
                          {mid.nombre_mid} · {mid.pais} ({mid.mid_id})
                        </option>
                      ))}
                    </select>
                    {errors.mid_id && <small id="envios-mid-error" className="envios-field-error">{errors.mid_id}</small>}
                  </label>

                  <label className="envios-field" htmlFor="envios-hoja">
                    Nombre de la hoja <span>*</span>
                    <input
                      id="envios-hoja"
                      name="sheet_name"
                      value={form.sheet_name}
                      onChange={updateForm}
                      placeholder="Ej. Hoja1"
                      required
                      aria-invalid={Boolean(errors.sheet_name)}
                      aria-describedby={errors.sheet_name ? 'envios-hoja-error' : undefined}
                      disabled={formDisabled}
                    />
                    {errors.sheet_name && <small id="envios-hoja-error" className="envios-field-error">{errors.sheet_name}</small>}
                  </label>
                </div>

                <div className="envios-field envios-file-field">
                  <label htmlFor="envios-archivo">Archivo Excel (.xlsx) <span>*</span></label>
                  <div
                    className={`envios-file-dropzone${draggingFile ? ' is-dragging' : ''}${formDisabled ? ' is-disabled' : ''}`}
                    onDragEnter={event => {
                      if (Array.from(event.dataTransfer?.types ?? []).includes('Files')) {
                        setDraggingFile(true);
                      }
                    }}
                    onDragOver={handleFileDragOver}
                    onDragLeave={event => {
                      if (!event.currentTarget.contains(event.relatedTarget)) {
                        setDraggingFile(false);
                      }
                    }}
                    onDrop={handleFileDrop}
                  >
                    <span className="envios-file-drop-prompt">Arrastra tu archivo Excel aquí o selecciónalo</span>
                    <input
                      ref={fileInputRef}
                      id="envios-archivo"
                      type="file"
                      accept=".xlsx"
                      onChange={event => updateFile(event.target.files)}
                      aria-invalid={Boolean(errors.archivo)}
                      aria-describedby={errors.archivo ? 'envios-archivo-error' : 'envios-archivo-hint'}
                      disabled={formDisabled}
                    />
                  </div>
                  {errors.archivo
                    ? <small id="envios-archivo-error" className="envios-field-error">{errors.archivo}</small>
                    : <small id="envios-archivo-hint">Un solo archivo, hasta 20 MB. No se aceptan archivos .xls ni .xlsm.</small>}
                  {file && (
                    <span className="envios-file-selected">
                      <DocumentRegular />
                      <span>{file.name} · {formatFileSize(file.size)}</span>
                    </span>
                  )}
                </div>

                {requestError && <p className="envios-message error" role="alert">{requestError}</p>}

                {submitting && (
                  <div className="envios-progress" role="status" aria-live="polite">
                    <div
                      className="envios-progress-track"
                      role="progressbar"
                      aria-label="Progreso de carga"
                      aria-valuemin="0"
                      aria-valuemax="100"
                      aria-valuenow={progress}
                    >
                      <span style={{ width: `${progress}%` }} />
                    </div>
                    <p>{progress >= 100 ? 'Archivo cargado; registrando la solicitud…' : `Subiendo archivo… ${progress}%`}</p>
                  </div>
                )}

                <div className="envios-actions">
                  <button className="envios-primary" type="submit" disabled={formDisabled}>
                    {submitting ? 'Enviando…' : 'Enviar solicitud'}
                  </button>
                </div>
              </>
            )}
          </form>

          <aside className="envios-info-card">
            <h2>Antes de enviar</h2>
            <ul>
              <li>Verifica que el nombre de la hoja exista en el Excel.</li>
              <li>Selecciona primero el país y luego el MID correspondiente.</li>
              <li>Adjunta un archivo .xlsx de hasta 20 MB.</li>
            </ul>
            <p>Amplify registra la solicitud. El procesamiento del Excel ocurre fuera de esta aplicación.</p>
          </aside>
        </div>
      )}
    </section>
  );
}
