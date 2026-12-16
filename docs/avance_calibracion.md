# Avance de la calibración y del plan de desarrollo del Escaneo de Horizonte

Registro de las tareas de la hoja Desarrollo de `Calibracion_y_Plan_Escaneo_Horizonte.xlsx` (corte 16/12/2026).
Una tarea por rama y por PR hacia `develop`. Estados: Pendiente, En curso, En revisión (PR abierto), Terminada, En espera.

| ID | Tarea | Estado | Rama o PR | Fecha | Nota |
|---|---|---|---|---|---|
| D-01 | Protección de ramas y release v7.34.2 | En espera | | 16/12/2026 | Carlos pidió no hacerlo todavía |
| D-02 | Desduplicar señales dentro de la misma fuente | En revisión | `fix/dedup-misma-fuente` | 16/12/2026 | v7.35.1. 14 pruebas con Abbott, Amgen, AstraZeneca, GE, Gilead y J&J |
| D-03 | Filtrar para que solo pasen nombres de producto o molécula | Pendiente | | | |
| D-04 | Leer tablas, listados, PDF, XML y páginas con JavaScript | Pendiente | | | El backend no ejecuta JavaScript hoy |
| D-05 | Guardado de fuentes con suscripción | Terminada | PR #89 (Valery) | 13/12/2026 | Falta la validación manual de Lorena |
| D-06 | Cruce con la base de registros INVIMA | Pendiente | | | Falta la ruta de la base de Juan Páez |
| D-07 | Fecha de aprobación y regla R-08 (antes de 2021) | Pendiente | | | R-08 en estado Propuesta |
| D-08 | Correo al Dr. Lucas sobre los clústeres | Borrador entregado | `Intruccion26/salida/correo_dr_lucas_validacion_clusteres.md` | 16/12/2026 | Lo envía Carlos |
| D-09 | Cargar la calibración v1 en la IA | Pendiente | | | |
| D-10 | Descarte sugerido para moléculas solo con código (R-07) | Pendiente | | | |
| D-11 | Desduplicar entre fuentes y registrar Nueva indicación | Pendiente | | | Depende de D-02 |
| D-12 | Enlace profundo a la señal | Pendiente | | | |
| D-13 | Separar familias de tecnologías (R-12) | Pendiente | | | |
| D-14 | Fuentes sin buscador o con ingesta apagada; regenerar `matriz_enlaces_eh.json` | Pendiente | | | Depende de la decisión de Lorena y Diana |
| D-15 a D-18 | Segunda prueba, conjunto P1 a P6, alcance M4 y M5, RF-006 | Pendiente | | | Propuestas para Carlos, sin código |

## Bitácora

- **16/12/2026.** D-02: la señal se identifica por su nombre normalizado y su fuente (incluidos los otros enlaces de la
  misma organización). Una repetición actualiza la fecha de la última captura en vez de crear otra señal, y los
  repetidos que ya existían se juntan en la siguiente captura de cada fuente, sin tocar lo que el equipo ya trabajó.
