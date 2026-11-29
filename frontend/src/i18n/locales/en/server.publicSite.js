// Textos que escribe el servidor sobre las páginas públicas administrables
// (backend/app/public_site.py y routers/config.py).

export default {
  "Buscador de expedientes": "Dossier search",
  "Lista y búsqueda de las fichas publicadas.": "List and search of the published records.",
  "Ficha pública de una tecnología": "Public record of a technology",
  "La ficha de cada tecnología publicada y su descarga.": "The record of each published technology and its download.",
  "Estadísticas agregadas de lo publicado.": "Aggregate statistics of what has been published.",
  "Postular una tecnología": "Submit a technology",
  "Formulario para que terceros propongan tecnologías.": "Form for third parties to propose technologies.",
  "Portal del revisor externo": "External reviewer portal",
  "Acceso de cada revisor con su enlace. No se apaga: dejaría revisiones a medias.": "Each reviewer's access through their link. It is not switched off: it would leave reviews half done.",
  "Nombre de quien postula": "Submitter's name",
  "Tecnología reportada (nombre comercial o DCI)": "Reported technology (brand name or INN)",
  "Enlaces a la fuente": "Links to the source",
  "Correo de quien postula": "Submitter's email",
  "Esta página pública no está disponible en este momento.": "This public page is not available at the moment.",
  "El formulario de postulación no está disponible en este momento.": "The submission form is not available at the moment.",
  "Los textos no admiten etiquetas HTML: escriba solo texto.": "Texts do not accept HTML tags: write plain text only.",
  "Para apagar la ficha pública apague también el buscador: sus resultados llevan a la ficha.": "To switch off the public record, switch off the search too: its results lead to the record.",
  "La ficha pública necesita al menos un campo.": "The public record needs at least one field.",
  "Cambio en las páginas públicas": "Public pages change",
  "Páginas públicas restauradas": "Public pages restored",
  "Cambio del logo de las páginas públicas": "Public pages logo change",
};

export const patterns = [
  { re: /^El texto supera el máximo de (\d+) caracteres\.$/, en: "The text exceeds the maximum of $1 characters." },
  { re: /^«(.+)» no se puede apagar\.$/, en: (m, ts) => `«${ts(m[1])}» cannot be switched off.` },
  { re: /^Página desconocida: (.+)\.$/, en: "Unknown page: $1." },
  {
    re: /^Los campos presupuestales y reservados no se pueden publicar: (.+)\.$/,
    en: (m, ts) => `Budget and reserved fields cannot be published: ${m[1].split(", ").map((name) => ts(name)).join(", ")}.`,
  },
  { re: /^Campo desconocido: (.+)\.$/, en: "Unknown field: $1." },
  { re: /^Campo del formulario desconocido: (.+)\.$/, en: "Unknown form field: $1." },
  {
    re: /^Opción no reconocida para «(.+)»\. Use opcional, obligatorio u oculto\.$/,
    en: (m, ts) => `Unrecognised option for «${ts(m[1])}». Use optional, required or hidden.`,
  },
  { re: /^El campo «(.+)» es obligatorio\.$/, en: (m, ts) => `The field «${ts(m[1])}» is required.` },
];
