# Análisis de fuentes sin acceso: por qué fallan y qué hacer

09/12/2026 · Escaneo de Horizonte IETS · El detalle fuente por fuente va en un Excel aparte, que no se guarda en el repositorio

> **Actualización (09/12, v7.35.0).** Las 18 «sin acceso» del informe del 09/12 son intentos del 26–27/11, anteriores a la v7.7.0 (respaldo por buscadores web, desplegada el 03/12). Desde entonces no se ha corrido una vigilancia completa. Además, la v7.35.0 agrega rutas oficiales para casi todas (sección 8). El resultado real se confirma con la próxima vigilancia completa en producción.

## 1. Qué se cruzó

| Insumo | Qué dice |
|---|---|
| Consolidado, hoja «PRUEBA FINAL FUENTES M0» (26/11, 11:45, equipo de desarrollo) | 115 de 115 atendidas, 0 sin acceso, 29 por respaldo (22 por Google Noticias) |
| Vigilancia en producción, 26/11 11:48 (`informe_acceso_fuentes_2026-11-26.csv`) | 95 entraron, **20 sin acceso**, 646 nuevas de 1.124 |
| Vigilancia en producción, 26/11 17:48 | 96 entraron, 19 sin acceso, 575 nuevas de 1.143 |
| Último resultado por fuente al 09/12 (`informe_acceso_fuentes_2026-12-09.csv`) | 80 entraron, 8 por respaldo, 9 sin señales, **18 sin acceso** |
| Consolidado, «Fuentes del inventario que no entran a la vigilancia automática» | **26** fuentes: 18 de información general o metodológica y 8 de consulta manual (tipo E) |

## 2. La diferencia entre la prueba final y producción

La prueba final del consolidado dio 0 fuentes sin acceso. Producción da entre 18 y 20. **Las fuentes son las mismas. Lo que cambia es desde dónde se consultan.**

El sistema entra a cada fuente así: primero lee el sitio; si el sitio lo rechaza, prueba los respaldos (RSS oficial, índice de la revista en PubMed y, como último recurso, Google Noticias del dominio).

- **Desde el equipo de desarrollo** (red de oficina), Google Noticias respondía. Por eso las 20 aparecieron como «entró por respaldo».
- **Desde el servidor de producción** (Render, un centro de datos), Google Noticias responde 503 o 429 a todas. Así quedó registrado en las 20: «Google News: HTTP 503». Sin el último respaldo, la fuente queda en «No pudo entrar».

Además, el **cliente compatible con navegador** está apagado en producción. Está pensado justo para estos sitios, y encenderlo es una decisión pendiente del IETS (compromiso 7 del cierre del Módulo 0).

> El texto propuesto como comentario final del equipo técnico dice que en la prueba final «ninguna quedó sin acceso». Es cierto para la prueba hecha desde desarrollo, pero no para producción. Conviene ajustarlo antes de firmar, con una frase como: «en producción, 18 fuentes no permiten la lectura automática; ver el análisis del 09/12».

## 3. Las 20 fuentes que Lorena revisó: por qué ella sí las abre y el sistema no

Lorena tiene razón: las fuentes están bien. La URL es correcta (salvo dos casos) y el contenido es público. La diferencia está en **quién pregunta y desde dónde**. Ella usa un navegador, desde una red de oficina u hogar. El sistema es un programa en un servidor de centro de datos. Muchos sitios tratan distinto esos dos casos.

| Grupo | Fuentes | Causa | ¿Qué hacer? |
|---|---|---|---|
| **A. Bloqueo anti-robot (HTTP 403)** · 13 | ANZCTR, Abbott (medicamentos), AbbVie, BD (3), Bayer (2), CDA-AMC, Doc Guide, J&J (pipeline), Lilly, Medical Device Network | El sitio está detrás de un cortafuegos comercial (tipo Akamai o Cloudflare) que deja pasar navegadores y rechaza programas desde centros de datos | Encender el cliente compatible con navegador y comprobarlo en la siguiente vigilancia. Si alguna sigue bloqueada, pasarla a consulta manual (tipo E) |
| **B. El sitio no responde al servidor** · 4 | CDSCO, CTRI (India), TGA (2) (Australia) | Sitios de gobierno que no contestan, o tardan más del límite, cuando la conexión viene del servidor en la nube. Desde Colombia en un navegador cargan normal | Igual que el grupo A. TGA «ARTG» ya entró el 09/12 por buscadores |
| **C. Buscador / formulario (HTTP 400)** · 1 | FDA, buscador PMA | Es un formulario: sin una búsqueda, el servidor de la FDA rechaza la petición automática. La persona ve el formulario | Ya entró sola el 09/12. Para que sea estable, leer las PMA por la API oficial openFDA, que el sistema ya usa |
| **D. Suscripción / usuario (HTTP 401)** · 1 | Reuters Salud | Es el servicio por suscripción de Reuters Health (eLine): sin credenciales no entrega nada | Pasar a tipo E o reemplazar por la sección pública de salud de Reuters |
| **E. URL a corregir en la matriz (HTTP 406)** · 1 | «Medical Data» | La fila se llama Medical Data pero la URL es de New Scientist, que además rechaza clientes que no parecen navegador | Corregir la URL en la matriz |

Al 09/12 siguen sin acceso 18 de las 20. Las únicas que se recuperaron son el buscador PMA de la FDA y TGA «ARTG».

## 4. Las que sí entran, pero no dan señales (el caso MHRA)

Aquí el sitio sí responde (HTTP 200). El problema es **la forma en que el sitio publica**:

- **Los títulos no nombran tecnologías (MHRA).** La colección publica un documento por mes («Marketing authorisations granted in …»). Los medicamentos están dentro del PDF. El filtro de términos descarta esos títulos porque no nombran ninguna tecnología. Para sacarle señales hay que leer los PDF (desarrollo nuevo) o consultarla a mano una vez al mes.
- **Listados sin enlace propio (AIFA huérfanos, EUDAMED).** La dirección lleva «#/…»: esa parte solo la interpreta el navegador. Al servidor le llega la portada vacía del buscador, y el listado no existe como página que se pueda leer.
- **Buscadores sin resultados por defecto (ScanMedicine ×2, IRCT).** Muestran resultados solo después de escribir una búsqueda.
- **Páginas de presentación (J&J innovación, Medtronic ×2).** Describen áreas o programas, no productos. Son candidatas a «información general» en la matriz.
- **Listado que se dibuja después de abrir la página (Boehringer).** Los nombres de las moléculas llegan aparte; se verifica con el cliente compatible con navegador o con la IA encendida.

EUDAMED, IRCT y el índice anual de aprobaciones de la FDA sí dieron señales el 09/12. En ellas el resultado depende de lo que esté publicado en el momento.

## 5. Las 26 fuentes del consolidado que no se vigilan

**Ninguna de las 26 aparece en los informes de acceso.** No fallan: el sistema no las visita porque así lo marca la matriz.

| Tipo | Cuántas | Causa |
|---|---|---|
| Portadas (EMA, FDA, MFDS, NMPA, PMDA, Swissmedic) | 6 | Página de inicio. Los listados concretos de esas agencias **sí** están en vigilancia |
| Sin listado ni buscador (Comisión Europea, NMPA dispositivos y medicamentos) | 3 | La matriz las tiene en «Fuentes sin buscador»; los listados de NMPA solo existen en chino |
| Páginas descriptivas o de programa (FDA Breakthrough, PCORI) | 2 | Explican un programa. La base de PCORI sí se vigila por API |
| Informe anual en PDF (AIFA Orizzonte) | 1 | Consulta manual una vez al año |
| Base con buscador (INAHTA) · blog de un tercero (Cisema / NMPA) | 2 | Revisar con el equipo técnico si pasan a consulta activa |
| **Health Canada, «submissions under review/completed»** | **4** | **Mal clasificadas**: son tablas públicas de solicitudes que se actualizan seguido. Recomendado: pasarlas a «Consulta activa» |
| Suscripción o usuario (EMBASE, Scopus, IHSI, Synapse) | 4 | Licencia, cuenta de miembro o registro. Siguen como consulta manual |
| Buscador con filtros o descarga de archivo (EMA ×2) | 2 | Su contenido llega por el archivo oficial de datos de EMA. La lista mensual «under evaluation» podría automatizarse |
| Boston Scientific (2) | 2 | Están como tipo E por la protección del sitio. Si se enciende el cliente compatible con navegador, pueden pasar a vigilancia automática |

## 6. En qué se diferencian las que fallan de las que sí entran

Las 95 que entran y las 20 que no **no se diferencian por la calidad de la fuente ni por el tipo de contenido**. Se diferencian por la infraestructura del sitio:

- Las que fallan son sobre todo **sitios corporativos de farmacéuticas y medtech grandes** (AbbVie, Bayer, Lilly, BD, J&J, Abbott) y **medios comerciales**, que pagan protección anti-robot. Se suman **sitios de gobierno de India y Australia**, que no atienden conexiones desde la nube.
- Las que entran son, en su mayoría, **agencias regulatorias y registros** que publican para consulta abierta (FDA, PMDA, Swissmedic, MFDS, ISRCTN, ReBEC) o que tienen **API oficial** (ClinicalTrials.gov, openFDA, EMA, PubMed, CTIS, Health Canada, PCORI).
- Las revistas con bloqueo (NEJM, Lancet, BMJ, JAMA, Cochrane, NYT) **no fallan** porque tienen una ruta oficial alterna: el índice en PubMed o su RSS.

## 7. Decisiones y acciones propuestas

| # | Acción | Quién | Efecto esperado |
|---|---|---|---|
| 1 | Decidir si se enciende el cliente compatible con navegador (Configuración › Parámetros de fuentes) | Equipo técnico IETS | Es la vía para los grupos A, B y E (hasta 18 fuentes). Respeta robots.txt y no resuelve captcha ni inicia sesión. Se confirma con la siguiente vigilancia |
| 2 | Pasar las 4 páginas de Health Canada a «Consulta activa» | Equipo técnico (matriz) | 4 fuentes nuevas en vigilancia |
| 3 | Corregir «Medical Data» y decidir sobre Reuters Salud (tipo E o reemplazo) | Equipo técnico (matriz) | 2 fuentes bien definidas |
| 4 | Leer el buscador PMA de la FDA por openFDA | Desarrollo | 1 fuente estable |
| 5 | Pasar a «información general» las páginas de presentación (J&J innovación, Medtronic ×2) | Equipo técnico (matriz) | Menos ruido en «entró sin señales» |
| 6 | Lectura de los PDF mensuales de MHRA | Desarrollo (si se prioriza) | Señales reales de MHRA |
| 7 | Ajustar el comentario final del cierre del Módulo 0 (ver sección 2) | Equipo técnico | Que el cierre diga lo que pasa en producción |

## 8. Por dónde entra ahora cada una (v7.35.0)

Las consultas reales a los registros se verificaron desde desarrollo el 09/12.

| Fuente | Ruta nueva | Verificado 09/12 |
|---|---|---|
| AbbVie (pipeline) | Ensayos fase II–IV de AbbVie en ClinicalTrials.gov → sala de prensa news.abbvie.com | 40 ensayos |
| Bayer (2) | Ensayos de Bayer en ClinicalTrials.gov | 39 ensayos |
| Lilly | Ensayos de Eli Lilly en ClinicalTrials.gov | 40 ensayos |
| J&J (pipeline) | Ensayos de Janssen en ClinicalTrials.gov → sala de prensa jnj.com | 40 ensayos |
| Abbott (medicamentos) | ClinicalTrials.gov (hoy vacío) → RSS de la sala de prensa de Abbott | RSS válido |
| BD (3) | Autorizaciones 510(k) de BD en openFDA → sala de prensa news.bd.com | 12 autorizaciones |
| FDA buscador PMA | Aprobaciones PMA recientes en openFDA | 40 aprobaciones |
| ANZCTR | Ensayos con sede en Australia o Nueva Zelanda en ClinicalTrials.gov (aproximación, no es el mismo registro) | 40 ensayos |
| CTRI | Ensayos con sede en India en ClinicalTrials.gov (aproximación) | 40 ensayos |
| CDA-AMC | Informes de la agencia indexados en PubMed (NCBI Bookshelf) | 40 informes |
| Medical Device Network | RSS oficial de la sección de dispositivos | RSS válido |
| «Medical Data» (New Scientist) | RSS de la sección de salud de New Scientist | No verificado |
| CDSCO, TGA (2), Doc Guide | Buscadores web (ya en producción desde la v7.7.0; TGA «ARTG» entró así el 03/12) y, si se enciende, el cliente compatible con navegador | — |
| Reuters Salud | Sin ruta: servicio por suscripción. Corregir en la matriz | — |

Para cubrir lo que queda, encender **Configuración › Parámetros de fuentes › cliente compatible con navegador**. Respeta robots.txt; no resuelve captcha ni inicia sesión.

---

## 9. Respuesta propuesta para Lorena

> Hola, Lorena:
>
> Revisamos una por una las fuentes que marcaste. Tienes razón: están bien. Las URL son correctas (salvo dos) y el contenido es público. La diferencia es desde dónde se consultan.
>
> Cuando abres el enlace, entras con un navegador desde una red de oficina. El sistema consulta desde un servidor en la nube, y varios sitios distinguen esos dos casos:
>
> - **13 fuentes** (AbbVie, Bayer ×2, Lilly, BD ×3, J&J pipeline, Abbott medicamentos, ANZCTR, CDA-AMC, Doc Guide, Medical Device Network) tienen protección anti-robot. Dejan pasar navegadores y rechazan programas (error 403).
> - **4 fuentes** (CDSCO y CTRI de India, y las dos de TGA de Australia) no responden a conexiones desde servidores en la nube.
> - El buscador PMA de la FDA es un formulario que rechaza consultas automáticas sin búsqueda; ya entró el 09/12.
> - **Reuters Salud** pide usuario y contraseña (servicio por suscripción) y **«Medical Data»** tiene en la matriz la URL de New Scientist. Esas dos hay que corregirlas en la matriz.
>
> En la prueba final del 26/11, hecha desde el equipo de desarrollo, todas entraron porque el respaldo por Google Noticias respondía. Desde el servidor de producción ese respaldo está bloqueado, y por eso la vigilancia real marca 18 a 20 sin acceso. Ajustaremos el texto del cierre para que lo diga así.
>
> MHRA es otro caso: el sistema sí entra, pero la página solo lista documentos mensuales en PDF («Marketing authorisations granted in …») y los medicamentos están dentro del PDF. Por eso no saca señales.
>
> Sobre las 26 fuentes del consolidado que no se vigilan: no son fallas, la matriz las deja fuera por ser portadas, páginas informativas o bases con suscripción (EMBASE, Scopus, IHSI, Synapse). Encontramos 4 de Health Canada que sí son listados y recomendamos pasarlas a consulta activa.
>
> Para recuperarlas, desde la versión 7.35.0 el sistema lee ese mismo contenido en registros oficiales cuando el sitio lo bloquea. El pipeline de AbbVie, Bayer, Lilly y J&J sale de sus ensayos en ClinicalTrials.gov; BD y el buscador PMA de la FDA, de openFDA; CDA-AMC, de PubMed; Medical Device Network y Abbott, de su RSS oficial. Para CDSCO, TGA y Doc Guide queda el respaldo por buscadores y, si el IETS lo decide, el «cliente compatible con navegador» (Configuración › Parámetros de fuentes). Te adjunto el Excel con el detalle de cada fuente y su causa.
>
> Quedo atento.
