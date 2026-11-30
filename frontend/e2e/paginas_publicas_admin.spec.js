// Configuración › Páginas públicas: encender y apagar, cambiar textos, campos del formulario, logo propio
// y enlaces. Cada cambio se comprueba en la página pública, sin sesión. Al final se restaura todo.
import { test, expect } from "@playwright/test";
import { loginAs, watchErrors, expectClean, settle, uid } from "./helpers";
import { apiAs, expectToast } from "./crud_helpers";

// PNG de 1×1 píxel.
const PNG = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==", "base64");

test("páginas públicas: se apagan, cambian de texto, de campos y de logo desde el panel", async ({ page, browser }) => {
  test.setTimeout(180_000);
  const errors = watchErrors(page);
  const api = await apiAs(page.request);
  const title = uid("Transparencia a la medida");
  // Un visitante sin sesión, en su propio navegador.
  const visitorContext = await browser.newContext();
  const visitor = await visitorContext.newPage();
  const visitorErrors = watchErrors(visitor);

  try {
    await api.post("/config/public-site/reset");
    await loginAs(page, "superadmin", "/configuracion?tab=paginas_publicas");
    await settle(page);
    const panel = page.getByTestId("public-site-panel");
    await expect(panel).toBeVisible();

    // Enlaces: cada página que se puede compartir trae su dirección lista para copiar.
    await expect(panel.getByTestId("public-url-expedientes")).toContainText(/\/expedientes$/);
    await expect(panel.getByTestId("public-copy-postular")).toBeVisible();
    await expect(panel.getByTestId("public-page-revisar")).toContainText("Siempre encendida");

    // Textos: título y aviso de Transparencia.
    await panel.locator("#psp-transparencia-title").fill(title);
    await panel.locator("#psp-transparencia-notice").fill("Cifras actualizadas cada trimestre (E2E).");
    // Campos del formulario: el fabricante pasa a obligatorio y la organización se oculta.
    await panel.getByTestId("public-submit-mode-manufacturer").selectOption("obligatorio");
    await panel.getByTestId("public-submit-mode-submitter_org").selectOption("oculto");
    await page.getByTestId("public-site-save").click();
    await expectToast(page, "Páginas públicas actualizadas.");

    await visitor.goto("/transparencia");
    await settle(visitor);
    await expect(visitor.getByRole("heading", { level: 1, name: title })).toBeVisible();
    await expect(visitor.getByTestId("public-notice")).toContainText("Cifras actualizadas cada trimestre (E2E).");

    await visitor.goto("/postular");
    await settle(visitor);
    await expect(visitor.locator("#ps-manufacturer")).toHaveAttribute("aria-required", "true");
    await expect(visitor.locator("#ps-org")).toHaveCount(0);
    await expect(visitor.getByTestId("complementary-note")).toContainText("Los campos marcados con * son obligatorios");

    // Apagar «Postular»: la página lo dice, el menú deja de ofrecerla y la API se cierra.
    await page.getByTestId("public-toggle-postular").click();
    await expectToast(page, "quedó apagada");
    await expect(page.getByTestId("public-page-postular")).toContainText("Apagada");
    await visitor.goto("/postular");
    await settle(visitor);
    await expect(visitor.getByTestId("public-page-off")).toContainText("Esta página no está disponible");
    await expect(visitor.getByRole("link", { name: "Postular tecnología" })).toHaveCount(0);
    const closed = await visitor.request.post("/api/public/submissions", {
      data: { commercial_name: "x", indication: "y", evidence_links: ["https://ejemplo.org"], submitter_email: "a@b.co", coi_accepted: true },
    });
    expect(closed.status()).toBe(404);

    // Encenderla otra vez.
    await page.getByTestId("public-toggle-postular").click();
    await expectToast(page, "quedó encendida");
    await visitor.goto("/postular");
    await settle(visitor);
    await expect(visitor.getByTestId("public-page-off")).toHaveCount(0);

    // Logo propio de las páginas públicas.
    await page.getByTestId("public-logo-input").setInputFiles({ name: "logo.png", mimeType: "image/png", buffer: PNG });
    await expectToast(page, "Logo de las páginas públicas actualizado.");
    await visitor.goto("/transparencia");
    await settle(visitor);
    await expect(visitor.getByTestId("public-logo").locator("img")).toHaveAttribute("src", /^data:image\/png;base64,/);

    if (process.env.SHOTS_OUT) {
      await page.setViewportSize({ width: 1440, height: 1000 });
      await page.screenshot({ path: `${process.env.SHOTS_OUT}/paginas_publicas_panel.png` });
      await page.setViewportSize({ width: 1280, height: 720 });
      await visitor.setViewportSize({ width: 1280, height: 720 });
      await visitor.screenshot({ path: `${process.env.SHOTS_OUT}/paginas_publicas_visitante.png` });
    }

    // El historial de Configuración registró los cambios.
    const history = await api.get("/config/history");
    expect(history.some((h) => h.action === "config:public_site")).toBe(true);
    expect(history.some((h) => h.action === "config:public_logo")).toBe(true);

    // Restaurar todo desde el panel.
    await page.getByTestId("public-logo-remove").click();
    await expectToast(page, "Logo quitado");
    await page.getByTestId("public-site-reset").click();
    await page.getByRole("dialog").getByRole("button", { name: "Restaurar" }).click();
    await expectToast(page, "restauradas");
    await expect(panel.locator("#psp-transparencia-title")).toHaveValue("");
    await visitor.goto("/transparencia");
    await settle(visitor);
    await expect(visitor.getByRole("heading", { level: 1, name: "Estadísticas agregadas del escaneo" })).toBeVisible();
    expectClean(errors);
    expectClean(visitorErrors);
  } finally {
    // Pase lo que pase, las páginas públicas quedan como venían para las demás pruebas.
    await api.post("/config/public-site/reset");
    await page.request.delete("/api/config/public-site/logo", { headers: { Authorization: `Bearer ${api.token}` } });
    await visitorContext.close();
  }
});
