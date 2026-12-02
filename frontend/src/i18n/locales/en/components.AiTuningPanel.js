// Ajustes de la IA (Configuración), traducción de títulos, buscadores y asistente de navegación (v7.34.0).
export default {
  "Solo títulos en otra escritura (japonés, chino, coreano, cirílico, árabe…)": "Only titles in another script (Japanese, Chinese, Korean, Cyrillic, Arabic…)",
  "Todo lo que no esté en el idioma de la interfaz": "Everything not in the interface language",
  "No traducir": "Do not translate",
  precisa: "precise",
  equilibrada: "balanced",
  creativa: "creative",
  "muy creativa": "very creative",
  "No se pudieron cargar los ajustes de IA": "Could not load the AI settings",
  "Cargando ajustes de IA…": "Loading AI settings…",
  "Ajustes de IA restaurados": "AI settings restored",
  "Ajustes de IA guardados": "AI settings saved",
  "No se pudieron guardar los ajustes de IA": "Could not save the AI settings",
  "La IA no está conectada: estos ajustes se aplicarán cuando configure el proveedor en «Integración con IA».":
    "AI is not connected: these settings will apply once you set up the provider in “AI integration”.",
  "Dónde se usa la IA": "Where AI is used",
  "Apague un uso y esa función responde sin IA (reglas, buscador local o el respaldo de cada pantalla). La temperatura dice qué tan creativa es la respuesta: baja para extraer y clasificar, más alta para redactar.":
    "Turn a use off and that feature answers without AI (rules, local search or each screen's fallback). Temperature sets how creative the answer is: low to extract and classify, higher to write.",
  "Temperatura de {name}": "Temperature for {name}",
  "Límites y traducción": "Limits and translation",
  "Tokens máximos por respuesta": "Maximum tokens per answer",
  "Tope común; la vigilancia usa el suyo (Prompts de vigilancia).": "Shared cap; monitoring uses its own (Monitoring prompts).",
  "Tiempo de espera (segundos)": "Timeout (seconds)",
  "Para las llamadas que no fijan uno propio.": "For calls that do not set their own.",
  "Diversidad (top-p)": "Diversity (top-p)",
  "1 = la del proveedor. Más bajo, respuestas más previsibles.": "1 = the provider's default. Lower means more predictable answers.",
  "Traducción de títulos en la bandeja y las señales": "Title translation in the inbox and signals",
  "Cada título se traduce una vez con la IA y se guarda; el original queda visible.":
    "Each title is translated once by AI and saved; the original stays visible.",
  "Restaurar valores de fábrica": "Restore defaults",
  "Guardar ajustes": "Save settings",
  "Ajustes de la IA": "AI settings",
  "Dónde se usa la IA, temperatura de cada uso, límites y traducción de títulos.":
    "Where AI is used, temperature per use, limits and title translation.",
  // Catálogo de usos (llega del servidor)
  "Asistente de consulta": "Query assistant",
  "Responde preguntas sobre señales, tecnologías e informes.": "Answers questions about signals, technologies and reports.",
  "Asistente de navegación": "Navigation assistant",
  "Indica dónde está cada pantalla y cómo hacer cada tarea.": "Shows where each screen is and how to do each task.",
  "Sugerir con IA en formularios": "Suggest with AI in forms",
  "Propone valores de campos; sin IA proponen las reglas y el modelo del sistema.":
    "Proposes field values; without AI the rules and the system model propose them.",
  Redacción: "Writing",
  "Mejora notas y redacta borradores de informes y recomendaciones.": "Improves notes and drafts reports and recommendations.",
  "Lectura en la vigilancia": "Reading during monitoring",
  "Lee páginas, clasifica señales y completa datos durante el escaneo.": "Reads pages, classifies signals and fills in data during scanning.",
  "Análisis e indicadores": "Analysis and indicators",
  "Explica tableros y la confiabilidad de las señales.": "Explains dashboards and signal reliability.",
  "Traducción de títulos": "Title translation",
  "Traduce títulos escritos en otro idioma al idioma de la interfaz.": "Translates titles written in another language into the interface language.",
  // Bandeja y señales
  "Traducido · original: {text}": "Translated · original: {text}",
  "Original: {text}": "Original: {text}",
  // Buscadores
  "Buscadores (Google, Bing)": "Search engines (Google, Bing)",
  "Los buscadores pueden indexar las páginas públicas encendidas.": "Search engines can index the public pages that are on.",
  "Los buscadores ya no indexan el sitio.": "Search engines no longer index the site.",
  "Permitir que los buscadores indexen las páginas públicas": "Allow search engines to index the public pages",
  "Apagado (recomendado mientras no se publique): robots.txt bloquea todo el sitio y cada respuesta lleva «noindex». Encendido: solo se indexan el buscador de expedientes, Transparencia y Postular, si están encendidas. El sistema interno y el portal del revisor nunca se indexan.":
    "Off (recommended until you publish): robots.txt blocks the whole site and every response carries “noindex”. On: only the dossier search, Transparency and Submit are indexed, if they are on. The internal system and the reviewer portal are never indexed.",
  // Asistente de navegación
  "Pregunte dónde está algo o qué tiene pendiente (Ctrl+K).": "Ask where something is or what you have pending (Ctrl+K).",
  Asistente: "Assistant",
  "Preguntar al asistente de navegación": "Ask the navigation assistant",
  "Esto puede estar en estas pantallas:": "This may be on these screens:",
  // Mensajes del servidor
  "IA no configurada o apagada para este uso. Revísela en Configuración › IA.": "AI is not configured or is off for this use. Check it in Settings › AI.",
  "Credencial de Google inválida o vencida. Vuelva a ingresar con Google.": "Invalid or expired Google credential. Sign in with Google again.",
  "Los ajustes de IA deben ser un objeto.": "The AI settings must be an object.",
  "El modo de traducción debe ser otras_escrituras, todo o apagada.": "The translation mode must be otras_escrituras, todo or apagada.",
};

export const patterns = [
  { re: /^«(.+)» debe estar entre (.+) y (.+)\.$/, en: "“$1” must be between $2 and $3." },
  { re: /^«(.+)» debe ser un número\.$/, en: "“$1” must be a number." },
  { re: /^Uso de IA no reconocido: (.+)\.$/, en: "Unrecognized AI use: $1." },
];
