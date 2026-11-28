// Respuesta al tacto y pantalla encendida: en el taller hay ruido y se trabaja sin mirar el móvil todo el rato.
import { Haptics, ImpactStyle, NotificationType } from "@capacitor/haptics";

/** kind: "tap" (toque), "ok" (algo terminó bien), "error" */
export async function buzz(kind = "tap") {
  try {
    if (kind === "ok") await Haptics.notification({ type: NotificationType.Success });
    else if (kind === "error") await Haptics.notification({ type: NotificationType.Error });
    else await Haptics.impact({ style: ImpactStyle.Medium });
  } catch {
    try {
      navigator.vibrate?.(kind === "error" ? [80, 60, 80] : 40);
    } catch {
      /* sin vibración */
    }
  }
}

let lock = null;
/** Mantener la pantalla encendida mientras se rodea el coche */
export async function keepAwake(on) {
  try {
    if (on && !lock && "wakeLock" in navigator) {
      lock = await navigator.wakeLock.request("screen");
      lock.addEventListener("release", () => (lock = null));
    } else if (!on && lock) {
      await lock.release();
      lock = null;
    }
  } catch {
    /* el navegador no lo permite: no pasa nada */
  }
}

// Inspección en curso: si la app se cierra a mitad, se puede continuar
const KEY = "rodi_current_inspection";
export function rememberInspection(insp) {
  try {
    if (insp) localStorage.setItem(KEY, JSON.stringify({ id: insp.id, plate: insp.plate, at: Date.now() }));
    else localStorage.removeItem(KEY);
  } catch {
    /* sin almacenamiento */
  }
}
export function rememberedInspection() {
  try {
    const v = JSON.parse(localStorage.getItem(KEY) || "null");
    return v && Date.now() - v.at < 12 * 3600 * 1000 ? v : null; // solo del mismo día
  } catch {
    return null;
  }
}
