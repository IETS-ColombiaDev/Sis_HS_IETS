// Textos que escribe el servidor sobre la historia de las cuentas
// (backend/app/routers/users.py).

export default {
  "Cambio de perfil": "Profile change",
  "Cuenta desactivada": "Account deactivated",
  "Cuenta activada": "Account activated",
  "Cambio de nombre": "Name change",
  "Sesiones cerradas por un administrador": "Sessions closed by an administrator",
  "Contraseña restablecida por un administrador": "Password reset by an administrator",
  "La persona cambió su contraseña": "The person changed their password",
  "Cambio de perfil de una cuenta": "Account profile change",
  "Cambio de nombre de una cuenta": "Account name change",
  "Descarga del listado de cuentas": "Account list download",
  "Para cerrar su propia sesión use «Cerrar sesión» en el menú.": "To close your own session use «Sign out» in the menu.",
};

export const patterns = [
  { re: /^Perfil inicial: (.+)$/, en: (m, ts) => `Initial profile: ${ts(m[1])}` },
  { re: /^Motivo: ([\s\S]+)$/, en: "Reason: $1" },
  {
    re: /^(Superadministrador|Evaluador técnico|Evaluador clínico|Tomador de decisiones|Revisor por pares) → (Superadministrador|Evaluador técnico|Evaluador clínico|Tomador de decisiones|Revisor por pares)(?: · Motivo: ([\s\S]+))?$/,
    en: (m, ts) => `${ts(m[1])} → ${ts(m[2])}${m[3] ? ` · Reason: ${m[3]}` : ""}`,
  },
];
