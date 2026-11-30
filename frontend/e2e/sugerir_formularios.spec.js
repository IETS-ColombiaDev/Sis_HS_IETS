// «Sugerir con IA» en fuentes, notas, informes y postulaciones. El servidor de pruebas corre sin
// modelo de IA: proponen las reglas y el modelo del sistema, y lo aplicado llega al formulario.
import { test, expect } from "@playwright/test";
import { loginAs, watchErrors, expectClean, settle, uid } from "./helpers";
import { apiAs } from "./crud_helpers";

test("sugerir en fuentes: la URL dice el adaptador, el nivel y el país", async ({ page }) => {
  const errors = watchErrors(page);
  await loginAs(page, "superadmin", "/fuentes");
  await settle(page);
  await page.getByTestId("sources-add-menu").click();
  await page.getByRole("menuitem", { name: /Registro completo/ }).click();
  await page.locator("#source-title").fill(uid("Registro de ensayos"));
  await page.locator("#source-url").fill("https://clinicaltrials.gov/api/v2/studies");

  const assist = page.getByTestId("ai-suggest-source");
  await assist.getByTestId("ai-suggest-button").click();
  const panel = assist.getByTestId("ai-suggest-panel");
  await expect(panel.getByTestId("ai-suggest-item-connector")).toContainText("clinicaltrials", { timeout: 30_000 });
  await expect(panel.getByTestId("ai-suggest-item-country")).toContainText("Estados Unidos");

  await panel.getByTestId("ai-suggest-apply-connector").click();
  await panel.getByTestId("ai-suggest-apply-access_level").click();
  await expect(page.locator("#source-connector")).toHaveValue("clinicaltrials");
  await expect(page.locator("#source-access")).toHaveValue("A");
  expectClean(errors);
});

test("sugerir en notas: título de la primera frase y vínculo a la señal de la que habla", async ({ page }) => {
  const errors = watchErrors(page);
  const api = await apiAs(page.request);
  const mark = uid("Nota").replace(/[^A-Za-z0-9]/g, "");
  const sources = await api.get("/sources");
  const text = `quorvalina${mark} trelmatix${mark} terapia génica para hemofilia B`;
  const finding = await api.post("/findings", { source_id: sources[0].id, title: `${mark} Quorvalina`, summary: text, technology: `Quorvalina ${mark}` });

  await loginAs(page, "superadmin", "/notas");
  await settle(page);
  await page.getByRole("button", { name: "Nueva nota" }).first().click();
  await page.locator("#note-content").fill(`Pedir datos de ${text}. Revisar en el comité del jueves.`);

  const assist = page.getByTestId("ai-suggest-note");
  await assist.getByTestId("ai-suggest-button").click();
  const panel = assist.getByTestId("ai-suggest-panel");
  await expect(panel.getByTestId("ai-suggest-item-title")).toContainText("Pedir datos de", { timeout: 30_000 });
  await expect(panel.getByTestId("ai-suggest-item-link")).toContainText(`Quorvalina ${mark}`);

  await panel.getByTestId("ai-suggest-apply-title").click();
  await panel.getByTestId("ai-suggest-apply-link").click();
  await expect(page.locator("#note-title")).toHaveValue(/^Pedir datos de/);
  await expect(page.locator("#note-entity-type")).toHaveValue("finding");
  await expect(page.locator("#note-entity-id")).toHaveValue(String(finding.id));
  expectClean(errors);
});

test("sugerir en informes y postulaciones: el permiso de cada formulario manda", async ({ page }) => {
  const reader = await apiAs(page.request, "tomador_decisiones");
  await reader.post("/assist/suggest", { entity: "recommendation", values: { title: "x" } }, 403);
  await reader.post("/assist/suggest", { entity: "submission", entity_id: 1, values: { commercial_name: "x" } }, 403);

  const admin = await apiAs(page.request);
  const sources = await admin.get("/sources");
  const finding = await admin.post("/findings", { source_id: sources[0].id, title: uid("Informe sugerido"), summary: "terapia celular" });
  const res = await admin.post("/assist/suggest", { entity: "recommendation", values: { finding_id: String(finding.id) } });
  expect(res.suggestions.find((s) => s.field === "title").value).toContain("Recomendación sobre");
});
