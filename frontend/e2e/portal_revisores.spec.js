// Portal del revisor externo: observaciones propias con la respuesta del equipo, corregir y
// retirar, devolver con observaciones, cambios posteriores a la revisión y declinar.
import { test, expect } from "@playwright/test";
import { loginAs, watchErrors, expectClean, settle, uid } from "./helpers";
import { apiAs, createCycle, techInCycle, useCycleInPage } from "./flow_api";

const FIELDS = [
  "health_condition", "mechanism", "target_population_co", "evidence_state", "comparators_sgsss", "adoption_risks",
  "narrative", "evidence_phases", "efficacy_outcomes", "safety_outcomes",
];

async function dossier(api, cycle, name) {
  const tech = await techInCycle(api, cycle.id, { name });
  const doc = await api.post("/reports", { cycle_id: cycle.id, technology_id: tech.id });
  await api.post(`/reports/${doc.id}/coi`, { accepted: true });
  await api.put(`/reports/${doc.id}`, { body: Object.fromEntries(FIELDS.map((k) => [k, `Texto ${k}`])) });
  for (const status of ["revision_interna", "revision_externa"]) await api.post(`/reports/${doc.id}/transition`, { status });
  return { tech, doc };
}

async function invite(api, docId, name) {
  return api.post(`/reports/${docId}/invite`, {
    kind: "externo",
    reviewer_name: name,
    reviewer_email: `${uid("par").toLowerCase()}@universidad.edu`,
  });
}

test("portal: observaciones con respuesta del equipo, corrección, devolución y cambios posteriores", async ({ page }) => {
  test.setTimeout(150_000);
  const errors = watchErrors(page);
  const api = await apiAs(page.request);
  const cycle = await createCycle(api, { status: "en_evaluacion" });
  const { doc } = await dossier(api, cycle, uid("Portal"));
  const mine = await invite(api, doc.id, "Revisora Portal");
  const other = await invite(api, doc.id, "Otro Par");
  await page.request.post(`/api/public/reviews/${other.token}/coi`, { data: { accepted: true } });
  await page.request.post(`/api/public/reviews/${other.token}/comments`, { data: { body: "Observación ajena (E2E)" } });
  await api.post(`/reports/${doc.id}/comments`, { body: "Nota interna (E2E)" });

  await page.goto(mine.invite_path);
  await page.getByTestId("portal-coi-accept").check();
  await page.getByTestId("portal-coi-sign").click();
  await expect(page.getByTestId("portal-granted")).toBeVisible();
  await expect(page.getByTestId("portal-version")).toContainText("v");
  await expect(page.getByTestId("portal-deadline")).toContainText("quedan");

  // Solo ve lo suyo: ni la observación del otro par ni la nota interna.
  await expect(page.getByTestId("portal-comment-summary")).toContainText("Aún no ha dejado observaciones");
  await expect(page.getByText("Observación ajena (E2E)")).toHaveCount(0);
  await expect(page.getByText("Nota interna (E2E)")).toHaveCount(0);

  // Devolver con observaciones exige decir cuáles.
  await page.getByTestId("portal-verdict-observado").check();
  await expect(page.getByTestId("portal-needs-detail")).toBeVisible();
  await expect(page.getByTestId("portal-submit")).toBeDisabled();

  // Observar una sección, corregirla y retirar otra.
  await page.locator("#rp-sec-mechanism").getByRole("button", { name: "Observar esta sección" }).click();
  await expect(page.locator("#portal-comment-field")).toHaveValue("mechanism");
  await page.locator("#portal-comment").fill("Precisar el mecanismo");
  await page.getByTestId("portal-comment-submit").click();
  await expect(page.getByText("Observación registrada.")).toBeVisible();
  const first = page.getByTestId("portal-comments").locator("li", { hasText: "Precisar el mecanismo" });
  await expect(first).toContainText("Pendiente de respuesta");
  await first.getByRole("button", { name: "Corregir" }).click();
  await page.locator("#portal-comment").fill("Precisar el mecanismo de acción (E2E)");
  await page.getByTestId("portal-comment-submit").click();
  await expect(page.getByText("Observación corregida.")).toBeVisible();
  await page.locator("#portal-comment").fill("Sobra (E2E)");
  await page.getByTestId("portal-comment-submit").click();
  const extra = page.getByTestId("portal-comments").locator("li", { hasText: "Sobra (E2E)" });
  await extra.getByRole("button", { name: "Retirar" }).click();
  await extra.getByRole("button", { name: "Sí, retirar" }).click();
  await expect(page.getByText("Observación retirada.")).toBeVisible();
  await expect(page.getByTestId("portal-comments").locator("li")).toHaveCount(1);

  // Con una observación ya puede devolver.
  await expect(page.getByTestId("portal-needs-detail")).toHaveCount(0);
  await page.getByTestId("portal-submit").click();
  await page.getByTestId("portal-submit").click();
  await expect(page.getByTestId("portal-submitted")).toContainText("Devuelto con observaciones");

  // El equipo responde y cambia el texto: el revisor lo ve al volver.
  const full = await api.get(`/reports/${doc.id}`);
  const target = full.comments.find((c) => c.body.includes("mecanismo de acción"));
  await api.post(`/reports/${doc.id}/comments/${target.id}/resolve`, { note: "Se amplió el mecanismo (E2E)." });
  await api.put(`/reports/${doc.id}`, { body: { ...full.body, mechanism: "Mecanismo ampliado tras la revisión." } });
  await page.reload();
  await expect(page.getByTestId("portal-updated")).toContainText("Mecanismo biológico o tecnológico");
  const answered = page.getByTestId("portal-comments").locator("li", { hasText: "mecanismo de acción" });
  await expect(answered).toContainText("Respondida por el equipo");
  await expect(answered).toContainText("Se amplió el mecanismo (E2E).");
  await expect(answered.getByRole("button", { name: "Corregir" })).toHaveCount(0);
  await expect(page.locator("body")).not.toContainText("@iets.org.co");

  if (process.env.SHOTS_OUT) {
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.screenshot({ path: `${process.env.SHOTS_OUT}/portal_revisor.png`, fullPage: true });
    await page.setViewportSize({ width: 390, height: 844 });
    await page.screenshot({ path: `${process.env.SHOTS_OUT}/portal_revisor_390.png`, fullPage: true });
  }
  // 390 px: sin desbordes.
  await page.setViewportSize({ width: 390, height: 844 });
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  expect(overflow).toBeLessThanOrEqual(1);
  expectClean(errors);
});

test("portal: el revisor declina y la coordinación ve el motivo", async ({ page }) => {
  test.setTimeout(120_000);
  const errors = watchErrors(page);
  const api = await apiAs(page.request);
  const cycle = await createCycle(api, { status: "en_evaluacion" });
  const { tech, doc } = await dossier(api, cycle, uid("Declina"));
  const sent = await invite(api, doc.id, "Revisor Ocupado");

  await page.goto(sent.invite_path);
  await page.getByTestId("portal-decline-open").click();
  await page.locator("#portal-decline-reason").fill("Sin disponibilidad este mes");
  await page.getByTestId("portal-decline-confirm").click();
  await expect(page.getByTestId("portal-declined")).toContainText("Sin disponibilidad este mes");
  await page.reload();
  await expect(page.getByTestId("portal-declined")).toBeVisible();

  await useCycleInPage(page, cycle.id);
  await loginAs(page, "superadmin", "/evaluacion");
  await settle(page);
  await page.getByTestId(`eval-item-${tech.id}`).click();
  await page.getByTestId("eval-tab-revision").click();
  const row = page.getByTestId("eval-reviewers").locator("li", { hasText: "Revisor Ocupado" });
  await expect(row).toContainText("Declinó la invitación");
  await expect(row).toContainText("Motivo: Sin disponibilidad este mes");
  await expect(row.getByRole("button", { name: "Revocar" })).toHaveCount(0);
  expectClean(errors);
});
