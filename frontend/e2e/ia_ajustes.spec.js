// Ajustes de la IA, buscadores (robots.txt) y el botón flotante del asistente de navegación.
// El servidor de pruebas corre sin modelo de IA: se prueban los ajustes y lo que no depende de él.
import { test, expect } from "@playwright/test";
import { loginAs, watchErrors, expectClean, settle } from "./helpers";
import { apiAs } from "./crud_helpers";

test("ajustes de la IA: apagar un uso y cambiar su temperatura queda guardado", async ({ page }) => {
  const errors = watchErrors(page);
  const api = await apiAs(page.request);
  await api.post("/config/ai-tuning/reset", {});

  await loginAs(page, "superadmin", "/configuracion?tab=ia_ajustes");
  await settle(page);
  const panel = page.getByTestId("ai-tuning-panel");
  await expect(panel.getByTestId("ai-tuning-nav")).toBeVisible();
  await panel.getByTestId("ai-tuning-enabled-nav").uncheck();
  await panel.getByTestId("ai-tuning-temp-writing").fill("0.8");
  await panel.getByTestId("ai-tuning-save").click();
  await expect(page.getByText("Ajustes de IA guardados")).toBeVisible();

  const saved = await api.get("/config/ai-tuning");
  expect(saved.features.nav.enabled).toBe(false);
  expect(saved.features.writing.temperature).toBe(0.8);
  const status = await api.get("/status");
  expect(status.ai_features.nav).toBe(false);

  await api.post("/config/ai-tuning/reset", {});
  expectClean(errors);
});

test("buscadores: bloqueados por omisión y el permiso se cambia en Páginas públicas", async ({ page, baseURL }) => {
  const api = await apiAs(page.request);
  await api.put("/config/public-site", { search_indexing: false });
  const robots = await page.request.get(`${baseURL}/robots.txt`);
  expect(await robots.text()).toBe("User-agent: *\nDisallow: /\n");
  const health = await page.request.get(`${baseURL}/api/health`);
  expect(health.headers()["x-robots-tag"]).toBe("noindex, nofollow");

  await loginAs(page, "superadmin", "/configuracion?tab=paginas_publicas");
  await settle(page);
  // Se guarda al instante y queda marcada cuando el servidor confirma.
  await page.getByTestId("public-site-indexing-toggle").click();
  await expect(page.getByText("Los buscadores pueden indexar las páginas públicas encendidas.")).toBeVisible();
  await expect(page.getByTestId("public-site-indexing-toggle")).toBeChecked();
  const allowed = await (await page.request.get(`${baseURL}/robots.txt`)).text();
  expect(allowed).toContain("Allow: /expedientes");
  expect(allowed).not.toContain("/revisar");

  await api.put("/config/public-site", { search_indexing: false });
});

test("el botón flotante abre el asistente de navegación y la cabecera no lo repite", async ({ page }) => {
  const errors = watchErrors(page);
  await loginAs(page, "superadmin", "/");
  await settle(page);
  await expect(page.getByTestId("header-nav-assistant")).toHaveCount(0);
  await page.getByTestId("nav-assistant-open").click();
  await expect(page.getByTestId("nav-assistant")).toBeVisible();
  expectClean(errors);
});
