import { useEffect, useMemo, useRef, useState } from "react";
import { useParams } from "react-router-dom";
import axios from "axios";
import Button from "../components/Button";
import { Select, Textarea } from "../components/Field";
import PublicShell from "../components/PublicShell";
import { t, tr, ts, fmtDate, fmtDateTime } from "../i18n";
import "./reviewer-portal.css";

const VERDICT_LABEL = { aprobado: t("Aprobado"), observado: t("Devuelto con observaciones") };
const MAX_COMMENT = 4000;
const MAX_NOTE = 4000;
const DEADLINE_WARNING_DAYS = 3;

function detailOf(err, fallback) {
  const detail = err?.response?.data?.detail;
  if (typeof detail === "string") return ts(detail);
  if (Array.isArray(detail)) return detail.map((d) => ts(d.msg)).join("; ");
  if (err?.response?.status >= 500) return t("El servidor no respondió. Intente de nuevo en unos minutos.");
  if (!err?.response) return t("No hay conexión con la plataforma. Revise su red e intente de nuevo.");
  return fallback;
}

// Borradores en este navegador: si se cierra la pestaña no se pierde lo escrito.
function readDraft(key) {
  try {
    return window.localStorage.getItem(key) || "";
  } catch {
    return "";
  }
}

function writeDraft(key, value) {
  try {
    if (value) window.localStorage.setItem(key, value);
    else window.localStorage.removeItem(key);
  } catch {
    /* sin almacenamiento: el portal funciona igual */
  }
}

function Steps({ current }) {
  const steps = [t("Declaración"), t("Lectura y observaciones"), t("Veredicto")];
  return (
    <ol className="rp-steps" data-testid="portal-steps">
      {steps.map((label, i) => (
        <li key={label} className={i < current ? "is-done" : i === current ? "is-current" : ""}>
          <span className="rp-step-n">{i < current ? "✓" : i + 1}</span>
          {label}
        </li>
      ))}
    </ol>
  );
}

function Decline({ onDecline, sending }) {
  const [open, setOpen] = useState(false);
  const [reason, setReason] = useState("");
  if (!open) {
    return (
      <p className="rp-decline-link">
        <button type="button" className="rp-link" onClick={() => setOpen(true)} data-testid="portal-decline-open">
          {t("No puedo hacer esta revisión")}
        </button>
      </p>
    );
  }
  return (
    <div className="rp-decline" data-testid="portal-decline">
      <h3>{t("Declinar la invitación")}</h3>
      <p className="rp-muted">
        {t("La coordinación del IETS verá que declinó y podrá invitar a otra persona. Este enlace dejará de dar acceso al documento.")}
      </p>
      <Textarea
        id="portal-decline-reason"
        label={t("Motivo (opcional)")}
        rows={2}
        maxLength={2000}
        value={reason}
        onChange={(e) => setReason(e.target.value)}
      />
      <div className="rp-row">
        <Button type="button" variant="secondary" onClick={() => setOpen(false)}>
          {t("Volver")}
        </Button>
        <Button
          type="button"
          variant="danger"
          loading={sending}
          onClick={() => onDecline(reason)}
          data-testid="portal-decline-confirm"
        >
          {t("Declinar la invitación")}
        </Button>
      </div>
    </div>
  );
}

export default function ReviewerPortal() {
  const { token } = useParams();
  const [state, setState] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [coi, setCoi] = useState({ accepted: false, has_conflict: false, statement: "" });
  const [comment, setComment] = useState("");
  const [commentField, setCommentField] = useState("");
  const [editing, setEditing] = useState(null);
  const [removing, setRemoving] = useState(null);
  const [verdict, setVerdict] = useState("aprobado");
  const [note, setNote] = useState("");
  const [sending, setSending] = useState("");
  const [confirming, setConfirming] = useState(false);
  const draftsLoaded = useRef(false);

  const encoded = encodeURIComponent(token || "");
  const draftKey = state?.assignment_id ? `hs-revision-${state.assignment_id}` : "";

  const load = async () => {
    setError("");
    try {
      const { data } = await axios.get(`/api/public/reviews/${encoded}`);
      setState(data);
    } catch (err) {
      setError(detailOf(err, t("No se pudo abrir la invitación.")));
      setState(null);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (token) load();
    else setLoading(false);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [token]);

  useEffect(() => {
    if (!draftKey || draftsLoaded.current) return;
    draftsLoaded.current = true;
    setComment((prev) => prev || readDraft(`${draftKey}-obs`));
    setNote((prev) => prev || readDraft(`${draftKey}-nota`));
    if (["aprobado", "observado"].includes(state?.assignment_status)) setVerdict(state.assignment_status);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [draftKey]);

  useEffect(() => {
    if (draftKey && draftsLoaded.current && !editing) writeDraft(`${draftKey}-obs`, comment);
  }, [draftKey, comment, editing]);

  useEffect(() => {
    if (draftKey && draftsLoaded.current) writeDraft(`${draftKey}-nota`, note);
  }, [draftKey, note]);

  const run = async (name, fallback, action) => {
    setSending(name);
    setError("");
    setNotice("");
    try {
      await action();
    } catch (err) {
      setError(detailOf(err, fallback));
    } finally {
      setSending("");
    }
  };

  const sign = (e) => {
    e.preventDefault();
    run("coi", t("No se pudo registrar la declaración."), async () => {
      const { data } = await axios.post(`/api/public/reviews/${encoded}/coi`, coi);
      setState(data);
      setNotice(t("Declaración registrada. Ya puede leer el documento."));
    });
  };

  const decline = (reason) =>
    run("decline", t("No se pudo declinar la invitación."), async () => {
      const { data } = await axios.post(`/api/public/reviews/${encoded}/decline`, { reason });
      setState(data);
      writeDraft(`${draftKey}-obs`, "");
      writeDraft(`${draftKey}-nota`, "");
    });

  const saveComment = (e) => {
    e.preventDefault();
    run("comment", t("No se pudo comentar."), async () => {
      const payload = { body: comment, field_key: commentField };
      if (editing) await axios.put(`/api/public/reviews/${encoded}/comments/${editing.id}`, payload);
      else await axios.post(`/api/public/reviews/${encoded}/comments`, payload);
      setNotice(editing ? t("Observación corregida.") : t("Observación registrada."));
      setComment("");
      setCommentField("");
      setEditing(null);
      await load();
    });
  };

  const removeComment = (row) =>
    run(`remove-${row.id}`, t("No se pudo retirar la observación."), async () => {
      await axios.delete(`/api/public/reviews/${encoded}/comments/${row.id}`);
      setRemoving(null);
      if (editing?.id === row.id) cancelEdit();
      setNotice(t("Observación retirada."));
      await load();
    });

  const focusComment = () => {
    const el = document.getElementById("portal-comment");
    if (el) {
      el.scrollIntoView({ behavior: "smooth", block: "center" });
      el.focus({ preventScroll: true });
    }
  };

  const observeSection = (key) => {
    setCommentField(key);
    setTimeout(focusComment, 0);
  };

  const startEdit = (row) => {
    setEditing(row);
    setComment(row.body);
    setCommentField(row.field_key || "");
    setRemoving(null);
    setTimeout(focusComment, 0);
  };

  function cancelEdit() {
    setEditing(null);
    setComment("");
    setCommentField("");
  }

  const submit = (e) => {
    e.preventDefault();
    if (!confirming) {
      setConfirming(true);
      return;
    }
    setSending("submit");
    setError("");
    axios
      .post(`/api/public/reviews/${encoded}/submit`, { verdict, note })
      .then(({ data }) => {
        setState(data);
        setNote("");
        setNotice(t("Revisión enviada. Gracias: la coordinación del IETS ya puede verla."));
      })
      .catch((err) => setError(detailOf(err, t("No se pudo enviar la revisión."))))
      .finally(() => {
        setConfirming(false);
        setSending("");
      });
  };

  const labels = state?.field_labels || {};
  const submitted = ["aprobado", "observado"].includes(state?.assignment_status);
  const sections = useMemo(
    () => Object.entries(state?.body || {}).filter(([, value]) => value),
    [state?.body]
  );
  const comments = state?.comments || [];
  const summary = state?.comment_summary || { total: 0, open: 0, resolved: 0 };
  const changed = new Set(state?.changed_since_review || []);
  const perSection = useMemo(() => {
    const out = {};
    for (const c of state?.comments || []) out[c.field_key || ""] = (out[c.field_key || ""] || 0) + 1;
    return out;
  }, [state?.comments]);
  const needsDetail = verdict === "observado" && !note.trim() && summary.open === 0;
  const step = state?.access === "granted" ? (submitted ? 3 : 1) : 0;
  const closing = state?.days_left != null && state.days_left <= DEADLINE_WARNING_DAYS && !submitted;

  return (
    <PublicShell
      page="revisar"
      wide={state?.access === "granted"}
      kicker={t("Revisión por pares")}
      title={t("Expediente asignado")}
      lead={t("Acceso temporal al informe. No crea cuenta institucional. El enlace es personal: no lo comparta.")}
    >
      {loading && <p>{t("Abriendo la invitación...")}</p>}
      {error && (
        <p className="public-submit-error" role="alert">
          {error}
        </p>
      )}
      {notice && !error && (
        <p className="fa-notice fa-notice--ok" role="status">
          {notice}
        </p>
      )}

      {!loading && !state && !error && <p>{t("El enlace está incompleto. Use el enlace exacto que recibió.")}</p>}

      {state?.access === "declined" && (
        <div className="rp-panel" data-testid="portal-declined">
          <h2>{t("Usted declinó esta revisión")}</h2>
          <p>
            {state.declined_at
              ? t("Quedó registrado el {fecha}. La coordinación del IETS ya lo sabe.", { fecha: fmtDate(state.declined_at) })
              : t("La coordinación del IETS ya lo sabe.")}
          </p>
          {state.decline_reason && (
            <p className="rp-muted">{t("Motivo que dejó: {motivo}", { motivo: state.decline_reason })}</p>
          )}
          <p className="rp-muted">{t("Si fue un error, escriba a quien le envió la invitación para recibir un enlace nuevo.")}</p>
        </div>
      )}

      {state?.access === "coi_required" && (
        <>
          <Steps current={0} />
          <form onSubmit={sign} className="rp-panel">
            <p>
              {tr("Documento: <b>{titulo}</b>", { titulo: <>{state.title}</> }, {
                b: (c) => <strong style={{ overflowWrap: "anywhere" }}>{c}</strong>,
              })}{" "}
              · {ts(state.product_level_label)}
            </p>
            <p>
              {t("Hola {nombre}. Debe declarar conflicto de interés antes de leer el informe.", {
                nombre: state.reviewer_name,
              })}
              {state.expires_at ? ` ${t("Su enlace vence el {fecha}.", { fecha: fmtDate(state.expires_at) })}` : ""}
            </p>
            <label className="public-check">
              <input
                type="checkbox"
                checked={coi.accepted}
                onChange={(e) => setCoi({ ...coi, accepted: e.target.checked })}
                data-testid="portal-coi-accept"
              />
              {t("Acepto la declaración de conflicto de interés y la confidencialidad del expediente.")}
            </label>
            <label className="public-check">
              <input
                type="checkbox"
                checked={coi.has_conflict}
                onChange={(e) => setCoi({ ...coi, has_conflict: e.target.checked })}
              />
              {t("Tengo un conflicto que debo declarar")}
            </label>
            {coi.has_conflict && (
              <p className="fa-notice fa-notice--info">
                {t("Declarar un conflicto no le impide revisar: la coordinación lo verá junto a su revisión y decidirá cómo tenerlo en cuenta.")}
              </p>
            )}
            <Textarea
              id="portal-coi-statement"
              label={t("Detalle del conflicto (si aplica)")}
              rows={3}
              maxLength={4000}
              value={coi.statement}
              onChange={(e) => setCoi({ ...coi, statement: e.target.value })}
            />
            <Button
              type="submit"
              loading={sending === "coi"}
              disabled={!coi.accepted || (coi.has_conflict && !coi.statement.trim())}
              title={
                !coi.accepted
                  ? t("Marque la aceptación para continuar.")
                  : coi.has_conflict && !coi.statement.trim()
                  ? t("Describa el conflicto que declara.")
                  : undefined
              }
              data-testid="portal-coi-sign"
            >
              {t("Firmar y leer el informe")}
            </Button>
          </form>
          <Decline onDecline={decline} sending={sending === "decline"} />
        </>
      )}

      {state?.access === "granted" && (
        <div className="rp" data-testid="portal-granted">
          <Steps current={step} />

          <header className="rp-head">
            <h2 style={{ overflowWrap: "anywhere" }}>{state.title}</h2>
            <div className="rp-chips">
              <span className="rp-chip">{ts(state.product_level_label)}</span>
              {state.status_label && <span className="rp-chip">{t("Estado: {estado}", { estado: ts(state.status_label) })}</span>}
              {state.version_label && (
                <span className="rp-chip" data-testid="portal-version">
                  {t("Versión {v}", { v: state.version_label })}
                </span>
              )}
              {state.confidential && <span className="rp-chip is-alert">{t("CONFIDENCIAL")}</span>}
              {state.expires_at && !submitted && (
                <span className={`rp-chip ${closing ? "is-warn" : ""}`} data-testid="portal-deadline">
                  {t("Enlace hasta el {fecha}", { fecha: fmtDate(state.expires_at) })}
                  {state.days_left != null ? ` · ${t("quedan {n} día(s)", { n: state.days_left })}` : ""}
                </span>
              )}
            </div>
            <div className="rp-row rp-noprint">
              <Button type="button" variant="secondary" size="sm" onClick={() => window.print()}>
                {t("Imprimir o guardar en PDF")}
              </Button>
            </div>
          </header>

          {state.updated_since_review && (
            <p className="fa-notice fa-notice--info" data-testid="portal-updated">
              {t("El equipo cambió {n} sección(es) después de su revisión: {lista}.", {
                n: changed.size,
                lista: [...changed].map((k) => ts(labels[k] || k)).join(", "),
              })}
            </p>
          )}

          <div className="rp-layout">
            <nav className="rp-toc rp-noprint" aria-label={t("Secciones del documento")}>
              <strong>{t("Secciones")}</strong>
              <ul>
                {sections.map(([key]) => (
                  <li key={key}>
                    <a href={`#rp-sec-${key}`}>{ts(labels[key] || key)}</a>
                    {perSection[key] ? <span className="rp-count">{perSection[key]}</span> : null}
                    {changed.has(key) ? <span className="rp-dot" title={t("Cambió después de su revisión")} /> : null}
                  </li>
                ))}
                <li>
                  <a href="#rp-observaciones">{t("Mis observaciones")}</a>
                  {summary.total ? <span className="rp-count">{summary.total}</span> : null}
                </li>
                <li>
                  <a href="#rp-veredicto">{t("Veredicto")}</a>
                </li>
              </ul>
            </nav>

            <div className="rp-main">
              {sections.length === 0 && <p className="rp-muted">{t("El documento todavía no tiene contenido para leer.")}</p>}
              {sections.map(([key, value]) => (
                <section key={key} id={`rp-sec-${key}`} className="rp-section">
                  <div className="rp-section-head">
                    <h3>{ts(labels[key] || key)}</h3>
                    {changed.has(key) && <span className="rp-chip is-info">{t("Cambió después de su revisión")}</span>}
                    {state.can_comment && (
                      <button type="button" className="rp-link rp-noprint" onClick={() => observeSection(key)}>
                        {t("Observar esta sección")}
                      </button>
                    )}
                  </div>
                  <p style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{value}</p>
                </section>
              ))}

              <section id="rp-observaciones" className="rp-panel">
                <h3>{t("Mis observaciones")}</h3>
                <p className="rp-muted" data-testid="portal-comment-summary">
                  {summary.total === 0
                    ? t("Aún no ha dejado observaciones. Solo usted y el equipo del IETS las ven.")
                    : t("{total} observación(es): {resueltas} respondida(s) por el equipo y {abiertas} pendiente(s).", {
                        total: summary.total,
                        resueltas: summary.resolved,
                        abiertas: summary.open,
                      })}
                </p>

                {comments.length > 0 && (
                  <ul className="rp-comments" data-testid="portal-comments">
                    {comments.map((c) => (
                      <li key={c.id} className={c.resolved_at ? "is-resolved" : ""} data-testid={`portal-comment-${c.id}`}>
                        <div className="rp-comment-meta">
                          <span className={`rp-chip ${c.resolved_at ? "is-ok" : "is-warn"}`}>
                            {c.resolved_at ? t("Respondida por el equipo") : t("Pendiente de respuesta")}
                          </span>
                          <span>{c.field_key ? ts(labels[c.field_key] || c.field_key) : t("Documento completo")}</span>
                          <span>{fmtDateTime(c.created_at)}</span>
                          {c.version_label && <span>{t("sobre la {v}", { v: c.version_label })}</span>}
                        </div>
                        <p style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{c.body}</p>
                        {c.resolved_at && (
                          <div className="rp-reply">
                            <strong>
                              {t("Respuesta del equipo del IETS · {fecha}", { fecha: fmtDate(c.resolved_at) })}
                            </strong>
                            <p style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>
                              {c.resolution_note || t("El equipo la marcó como atendida, sin nota.")}
                            </p>
                          </div>
                        )}
                        {!c.resolved_at && state.can_comment && (
                          <div className="rp-row rp-noprint">
                            {removing === c.id ? (
                              <>
                                <span className="rp-muted">{t("¿Retirar esta observación?")}</span>
                                <Button
                                  type="button"
                                  size="sm"
                                  variant="danger"
                                  loading={sending === `remove-${c.id}`}
                                  onClick={() => removeComment(c)}
                                  data-testid={`portal-comment-remove-confirm-${c.id}`}
                                >
                                  {t("Sí, retirar")}
                                </Button>
                                <Button type="button" size="sm" variant="secondary" onClick={() => setRemoving(null)}>
                                  {t("Cancelar")}
                                </Button>
                              </>
                            ) : (
                              <>
                                <button type="button" className="rp-link" onClick={() => startEdit(c)} data-testid={`portal-comment-edit-${c.id}`}>
                                  {t("Corregir")}
                                </button>
                                <button type="button" className="rp-link is-danger" onClick={() => setRemoving(c.id)} data-testid={`portal-comment-remove-${c.id}`}>
                                  {t("Retirar")}
                                </button>
                              </>
                            )}
                          </div>
                        )}
                      </li>
                    ))}
                  </ul>
                )}

                {state.can_comment ? (
                  <form onSubmit={saveComment} className="rp-noprint">
                    <h4>{editing ? t("Corregir la observación") : t("Nueva observación")}</h4>
                    <Select
                      id="portal-comment-field"
                      label={t("Campo (opcional)")}
                      value={commentField}
                      onChange={(e) => setCommentField(e.target.value)}
                    >
                      <option value="">{t("Documento completo")}</option>
                      {sections.map(([k]) => (
                        <option key={k} value={k}>
                          {ts(labels[k] || k)}
                        </option>
                      ))}
                    </Select>
                    <Textarea
                      id="portal-comment"
                      label={t("Observación en línea")}
                      rows={3}
                      maxLength={MAX_COMMENT}
                      value={comment}
                      onChange={(e) => setComment(e.target.value)}
                    />
                    {!editing && comment && <p className="rp-counter">{t("Borrador guardado en este navegador")}</p>}
                    <div className="rp-row">
                      <Button
                        type="submit"
                        variant="secondary"
                        loading={sending === "comment"}
                        disabled={!comment.trim()}
                        data-testid="portal-comment-submit"
                      >
                        {editing ? t("Guardar la corrección") : t("Añadir observación")}
                      </Button>
                      {editing && (
                        <Button type="button" variant="ghost" onClick={cancelEdit}>
                          {t("Cancelar")}
                        </Button>
                      )}
                    </div>
                  </form>
                ) : (
                  <p className="fa-notice fa-notice--info">{t("El documento ya fue publicado: las observaciones quedaron cerradas.")}</p>
                )}
              </section>

              <form onSubmit={submit} id="rp-veredicto" className="rp-panel rp-noprint">
                <h3>{t("Veredicto")}</h3>
                {submitted && (
                  <p className="fa-notice fa-notice--ok" data-testid="portal-submitted">
                    {state.submitted_at
                      ? t("Revisión enviada: {veredicto} el {fecha}.", {
                          veredicto: VERDICT_LABEL[state.assignment_status],
                          fecha: fmtDateTime(state.submitted_at).replace(/\.$/, ""),
                        })
                      : t("Revisión enviada: {veredicto}.", { veredicto: VERDICT_LABEL[state.assignment_status] })}
                    {state.can_submit ? ` ${t("Puede actualizarla mientras el documento siga en revisión.")}` : ""}
                  </p>
                )}
                {!state.can_submit && !submitted && (
                  <p className="fa-notice fa-notice--info">
                    {state.status === "publicado"
                      ? t("El documento ya fue publicado: la revisión está cerrada.")
                      : t("El documento aún no está en revisión externa. Podrá enviar su veredicto cuando la coordinación lo habilite; mientras tanto puede dejar observaciones.")}
                  </p>
                )}
                {state.can_submit && (
                  <>
                    <label className="public-check">
                      <input
                        type="radio"
                        name="verdict"
                        checked={verdict === "aprobado"}
                        onChange={() => {
                          setVerdict("aprobado");
                          setConfirming(false);
                        }}
                      />
                      {t("Apruebo el documento")}
                    </label>
                    <label className="public-check">
                      <input
                        type="radio"
                        name="verdict"
                        checked={verdict === "observado"}
                        onChange={() => {
                          setVerdict("observado");
                          setConfirming(false);
                        }}
                        data-testid="portal-verdict-observado"
                      />
                      {t("Devuelvo con observaciones")}
                    </label>
                    <Textarea
                      id="portal-note"
                      label={t("Nota para el comité")}
                      rows={3}
                      maxLength={MAX_NOTE}
                      value={note}
                      onChange={(e) => {
                        setNote(e.target.value);
                        setConfirming(false);
                      }}
                    />
                    {needsDetail && (
                      <p className="fa-notice fa-notice--warn" data-testid="portal-needs-detail">
                        {t("Para devolver con observaciones escriba al menos una observación o la nota para el comité.")}
                      </p>
                    )}
                    {verdict === "aprobado" && summary.open > 0 && (
                      <p className="fa-notice fa-notice--info">
                        {t("Tiene {n} observación(es) sin respuesta del equipo. Puede aprobar igual: quedan a la vista de la coordinación.", {
                          n: summary.open,
                        })}
                      </p>
                    )}
                    {comment.trim() && !editing && (
                      <p className="fa-notice fa-notice--warn">
                        {t("Tiene una observación escrita sin añadir. Añádala antes de enviar o se quedará solo como borrador.")}
                      </p>
                    )}
                    {confirming && (
                      <p className="fa-notice fa-notice--warn" role="alert">
                        {t('Va a enviar el veredicto "{veredicto}". Pulse de nuevo para confirmar.', {
                          veredicto: VERDICT_LABEL[verdict],
                        })}
                      </p>
                    )}
                    <Button type="submit" loading={sending === "submit"} disabled={needsDetail} data-testid="portal-submit">
                      {confirming ? t("Confirmar envío") : submitted ? t("Actualizar la revisión") : t("Enviar revisión")}
                    </Button>
                  </>
                )}
              </form>

              {!submitted && <Decline onDecline={decline} sending={sending === "decline"} />}
            </div>
          </div>
        </div>
      )}
    </PublicShell>
  );
}
