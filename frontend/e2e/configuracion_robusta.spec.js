// Configuración: revisión automática con enlaces a cada panel e historial de cambios sin valores de llaves.
import { test, expect } from "@playwright/test";
import { loginAs, watchErrors, expectClean, settle, uid } from "./helpers";
import { apiAs } from "./crud_helpers";

test("configuración: la revisión señala lo pendiente y lleva al panel; el historial dice quién cambió qué", async ({ page }) => {
  test.setTimeout(120_000);
  const errors = watchErrors(page);
  const api = await apiAs(page.request);
  const email = `${uid("cfg").toLowerCase()}@iets.org.co`;
  const before = await api.get("/config");
  await api.put("/config", { ncbi_email: email });

  await loginAs(page, "superadmin", "/configuracion");
  await settle(page);

  // Revisión: once puntos, con el modelo de IA sin llave como pendiente en el entorno de pruebas.
  const check = page.getByTestId("config-checklist");
  await expect(check).toContainText("Revisión de la configuración");
  const data = await api.get("/config/checklist");
  expect(data.items).toHaveLength(11);
  if (!data.attention) await page.getByTestId("config-checklist-toggle").click();
  const ai = page.getByTestId("config-check-ia");
  await expect(ai).toContainText("Modelo de IA");
  await expect(ai).toHaveAttribute("data-status", data.items.find((i) => i.key === "ia").status);
  await expect(page.getByTestId("config-check-correo")).toContainText("Variables del servidor");

  if (process.env.SHOTS_OUT) {
    await page.setViewportSize({ width: 1440, height: 1100 });
    await check.screenshot({ path: `${process.env.SHOTS_OUT}/configuracion_puntos.png` });
    await page.setViewportSize({ width: 1280, height: 720 });
  }

  // El botón del punto abre su panel.
  await page.getByTestId("config-check-modelo").getByRole("button", { name: "Abrir el panel" }).click();
  await expect(page).toHaveURL(/tab=inteligencia/);
  await expect(page.getByTestId("intelligence-panel")).toBeVisible();

  // Historial: el cambio del correo aparece con quién lo hizo y se puede buscar.
  await page.getByRole("button", { name: "Historial de cambios" }).click();
  const history = page.getByTestId("config-history");
  await expect(history).toContainText("Cambio en las llaves de fuentes");
  await history.getByLabel("Buscar en el historial de cambios").fill(email);
  await expect(history.locator("tbody tr")).toHaveCount(1);
  await expect(history.locator("tbody tr")).toContainText(`ncbi_email: ${email}`);
  await history.getByLabel("Buscar en el historial de cambios").fill("zzzz-no-existe");
  await expect(history).toContainText("Ningún cambio coincide con la búsqueda.");

  if (process.env.SHOTS_OUT) {
    await history.getByLabel("Buscar en el historial de cambios").fill("");
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.screenshot({ path: `${process.env.SHOTS_OUT}/configuracion_revision.png` });
  }

  // 390 px sin desbordes.
  await page.setViewportSize({ width: 390, height: 844 });
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  expect(overflow).toBeLessThanOrEqual(1);

  await api.put("/config", { ncbi_email: before.ncbi_email || "" });
  expectClean(errors);
});

test("configuración: un proveedor de IA inventado se rechaza y un perfil sin permiso no ve la revisión", async ({ page }) => {
  const api = await apiAs(page.request);
  await api.put("/config", { ai_provider: "chatgpt" }, 422);
  const other = await apiAs(page.request, "evaluador_tecnico");
  await other.get("/config/checklist", 403);
  await other.get("/config/history", 403);
});
