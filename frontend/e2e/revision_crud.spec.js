// Revisión de CRUD: lo que faltaba en pantalla. Una postulación se corrige mientras está en moderación y
// se elimina cuando está rechazada; un expediente abierto por error se elimina y la tecnología vuelve a priorizada.
import { test, expect } from "@playwright/test";
import { loginAs, watchErrors, expectClean, settle, uid } from "./helpers";
import { expectToast } from "./crud_helpers";
import { apiAs, createCycle, techInCycle, useCycleInPage } from "./flow_api";

test("postulaciones: se corrige en moderación y se elimina la rechazada, con motivo", async ({ page }) => {
  test.setTimeout(120_000);
  const errors = watchErrors(page);
  const api = await apiAs(page.request);
  const name = uid("Postulda mal escrita");
  const fixed = name.replace("Postulda", "Postulada");
  const sent = await page.request.post("/api/public/submissions", {
    data: {
      commercial_name: name, indication: "Melanoma", evidence_links: ["https://example.org/evidencia"], coi_accepted: true,
      submitter_name: "Persona E2E", submitter_email: `${uid("persona").toLowerCase()}@example.org`,
    },
  });
  expect(sent.status()).toBe(201);
  const { id } = await sent.json();

  await loginAs(page, "evaluador_tecnico", "/postulaciones");
  await settle(page);
  await page.getByLabel("Buscar postulaciones").fill(name);

  // Corregir: cambia el nombre y la fase; quien postuló no se toca.
  await page.getByTestId(`submission-edit-${id}`).click();
  await page.locator("#submission-edit-commercial").fill(fixed);
  await page.locator("#submission-edit-phase").fill("Fase III");
  await page.locator("#submission-edit-note").fill("Error de digitación (E2E)");
  await page.getByTestId("submission-edit-save").click();
  await expectToast(page, "Postulación corregida");
  const row = await api.get(`/submissions/${id}`);
  expect(row.commercial_name).toBe(fixed);
  expect(row.submitter_name).toBe("Persona E2E");
  const history = await api.get(`/submissions/${id}/history`);
  expect(history.find((h) => h.action === "submission_edited").detail).toContain("Error de digitación (E2E)");

  // Rechazarla por la API y eliminarla desde la pantalla.
  await api.post(`/submissions/${id}/reject`, { reason: "duplicada", note: "" });
  await page.reload();
  await settle(page);
  await page.locator(".screening-tab", { hasText: "Rechazadas" }).click();
  await page.getByLabel("Buscar postulaciones").fill(fixed);
  await page.getByTestId(`submission-delete-${id}`).click();
  await expect(page.getByTestId("submission-delete-confirm")).toBeDisabled();
  await page.locator("#submission-delete-note").fill("Era una prueba (E2E)");
  await page.getByTestId("submission-delete-confirm").click();
  await expectToast(page, "Postulación eliminada");
  await api.get(`/submissions/${id}`, 404);
  expectClean(errors);
});

test("evaluación: un expediente abierto por error se elimina y la tecnología vuelve a priorizada", async ({ page }) => {
  test.setTimeout(120_000);
  const errors = watchErrors(page);
  const api = await apiAs(page.request);
  const cycle = await createCycle(api, { status: "en_evaluacion" });
  const tech = await techInCycle(api, cycle.id, { name: uid("Abierta por error") });
  const doc = await api.post("/reports", { cycle_id: cycle.id, technology_id: tech.id });
  await api.post(`/reports/${doc.id}/coi`, { accepted: true });

  await useCycleInPage(page, cycle.id);
  await loginAs(page, "superadmin", "/evaluacion");
  await settle(page);
  await page.getByTestId(`eval-item-${tech.id}`).click();

  await page.getByTestId("eval-delete").click();
  await expect(page.getByTestId("eval-delete-confirm")).toBeDisabled();
  await page.locator("#eval-delete-reason").fill("Se abrió sobre la tecnología equivocada (E2E)");
  if (process.env.SHOTS_OUT) await page.screenshot({ path: `${process.env.SHOTS_OUT}/eliminar_expediente.png` });
  await page.getByTestId("eval-delete-confirm").click();
  await expectToast(page, "Expediente eliminado");

  // La tecnología vuelve a esperar su expediente y se puede abrir otro.
  await expect(page.getByTestId(`eval-item-${tech.id}`)).toContainText("sin expediente");
  await api.get(`/reports/${doc.id}`, 404);
  const queue = await api.get(`/reports?cycle_id=${cycle.id}`);
  expect(queue.find((i) => i.technology_id === tech.id).entry_status).toBe("priorizada");
  expectClean(errors);
});
