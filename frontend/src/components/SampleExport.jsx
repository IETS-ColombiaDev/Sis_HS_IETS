// TEMPORAL: piloto de muestreo. Quitar este componente (y su botón en Staging.jsx)
// cuando termine la evaluación a ciegas del equipo técnico.
import { useEffect, useRef, useState } from "react";
import api, { apiError } from "../api/client";
import Button from "./Button";
import Icon from "./Icon";
import Modal from "./Modal";
import { Input } from "./Field";
import { downloadBlob, downloadFromApi } from "../utils/download";
import { t, ts } from "../i18n";

const DEFAULTS = { n: 95, seed: 2026, min: 5, double: 20 };
const POLL_MS = 3000;

function filenameFrom(headers, fallback) {
  const match = /filename="?([^";]+)"?/i.exec(headers?.["content-disposition"] || "");
  return match ? match[1] : fallback;
}

/** Botón «Sacar muestra»: muestra estratificada de la bandeja en Excel para evaluar a ciegas. */
export default function SampleExport({ sources = [], toast }) {
  const [open, setOpen] = useState(false);
  const [form, setForm] = useState(DEFAULTS);
  const [priority, setPriority] = useState([]);
  const [busy, setBusy] = useState(false);
  const [progress, setProgress] = useState(null);
  const alive = useRef(true);

  useEffect(() => () => {
    alive.current = false;
  }, []);

  const set = (key) => (e) => setForm((f) => ({ ...f, [key]: e.target.value }));

  const invalid =
    !(Number(form.n) >= 10 && Number(form.n) <= 300) ||
    !(Number(form.seed) >= 0) ||
    !(Number(form.min) >= 0) ||
    !(Number(form.double) >= 0);

  const waitForFile = async () => {
    for (;;) {
      await new Promise((resolve) => setTimeout(resolve, POLL_MS));
      if (!alive.current) return;
      const { data } = await api.get("/technologies/staging/sample/state");
      setProgress({ ...data, background: true });
      if (data.error) throw new Error(data.error);
      if (!data.running) break;
    }
    await downloadFromApi(api, "/technologies/staging/sample/file", "muestra_bandeja.xlsx");
  };

  const run = async () => {
    setBusy(true);
    setProgress(null);
    try {
      const body = {
        n: Number(form.n),
        seed: Number(form.seed),
        min_por_estrato: Number(form.min),
        doble_revision: Number(form.double),
        fuentes_prioritarias: priority.map(Number),
      };
      const res = await api.post("/technologies/staging/sample", body, { responseType: "blob", timeout: 180000 });
      if (res.status === 202) {
        // Con IA la sugerencia tarda: se arma en segundo plano y se baja al terminar.
        setProgress(JSON.parse(await res.data.text()));
        await waitForFile();
      } else {
        downloadBlob(res.data, filenameFrom(res.headers, "muestra_bandeja.xlsx"));
      }
      toast?.success(t("Muestra descargada. Compártala con el equipo sin abrir la hoja de sugerencias."));
      setOpen(false);
    } catch (e) {
      const data = e?.response?.data;
      if (data instanceof Blob) {
        try {
          e.response.data = JSON.parse(await data.text());
        } catch {
          /* se usa el mensaje por omisión */
        }
      }
      toast?.error(e?.response ? apiError(e, t("No se pudo sacar la muestra")) : ts(e?.message) || t("No se pudo sacar la muestra"));
    } finally {
      if (alive.current) setBusy(false);
    }
  };

  return (
    <>
      <Button
        variant="secondary"
        onClick={() => setOpen(true)}
        title={t("Descarga un Excel con una muestra estratificada de señales para evaluarla a ciegas")}
        data-testid="staging-sample-open"
      >
        <Icon name="list" size={16} /> {t("Sacar muestra")}
      </Button>
      <Modal
        open={open}
        onClose={() => !busy && setOpen(false)}
        title={t("Sacar muestra para evaluar a ciegas")}
        width={620}
        footer={
          <>
            <Button variant="secondary" onClick={() => setOpen(false)} disabled={busy}>
              {t("Cancelar")}
            </Button>
            <Button onClick={run} loading={busy} disabled={invalid} data-testid="staging-sample-run">
              {t("Descargar Excel")}
            </Button>
          </>
        }
      >
        <p style={{ marginTop: 0 }}>
          {t("Sortea señales pendientes de la bandeja por tipología (las repetidas en varias fuentes cuentan una vez). Con la misma semilla sale la misma muestra. La sugerencia del sistema va en una hoja oculta.")}
        </p>
        <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12 }}>
          <Input label={t("Tamaño de la muestra (n)")} type="number" min={10} max={300} value={form.n} onChange={set("n")} hint={t("Entre 10 y 300")} />
          <Input label={t("Semilla")} type="number" min={0} value={form.seed} onChange={set("seed")} />
          <Input label={t("Mínimo por estrato")} type="number" min={0} value={form.min} onChange={set("min")} />
          <Input label={t("Señales con doble revisión")} type="number" min={0} value={form.double} onChange={set("double")} />
        </div>
        <label style={{ display: "block", fontWeight: 600, margin: "12px 0 4px" }} htmlFor="sample-priority">
          {t("Fuentes prioritarias (opcional)")}
        </label>
        <select
          id="sample-priority"
          multiple
          size={6}
          value={priority}
          onChange={(e) => setPriority([...e.target.selectedOptions].map((o) => o.value))}
          style={{ width: "100%" }}
        >
          {sources.map((s) => (
            <option key={s.id} value={String(s.id)}>
              {s.title}
            </option>
          ))}
        </select>
        <small style={{ color: "#64748b" }}>
          {t("Dentro de su tipología, estas fuentes tienen el doble de probabilidad de salir. Ctrl o Cmd para elegir varias.")}
        </small>
        {busy && progress?.background && (
          <p style={{ marginBottom: 0 }}>
            {t("Armando la sugerencia con IA en segundo plano: {done} de {total} señales.", {
              done: progress.done || 0,
              total: progress.total || 0,
            })}
          </p>
        )}
      </Modal>
    </>
  );
}
