// Señales capturadas: orden, filtro por cribado alto, selección en bloque con motivo de descarte,
// desglose del puntaje, historia de la señal y descarga de lo filtrado.
import { test, expect } from "@playwright/test";
import { loginAs, watchErrors, expectClean, settle, uid } from "./helpers";
import { apiAs, expectToast, fixtureSource } from "./crud_helpers";

const LONG = "Resultados de un ensayo fase III con reducción sostenida de eventos y buena tolerancia en una cohorte amplia de pacientes adultos.";

test("señales: orden, bloque con motivo, desglose del cribado, historia y descarga", async ({ page, baseURL }) => {
  test.setTimeout(150_000);
  const errors = watchErrors(page);
  const api = await apiAs(page.request);
  const mark = uid("Rob").replace(/[^A-Za-z0-9]/g, "");
  const source = await fixtureSource(api, baseURL);
  const strong = await api.post("/findings", {
    source_id: source.id, title: `${mark} Alfa fuerte`, horizon: "inminente", technology_type: "medicamento",
    therapeutic_area: "Cardiología", summary: LONG, technology: "Genocor",
  });
  await api.post("/findings", { source_id: source.id, title: `${mark} Beta ruido`, summary: "corto" });
  await api.post("/findings", { source_id: source.id, title: `${mark} Gamma ruido`, summary: "corto" });

  await loginAs(page, "evaluador_tecnico", "/senales");
  await settle(page);
  await page.getByLabel("Buscar señal").fill(mark);
  await page.getByRole("button", { name: "Tabla" }).click();
  const rows = page.locator(".data-table tbody tr");
  await expect(rows).toHaveCount(3);

  // Orden por cribado: la señal fuerte queda primero. Con «solo cribado alto» queda sola.
  await page.getByTestId("findings-sort").selectOption("cribado");
  await expect(rows.first()).toContainText("Alfa fuerte");
  await page.getByTestId("findings-high").check();
  await expect(rows).toHaveCount(1);
  await page.getByTestId("findings-high").uncheck();
  await expect(rows).toHaveCount(3);

  // Descarga de lo filtrado.
  const [download] = await Promise.all([page.waitForEvent("download"), page.getByTestId("findings-export").click()]);
  expect(download.suggestedFilename()).toBe("senales_capturadas.csv");

  // Selección en bloque: descartar las dos de ruido con un motivo común.
  await page.getByLabel(`Seleccionar ${mark} Beta ruido`).check();
  await page.getByLabel(`Seleccionar ${mark} Gamma ruido`).check();
  await expect(page.getByTestId("findings-bulk")).toContainText("2 seleccionada(s)");
  await page.getByTestId("findings-bulk-discard").click();
  await expect(page.getByText("Se marcarán como descartadas 2 señales")).toBeVisible();
  await page.locator("#findings-discard-reason").fill("Nota de prensa sin tecnología");
  await page.getByTestId("findings-discard-confirm").click();
  await expectToast(page, "2 señal(es) marcadas como descartado");
  await expect(page.getByTestId("findings-bulk")).toHaveCount(0);
  await page.getByLabel("Filtrar por estado").selectOption("descartado");
  await expect(rows).toHaveCount(2);

  // La historia de una descartada guarda el motivo.
  await rows.filter({ hasText: "Beta ruido" }).getByRole("button", { name: "Ver" }).click();
  const detail = page.getByTestId("finding-detail");
  await detail.getByTestId("finding-history").locator("summary").click();
  await expect(detail.getByTestId("finding-history")).toContainText("nuevo → descartado · Motivo: Nota de prensa sin tecnología");
  await expect(detail.getByTestId("finding-history")).toContainText("Señal capturada");
  await page.keyboard.press("Escape");

  // Desglose del cribado de la señal fuerte.
  await page.getByLabel("Filtrar por estado").selectOption("");
  await rows.filter({ hasText: "Alfa fuerte" }).getByRole("button", { name: "Ver" }).click();
  const score = detail.getByTestId("finding-score");
  await expect(score).toContainText(`Por qué tiene ${strong.screening_score} puntos de cribado`);
  await score.locator("summary").click();
  await expect(score).toContainText("Horizonte inminente.");
  await expect(score).toContainText("Menciona «fase iii».");
  await expect(score).toContainText("No suma: ya sumó el hito regulatorio.");

  // Descartar una sola desde la ficha también pide el motivo.
  await detail.getByRole("button", { name: "descartado" }).click();
  await expect(page.getByText(`Se marcará como descartada "${mark} Alfa fuerte"`)).toBeVisible();
  if (process.env.SHOTS_OUT) {
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.screenshot({ path: `${process.env.SHOTS_OUT}/senales_ficha.png` });
    await page.setViewportSize({ width: 1280, height: 720 });
  }
  await page.getByRole("button", { name: "Cancelar" }).last().click();
  await page.keyboard.press("Escape");
  expect((await api.get(`/findings/${strong.id}`)).status).toBe("nuevo");

  if (process.env.SHOTS_OUT) {
    await page.getByLabel(`Seleccionar ${mark} Alfa fuerte`).check();
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.screenshot({ path: `${process.env.SHOTS_OUT}/senales_tabla.png` });
  }
  expectClean(errors);
});
