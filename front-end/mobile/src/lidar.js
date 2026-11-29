// Medida de la banda con el LiDAR del iPhone (plugin nativo TreadScan, ios/App/App/TreadScan.swift).
import { Capacitor, registerPlugin } from "@capacitor/core";

const TreadScan = registerPlugin("TreadScan");
let cached = null;

/** ¿El dispositivo tiene LiDAR? (solo app nativa en iPhone/iPad Pro) */
export async function lidarAvailable() {
  if (cached !== null) return cached;
  if (!Capacitor.isNativePlatform()) return (cached = false);
  try {
    cached = !!(await TreadScan.isAvailable()).available;
    console.log("[lidar] disponible:", cached);
  } catch (e) {
    console.warn("[lidar] el plugin TreadScan no responde:", e?.message || e);
    cached = false;
  }
  return cached;
}

/** Abre la cámara AR, mide y devuelve { file, lidar } (lidar sin la imagen) o null si se cancela. */
export async function scanTread() {
  let r;
  try {
    r = await TreadScan.scan();
  } catch (e) {
    if (String(e?.message || e).includes("Cancelado")) return null;
    throw e;
  }
  const { image, ...lidar } = r;
  const bytes = Uint8Array.from(atob(image), (c) => c.charCodeAt(0));
  const file = new File([bytes], "tread_lidar.jpg", { type: "image/jpeg" });
  return { file, lidar };
}
