// Páginas públicas: búsqueda sin tildes que queda en la dirección, filtros con conteo, orden,
// descarga, ficha con datos completos y fichas relacionadas, y transparencia con enlaces al buscador.
import { test, expect } from "@playwright/test";
import { watchErrors, expectClean, settle, uid } from "./helpers";
import { apiAs, createCycle, techInCycle } from "./flow_api";

const FIELDS = [
  "health_condition", "mechanism", "target_population_co", "evidence_state", "comparators_sgsss", "adoption_risks",
  "narrative", "evidence_phases", "efficacy_outcomes", "safety_outcomes",
];

async function publish(api, request, cycle, name) {
  const tech = await techInCycle(api, cycle.id, { name });
  const doc = await api.post("/reports", { cycle_id: cycle.id, technology_id: tech.id });
  await api.post(`/reports/${doc.id}/coi`, { accepted: true });
  await api.put(`/reports/${doc.id}`, { body: Object.fromEntries(FIELDS.map((k) => [k, `Texto público de ${k}`])) });
  for (const status of ["revision_interna", "revision_externa"]) await api.post(`/reports/${doc.id}/transition`, { status });
  const invite = await api.post(`/reports/${doc.id}/invite`, {
    kind: "externo",
    reviewer_name: "Par Público",
    reviewer_email: `${uid("par").toLowerCase()}@universidad.edu`,
  });
  await request.post(`/api/public/reviews/${invite.token}/coi`, { data: { accepted: true } });
  await request.post(`/api/public/reviews/${invite.token}/submit`, { data: { verdict: "aprobado" } });
  for (const status of ["aprobado_comite", "publicado"]) await api.post(`/reports/${doc.id}/transition`, { status });
  return tech;
}

test("públicas: búsqueda compartible, filtros, descarga, ficha y transparencia", async ({ page, request }) => {
  test.setTimeout(150_000);
  const errors = watchErrors(page);
  const api = await apiAs(request);
  const cycle = await createCycle(api, { status: "en_evaluacion" });
  const mark = uid("Pub").replace(/[^A-Za-z0-9]/g, "");
  const first = await publish(api, request, cycle, `Canción ${mark} Uno`);
  const second = await publish(api, request, cycle, `Canción ${mark} Dos`);

  // Búsqueda sin tildes ni mayúsculas; el criterio queda en la dirección.
  await page.goto("/expedientes");
  await settle(page);
  await page.getByLabel("Buscar expediente").fill(`cancion ${mark.toLowerCase()}`);
  await page.getByRole("button", { name: "Buscar" }).click();
  await expect(page.getByTestId("public-count")).toContainText("2 expedientes con estos criterios");
  await expect(page).toHaveURL(/q=cancion/);
  await expect(page.getByTestId("public-chips")).toContainText("Texto: cancion");
  const card = page.getByTestId(`public-item-${first.id}`);
  await expect(card).toContainText("Publicada el");

  // Orden por nombre y enlace compartible: recargar conserva la búsqueda.
  await page.getByTestId("public-sort").selectOption("nombre");
  await expect(page).toHaveURL(/sort=nombre/);
  await expect(page.locator(".public-fiche-list li").first()).toContainText("Dos");
  await page.reload();
  await settle(page);
  await expect(page.getByLabel("Buscar expediente")).toHaveValue(`cancion ${mark.toLowerCase()}`);
  await expect(page.getByTestId("public-count")).toContainText("2 expedientes");

  // Descarga de los resultados filtrados.
  const [download] = await Promise.all([page.waitForEvent("download"), page.getByTestId("public-export").click()]);
  expect(download.suggestedFilename()).toBe("expedientes_publicos_iets.csv");

  // Quitar el filtro desde su etiqueta.
  await page.getByRole("button", { name: /Quitar el filtro Texto/ }).click();
  await expect(page).not.toHaveURL(/q=/);

  // Ficha: datos completos, índice, relacionadas y cita.
  await page.goto(`/expedientes/${first.id}`);
  await settle(page);
  await expect(page.locator(".iets-dossier")).toContainText(`Canción ${mark} Uno`);
  const meta = page.getByTestId("public-fiche-meta");
  await expect(meta).toContainText("Fase de desarrollo");
  await expect(meta).toContainText("Publicada");
  await expect(page.getByText("Contenido de la ficha").first()).toBeVisible();
  await expect(page.getByText("Cómo citar")).toBeVisible();
  await expect(page.locator(".iets-dossier")).not.toContainText("Texto público de comparators_sgsss");
  await expect(page.getByTestId("public-related")).toContainText(`Canción ${mark} Dos`);
  await page.getByTestId("public-related").getByRole("link", { name: `Canción ${mark} Dos` }).click();
  await expect(page).toHaveURL(new RegExp(`/expedientes/${second.id}$`));
  await expect(page.locator(".iets-dossier h2")).toContainText("Dos");

  // Atrás vuelve a la ficha anterior.
  await page.goBack();
  await expect(page.locator(".iets-dossier h2")).toContainText("Uno");

  // Transparencia: distribuciones nuevas y barras que llevan al buscador filtrado.
  await page.goto("/transparencia");
  await settle(page);
  await expect(page.getByText("Última publicación")).toBeVisible();
  await expect(page.getByTestId("public-by-phase")).toBeVisible();
  await expect(page.getByTestId("public-recent")).toContainText(`Canción ${mark}`);
  await page.getByTestId("public-by-year").getByRole("link").first().click();
  await expect(page).toHaveURL(/\/expedientes\?year=\d{4}/);
  await expect(page.getByTestId("public-chips")).toContainText("Publicadas en");

  if (process.env.SHOTS_OUT) {
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.screenshot({ path: `${process.env.SHOTS_OUT}/publicas_buscador.png`, fullPage: true });
    await page.goto(`/expedientes/${first.id}`);
    await settle(page);
    await page.screenshot({ path: `${process.env.SHOTS_OUT}/publicas_ficha.png`, fullPage: true });
    await page.goto("/transparencia");
    await settle(page);
    await page.screenshot({ path: `${process.env.SHOTS_OUT}/publicas_transparencia.png`, fullPage: true });
  }

  // 390 px sin desbordes en la ficha.
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto(`/expedientes/${first.id}`);
  await settle(page);
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  expect(overflow).toBeLessThanOrEqual(1);
  expectClean(errors);
});
