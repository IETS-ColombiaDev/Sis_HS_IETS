// Asistente que conoce el sistema: temas que explica, preguntas sugeridas con los datos de hoy,
// explicación del cribado con los parámetros vigentes, preguntas para seguir y entrada desde el
// asistente de navegación. Corre en modo sin IA: el asistente responde con lo que el sistema sabe.
import { test, expect } from "@playwright/test";
import { loginAs, watchErrors, expectClean, settle } from "./helpers";

test("asistente: explica el cribado con los parámetros vigentes y propone cómo seguir", async ({ page }) => {
  test.setTimeout(120_000);
  const errors = watchErrors(page);
  await loginAs(page, "superadmin", "/chat?desde=/priorizacion");
  await settle(page);
  const status = await (await page.request.get("/api/status")).json();
  test.skip(status.ai_enabled, "Este caso verifica las respuestas del sistema sin IA.");

  // Preguntas sugeridas: las de la pantalla de origen y los temas que explica.
  await expect(page.getByTestId("chat-suggestions")).toContainText("¿Cómo se calcula la priorización P1–P6?");
  await expect(page.getByTestId("chat-topics")).toContainText("Pregúnteme por cualquier parte del sistema");
  await expect(page.getByTestId("chat-topic-modelo")).toBeVisible();

  // Un tema: la explicación trae los números de los parámetros.
  await page.getByTestId("chat-topic-cribado").click();
  const answer = page.locator(".ch-bubble.is-assistant, .ch-bubble").filter({ hasText: "No es la priorización" }).last();
  await expect(answer).toBeVisible({ timeout: 30_000 });
  await expect(answer).toContainText("si es inminente");
  await expect(answer).toContainText("Modo sin IA");
  const refs = page.getByTestId("chat-refs").last();
  await expect(refs).toContainText("Cómo funciona el sistema");
  await expect(refs.getByRole("link", { name: /Cribado/ })).toHaveAttribute("href", "/filtrado");

  // Preguntas para seguir: una de ellas lleva a la priorización.
  const followups = page.getByTestId("chat-followups");
  await expect(followups).toContainText("Puede seguir con:");
  await followups.getByRole("button", { name: "¿Cómo se calcula la priorización P1–P6?" }).click();
  await expect(page.locator(".ch-bubble").filter({ hasText: "queda PRIORIZADA" }).last()).toBeVisible({ timeout: 30_000 });

  // Cifras de hoy.
  await page.getByLabel("Pregunta para el asistente").fill("¿Cómo vamos hoy? Dame un resumen del estado del sistema.");
  await page.getByLabel("Pregunta para el asistente").press("Enter");
  const state = page.locator(".ch-bubble").filter({ hasText: "Estado actual del sistema" }).last();
  await expect(state).toBeVisible({ timeout: 30_000 });
  await expect(state).toContainText("Modelo analítico:");

  if (process.env.SHOTS_OUT) {
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.screenshot({ path: `${process.env.SHOTS_OUT}/asistente_sistema.png` });
    await page.setViewportSize({ width: 1280, height: 720 });
  }
  expectClean(errors);
});

test("asistente: el asistente de navegación lleva a preguntar por conceptos", async ({ page }) => {
  const errors = watchErrors(page);
  await loginAs(page, "evaluador_tecnico", "/filtrado");
  await settle(page);
  await page.getByRole("button", { name: "Abrir asistente de navegación" }).click();
  await page.getByTestId("nav-assistant-ask-ai").click();
  await expect(page).toHaveURL(/\/chat\?desde=%2Ffiltrado/);
  await expect(page.getByTestId("chat-suggestions")).toContainText("¿Qué es el cribado y cómo se calcula?");

  if (process.env.SHOTS_OUT) {
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.screenshot({ path: `${process.env.SHOTS_OUT}/asistente_temas.png`, fullPage: true });
  }
  expectClean(errors);
});
