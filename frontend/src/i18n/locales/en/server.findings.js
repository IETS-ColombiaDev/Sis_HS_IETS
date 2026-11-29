// Textos que escribe el servidor sobre las señales capturadas
// (backend/app/routers/findings.py y app/priority.py).

export default {
  "Resumen suficiente": "Sufficient summary",
  "Sin horizonte asignado.": "No horizon assigned.",
  "El tipo no está en la lista que suma.": "The type is not on the list that scores.",
  "No menciona fase III, aprobación ni un regulador.": "It does not mention phase III, approval or a regulator.",
  "No suma: ya sumó el hito regulatorio.": "It does not score: the regulatory milestone already did.",
  "No menciona fase II ni un ensayo.": "It does not mention phase II or a trial.",
  "Tiene área terapéutica.": "It has a therapeutic area.",
  "Sin área terapéutica.": "No therapeutic area.",
  "La tecnología está identificada aparte del título.": "The technology is identified separately from the title.",
  "La tecnología no está identificada aparte del título.": "The technology is not identified separately from the title.",
  "Cambio de estado": "Status change",
  "Señal capturada": "Signal captured",
  "Señal editada": "Signal edited",
  "Tipo de enlace inválido.": "Invalid link type.",
  "Cambio de estado de una señal": "Signal status change",
  "Cambio de estado de varias señales": "Status change of several signals",
  "Descarga de señales capturadas": "Captured signals download",
};

const HORIZON = { inminente: "imminent", transicional: "transitional", emergente: "emerging" };
const STATUS = { nuevo: "new", revisado: "reviewed", "a seguir": "to follow", descartado: "discarded", "-": "-" };
const FIELD = {
  "título": "title",
  resumen: "summary",
  "tecnología": "technology",
  tipo: "type",
  horizonte: "horizon",
  fase: "phase",
  "área terapéutica": "therapeutic area",
  "fecha de publicación": "publication date",
  enlace: "link",
};

export const patterns = [
  { re: /^Horizonte (inminente|transicional|emergente)\.$/, en: (m) => `Horizon: ${HORIZON[m[1]]}.` },
  { re: /^El tipo «(.+)» está en la lista que suma\.$/, en: (m, ts) => `The type «${ts(m[1])}» is on the list that scores.` },
  { re: /^Menciona «(.+)»\.$/, en: "It mentions «$1»." },
  { re: /^El resumen tiene (\d+) caracteres \(mínimo (\d+)\)\.$/, en: "The summary has $1 characters (minimum $2)." },
  {
    re: /^(nuevo|revisado|a seguir|descartado|-) → (nuevo|revisado|a seguir|descartado|-)(?: · Motivo: ([\s\S]+))?$/,
    en: (m) => `${STATUS[m[1]]} → ${STATUS[m[2]]}${m[3] ? ` · Reason: ${m[3]}` : ""}`,
  },
  {
    re: /^Cambió: (.+)$/,
    en: (m) => `Changed: ${m[1].split(", ").map((name) => FIELD[name] || name).join(", ")}`,
  },
  { re: /^La fecha «(desde|hasta)» debe tener el formato AAAA-MM-DD\.$/, en: (m) => `The «${m[1] === "desde" ? "from" : "to"}» date must use the format YYYY-MM-DD.` },
  { re: /^El campo «(.+)» admite hasta (\d+) caracteres\.$/, en: "The field «$1» allows up to $2 characters." },
];
