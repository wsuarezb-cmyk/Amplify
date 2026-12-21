import { useEffect, useRef, useState } from 'react';
import { CheckmarkCircleRegular, DocumentRegular } from '@fluentui/react-icons';
import {
  createEnviosSolicitud,
  getEnviosCatalogos,
} from '../services/api.js';
import { validarSolicitudEnvio } from '../utils/enviosManuales.js';
import './EnviosManuales.css';

const EMPTY_FORM = {
  nombre_envio: '',
  nombre_template: '',
  area: '',
  mid_id: '',
  sheet_name: '',
};

function formatFileSize(bytes) {
  if (bytes < 1024 * 1024) return `${Math.max(1, Math.round(bytes / 1024))} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

export default function EnviosManuales() {
  const [form, setForm] = useState(EMPTY_FORM);
  const [file, setFile] = useState(null);
  const [catalogos, setCatalogos] = useState(null);
  const [catalogosLoading, setCatalogosLoading] = useState(true);
  const [catalogosError, setCatalogosError] = useState('');
  const [catalogosAttempt, setCatalogosAttempt] = useState(0);
  const [errors, setErrors] = useState({});
  const [requestError, setRequestError] = useState('');
  const [submission, setSubmission] = useState(null);
  const [submitting, setSubmitting] = useState(false);
  const [progress, setProgress] = useState(0);
  const submittingRef = useRef(false);
  const fileInputRef = useRef(null);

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

  const selectedMid = catalogos?.mids?.find(mid => mid.mid_id === form.mid_id);
  const formDisabled = submitting || catalogosLoading || Boolean(catalogosError);

  function updateForm(event) {
    const { name, value } = event.target;
    setForm(current => ({ ...current, [name]: value }));
    setErrors(current => ({ ...current, [name]: undefined }));
    setRequestError('');
  }

  function updateFile(event) {
    setFile(event.target.files?.[0] ?? null);
    setErrors(current => ({ ...current, archivo: undefined }));
    setRequestError('');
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

      {catalogosError && (
        <div className="envios-message error" role="alert">
          <span>{catalogosError}</span>
          <button type="button" onClick={() => setCatalogosAttempt(value => value + 1)}>
            Reintentar
          </button>
        </div>
      )}

      {submission ? (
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
            <code>{submission.request_id}</code>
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
                      disabled={formDisabled}
                    >
                      <option value="">Selecciona un MID</option>
                      {catalogos?.mids?.map(mid => (
                        <option value={mid.mid_id} key={mid.mid_id}>
                          {mid.nombre_mid} · {mid.pais} ({mid.mid_id})
                        </option>
                      ))}
                    </select>
                    {errors.mid_id && <small id="envios-mid-error" className="envios-field-error">{errors.mid_id}</small>}
                  </label>

                  <label className="envios-field" htmlFor="envios-pais">
                    País
                    <input
                      id="envios-pais"
                      value={selectedMid?.pais ?? ''}
                      placeholder="Se asigna según el MID"
                      readOnly
                      aria-readonly="true"
                    />
                    <small>El país se determina automáticamente a partir del MID.</small>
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

                <label className="envios-field envios-file-field" htmlFor="envios-archivo">
                  Archivo Excel (.xlsx) <span>*</span>
                  <input
                    ref={fileInputRef}
                    id="envios-archivo"
                    type="file"
                    accept=".xlsx"
                    onChange={updateFile}
                    aria-invalid={Boolean(errors.archivo)}
                    aria-describedby={errors.archivo ? 'envios-archivo-error' : 'envios-archivo-hint'}
                    disabled={formDisabled}
                  />
                  {errors.archivo
                    ? <small id="envios-archivo-error" className="envios-field-error">{errors.archivo}</small>
                    : <small id="envios-archivo-hint">Un solo archivo, hasta 20 MB. No se aceptan archivos .xls ni .xlsm.</small>}
                  {file && (
                    <span className="envios-file-selected">
                      <DocumentRegular />
                      <span>{file.name} · {formatFileSize(file.size)}</span>
                    </span>
                  )}
                </label>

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
              <li>Selecciona el MID correspondiente; el país se asigna automáticamente.</li>
              <li>Adjunta un archivo .xlsx de hasta 20 MB.</li>
            </ul>
            <p>Amplify registra la solicitud. El procesamiento del Excel ocurre fuera de esta aplicación.</p>
          </aside>
        </div>
      )}
    </section>
  );
}
