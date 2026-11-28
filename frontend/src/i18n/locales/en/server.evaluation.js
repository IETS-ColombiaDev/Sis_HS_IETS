// Textos que escribe el servidor al resolver o reabrir observaciones de revisión
// (backend/app/evaluation_service.py y routers/evaluation.py).

export default {
  "La observación ya estaba resuelta.": "The comment was already resolved.",
  "La observación ya está abierta.": "The comment is already open.",
  "El documento ya fue publicado; sus observaciones quedaron cerradas.":
    "The document has already been published; its comments are closed.",
  "Observación no encontrada": "Comment not found",
  "Sin declaración de conflicto de interés no se habilitan las observaciones.":
    "Comments are not available without a conflict of interest declaration.",
  "Se requiere permiso de informe o de revisión para reabrir una observación.":
    "Report or review permission is required to reopen a comment.",

  // Portal del revisor (7.22.0)
  "Usted declinó esta revisión.": "You declined this review.",
  "Usted ya entregó su revisión; no puede declinarla.": "You have already submitted your review; you cannot decline it.",
  "El revisor ya declinó la invitación; no hace falta revocarla.": "The reviewer already declined the invitation; there is no need to revoke it.",
  "El equipo ya respondió esta observación; no se puede cambiar.": "The team has already answered this comment; it cannot be changed.",
  "La sección indicada no existe en este documento.": "The section indicated does not exist in this document.",
};

export const patterns = [
  {
    re: /^El comentario supera el máximo de (\d+) caracteres\.$/,
    en: "The comment exceeds the maximum of $1 characters.",
  },
  {
    re: /^Llegó al máximo de (\d+) observaciones para esta revisión\.$/,
    en: "You have reached the maximum of $1 comments for this review.",
  },
  { re: /^La nota supera el máximo de (\d+) caracteres\.$/, en: "The note exceeds the maximum of $1 characters." },
  {
    re: /^El detalle del conflicto supera el máximo de (\d+) caracteres\.$/,
    en: "The conflict details exceed the maximum of $1 characters.",
  },
];
