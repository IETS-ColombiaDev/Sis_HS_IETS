// Textos que escribe el servidor al sugerir campos (backend/app/field_assist.py y routers/assist.py).

export default {
  "Modelo del sistema": "System's model",
  "Reglas": "Rules",
  "El texto menciona esa fase.": "The text mentions that phase.",
  "Propuesto por el modelo de IA a partir del texto.": "Proposed by the AI model from the text.",
  "Es la indicación registrada en la tecnología.": "It is the indication recorded for the technology.",
  "Fase y ensayos ya registrados en la tecnología.": "Phase and trials already recorded for the technology.",
  "Borrador del modelo de IA con los datos de la tecnología. Revíselo antes de guardar.": "Draft by the AI model from the technology's data. Review it before saving.",
  "El modelo de IA no respondió: estas propuestas son del modelo del sistema y de las reglas.": "The AI model did not respond: these proposals come from the system's model and the rules.",
  "Sin modelo de IA: estas propuestas son del modelo del sistema y de las reglas.": "No AI model: these proposals come from the system's model and the rules.",
  "No hay señales parecidas guardadas ni datos suficientes en el texto para proponer algo.": "There are no similar saved signals or enough data in the text to propose anything.",
  "No hay nada que proponer: los campos ya coinciden con lo que sugeriría el sistema.": "There is nothing to propose: the fields already match what the system would suggest.",
  "Todos los campos que admiten sugerencia ya tienen texto.": "All the fields that accept suggestions already have text.",
  "Borradores del modelo de IA con los datos de la tecnología. Son un punto de partida: revise cada uno.": "Drafts by the AI model from the technology's data. They are a starting point: review each one.",
  "El modelo de IA no respondió: solo se proponen los campos que salen de datos ya registrados.": "The AI model did not respond: only fields that come from recorded data are proposed.",
  "Sin modelo de IA: solo se proponen los campos que salen de datos ya registrados.": "No AI model: only fields that come from recorded data are proposed.",
  "El modelo de IA no respondió y no hay datos registrados que llenen estos campos.": "The AI model did not respond and there is no recorded data to fill these fields.",
  "Sin modelo de IA y no hay datos registrados que llenen estos campos.": "No AI model and there is no recorded data to fill these fields.",
  "Escriba al menos el título o el resumen para poder sugerir.": "Write at least the title or the summary to get suggestions.",
  "Esos campos no admiten sugerencias: las cifras presupuestales y las notas reservadas las escribe el equipo.": "Those fields do not accept suggestions: budget figures and reserved notes are written by the team.",
  "Este formulario todavía no admite sugerencias.": "This form does not accept suggestions yet.",
  "Su perfil no edita este formulario, así que no puede pedir sugerencias para él.": "Your profile does not edit this form, so it cannot request suggestions for it.",
  "El formulario es demasiado largo para pedir sugerencias de una vez.": "The form is too long to request suggestions in one go.",
  "El expediente ya fue publicado: no admite cambios.": "The dossier has already been published: it does not accept changes.",
  "Expediente no encontrado": "Dossier not found",
  "Sugerencia de campos": "Field suggestion",
  "Propuesta de campo aplicada o descartada": "Field proposal applied or dismissed",
};

export const patterns = [
  {
    re: /^(\d+) señales parecidas que el equipo ya guardó tienen ese valor \(por ejemplo: ([\s\S]+)\)\.$/,
    en: "$1 similar signals the team has already saved have that value (for example: $2).",
  },
  {
    re: /^Por la fase \((.+)\): es una referencia, no reemplaza el cálculo de horizonte del ciclo\.$/,
    en: (m, ts) => `From the phase (${ts(m[1])}): it is a reference, it does not replace the cycle's horizon calculation.`,
  },
  { re: /^El texto menciona «(.+)»\.$/, en: "The text mentions «$1»." },
  {
    re: /^Propuestas del modelo de IA y del modelo del sistema, con (\d+) señales parecidas a la vista\.$/,
    en: "Proposals from the AI model and the system's model, with $1 similar signals in view.",
  },
];
