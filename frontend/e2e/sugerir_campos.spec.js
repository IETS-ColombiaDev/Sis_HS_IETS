// Botón «Sugerir con IA» en la ficha de la señal: propone con las reglas y con el modelo del sistema
// (lo aprendido de señales parecidas), aplica al formulario y registra lo que la persona decide.
// El servidor de pruebas corre sin modelo de IA: se verifica el trabajo del modelo del sistema.
import { test, expect } from "@playwright/test";
import { loginAs, watchErrors, expectClean, settle, uid } from "./helpers";
import { apiAs, expectToast, fixtureSource } from "./crud_helpers";

test("sugerir campos: el modelo del sistema propone, se aplica al formulario y aprende", async ({ page, baseURL }) => {
  test.setTimeout(150_000);
  const errors = watchErrors(page);
  const api = await apiAs(page.request);
  const mark = uid("Sug").replace(/[^A-Za-z0-9]/g, "");
  // Vocabulario propio para que las señales parecidas sean las de esta prueba.
  const text = `zorbicardio${mark} zentraval${mark} implante para insuficiencia cardiaca con valvula aortica`;
  const source = await fixtureSource(api, baseURL);
  for (let i = 0; i < 4; i += 1) {
    await api.post("/findings", {
      source_id: source.id, title: `${mark} Cardiodev ${i}`, summary: `${text} modelo ${i}`, technology: `Cardiodev ${i}`,
      technology_type: "dispositivo", horizon: "transicional", therapeutic_area: `Cardiología ${mark}`,
    });
  }
  const target = await api.post("/findings", { source_id: source.id, title: `${mark} Nueva señal`, summary: `${text}. Ensayo fase III en curso.` });
  const before = await api.get("/assist/stats");

  await loginAs(page, "evaluador_tecnico", "/senales");
  await settle(page);
  await page.getByLabel("Buscar señal").fill(`${mark} Nueva`);
  await page.getByRole("button", { name: "Tabla" }).click();
  const row = page.locator(".data-table tbody tr", { hasText: `${mark} Nueva señal` });
  await row.getByRole("button", { name: `Editar ${mark} Nueva señal` }).click();

  // El botón dice con qué va a sugerir.
  const assist = page.getByTestId("ai-suggest-finding");
  const status = await (await page.request.get("/api/status")).json();
  await expect(assist.getByTestId("ai-suggest-button")).toContainText(status.ai_enabled ? "Sugerir con IA" : "Sugerir con el modelo del sistema");
  await assist.getByTestId("ai-suggest-button").click();
  const panel = assist.getByTestId("ai-suggest-panel");
  await expect(panel).toBeVisible({ timeout: 60_000 });

  // El área sale de las señales parecidas; la fase, del propio texto.
  const area = panel.getByTestId("ai-suggest-item-therapeutic_area");
  await expect(area).toContainText(`Cardiología ${mark}`);
  await expect(area).toContainText("señales parecidas que el equipo ya guardó");
  await expect(panel.getByTestId("ai-suggest-item-phase")).toContainText("Fase III");

  if (process.env.SHOTS_OUT) {
    await page.setViewportSize({ width: 1440, height: 1000 });
    await page.screenshot({ path: `${process.env.SHOTS_OUT}/sugerir_campos.png` });
    await page.setViewportSize({ width: 1280, height: 720 });
  }

  // Aplicar una, descartar otra: el formulario cambia y nada se guarda todavía.
  await panel.getByTestId("ai-suggest-apply-therapeutic_area").click();
  await expect(page.locator("#finding-area")).toHaveValue(`Cardiología ${mark}`);
  await expect(area).toContainText("Aplicada: revise y guarde.");
  await panel.getByTestId("ai-suggest-dismiss-phase").click();
  await expect(page.locator("#finding-phase")).toHaveValue("");
  expect((await api.get(`/findings/${target.id}`)).therapeutic_area).toBe("");

  // Al guardar queda lo aplicado, y el sistema registró las dos decisiones.
  await page.getByRole("button", { name: "Guardar", exact: true }).click();
  await expectToast(page, "Señal actualizada");
  expect((await api.get(`/findings/${target.id}`)).therapeutic_area).toBe(`Cardiología ${mark}`);
  await expect.poll(async () => (await api.get("/assist/stats")).decided).toBe(before.decided + 2);
  expect((await api.get("/assist/stats")).applied).toBe(before.applied + 1);
  expectClean(errors);
});

test("sugerir campos: un perfil que no edita señales no puede pedir sugerencias", async ({ page }) => {
  const api = await apiAs(page.request, "tomador_decisiones");
  await api.post("/assist/suggest", { entity: "finding", values: { title: "x" } }, 403);
});
