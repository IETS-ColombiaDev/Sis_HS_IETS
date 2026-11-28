// Usuarios: cuentas por perfil, detalle con historia, motivo al desactivar, cierre de sesiones y descarga.
import { test, expect } from "@playwright/test";
import { loginAs, watchErrors, expectClean, settle, uid } from "./helpers";
import { apiAs, expectToast } from "./crud_helpers";

test("usuarios: historia de la cuenta, motivo al desactivar y descarga del listado", async ({ page }) => {
  test.setTimeout(120_000);
  const errors = watchErrors(page);
  const api = await apiAs(page.request);
  const email = `${uid("robusto").toLowerCase()}@iets.org.co`;
  const created = await api.post("/users", { email, name: "Cuenta Robusta", role: "evaluador_clinico" }, 201);
  await api.put(`/users/${created.user.id}`, { role: "evaluador_tecnico", reason: "Cambio de equipo" });

  await loginAs(page, "superadmin", "/usuarios");
  await settle(page);
  await expect(page.getByRole("heading", { level: 1, name: /Usuarios y perfiles/ })).toBeVisible();

  // Cuentas por perfil: el botón filtra la tabla.
  await page.getByTestId("users-role-evaluador_tecnico").click();
  const row = page.getByTestId(`user-row-${email}`);
  await expect(row).toBeVisible();
  await expect(row).toContainText("acción(es) en 30 días");
  await page.getByTestId("users-role-evaluador_tecnico").click();

  // Detalle: historia con el cambio de perfil y su motivo.
  await page.locator("#users-search").fill(email);
  await page.getByTestId(`user-detail-${email}`).click();
  const history = page.getByTestId("user-history");
  await expect(history).toContainText("Cuenta creada");
  await expect(history).toContainText("Evaluador clínico → Evaluador técnico · Motivo: Cambio de equipo");
  await page.getByTestId("user-close-sessions").click();
  await expectToast(page, "Sesiones de Cuenta Robusta cerradas");
  await expect(history).toContainText("Sesiones cerradas por un administrador");

  if (process.env.SHOTS_OUT) {
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.screenshot({ path: `${process.env.SHOTS_OUT}/usuarios_detalle.png` });
    await page.setViewportSize({ width: 1280, height: 720 });
  }
  await page.keyboard.press("Escape");

  // Desactivar con motivo.
  await row.getByRole("button", { name: `Desactivar ${email}` }).click();
  await page.locator("#user-deactivate-reason").fill("Fin de contrato");
  await page.getByTestId("user-deactivate-confirm").click();
  await expectToast(page, "Cuenta Robusta fue desactivado");
  const overview = await api.get(`/users/${created.user.id}/overview`);
  expect(overview.history[0].detail).toBe("Motivo: Fin de contrato");

  // Descarga del listado.
  const [download] = await Promise.all([page.waitForEvent("download"), page.getByTestId("users-export").click()]);
  expect(download.suggestedFilename()).toBe("usuarios_y_perfiles.csv");
  expectClean(errors);
});
