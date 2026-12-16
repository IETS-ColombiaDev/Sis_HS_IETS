# Avance de la calibración y del plan de desarrollo del Escaneo de Horizonte

Registro de las tareas de la hoja Desarrollo de `Calibracion_y_Plan_Escaneo_Horizonte.xlsx` (corte 16/12/2026).
Una tarea por rama y por PR hacia `develop`. Estados: Pendiente, En curso, En revisión (PR abierto), Terminada, En espera.

| ID | Tarea | Estado | Rama o PR | Fecha | Nota |
|---|---|---|---|---|---|
| D-01 | Protección de ramas y release v7.34.2 | En espera | | 16/12/2026 | Carlos pidió no hacerlo todavía |
| D-02 | Desduplicar señales dentro de la misma fuente | Terminada | PR #93 | 16/12/2026 | v7.35.1. Falta confirmarlo en una corrida real |
| D-03 | Filtrar para que solo pasen nombres de producto o molécula | Terminada | PR #94 | 16/12/2026 | v7.35.2. El criterio se mide en la segunda muestra (D-15) |
| D-04 | Leer tablas, listados, PDF, XML y páginas con JavaScript | Pendiente | | | El backend no ejecuta JavaScript hoy |
| D-05 | Guardado de fuentes con suscripción | Terminada | PR #89 (Valery) | 13/12/2026 | Falta la validación manual de Lorena |
| D-06 | Cruce con la base de registros INVIMA | Pendiente | | | Falta la ruta de la base de Juan Páez |
| D-07 | Fecha de aprobación y regla R-08 (antes de 2021) | En revisión | `feat/regla-aprobacion-2021` | 16/12/2026 | v7.37.0. Sugiere, no descarta (R-08 en estado Propuesta). Amplatzer depende de D-06 |
| D-08 | Correo al Dr. Lucas sobre los clústeres | Borrador entregado | `Intruccion26/salida/correo_dr_lucas_validacion_clusteres.md` | 16/12/2026 | Lo envía Carlos |
| D-09 | Cargar la calibración v1 en la IA | Terminada | PR #95 | 16/12/2026 | v7.36.0. La kappa se mide en la segunda muestra (D-15) |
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
- **16/12/2026.** D-02 fusionado en `develop` (PR #93).
- **16/12/2026.** D-03: el nombre de cada señal pasa un filtro antes de guardarse, también cuando lo propone la IA.
  Pasan los 37 nombres de producto o molécula del piloto y se retienen las frases de categoría, los marcos y
  colecciones y lo que no es salud. Depurar ruido aplica el mismo criterio a lo que ya está en la bandeja.
- **16/12/2026.** D-03 fusionado en `develop` (PR #94).
- **16/12/2026.** D-09: la IA de clasificación recibe la instrucción, las reglas, los catálogos y los ejemplos de
  `calibracion_eh_v1.json`, y devuelve si sirve, el motivo de descarte, la regla aplicada y una justificación. El
  archivo es un parámetro de Configuración › Inteligencia. Se agrega la condición «Ninguna» y el sistema deja de marcar
  Emergente o Nueva por el horizonte.
- **16/12/2026.** D-09 fusionado en `develop` (PR #95).
- **16/12/2026.** D-07: el sistema saca la fecha de aprobación de la fuente y de los registros de la FDA y la EMA. Si la
  aprobación más reciente es anterior a 2021, la señal llega a la bandeja con «Descarte sugerido: Tecnología no nueva»
  (R-08). No descarta: lo confirma una persona. OraQuick (2004) queda con la sugerencia. Amplatzer Amulet no: su fuente
  trae la aprobación de la FDA del 14/08/2021; el 2016 que anotaron las evaluadoras no aparece en la fuente, y ese caso
  lo resuelve el cruce con INVIMA (D-06).
