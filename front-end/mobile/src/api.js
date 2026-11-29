// Comunicación con el backend. La URL del servidor se puede cambiar desde Ajustes en la app.
const KEY = "rodi_api_url";
const DEFAULT_URL = import.meta.env.VITE_API_URL || "http://localhost:8000";

export function getApiUrl() {
  try {
    return localStorage.getItem(KEY) || DEFAULT_URL;
  } catch {
    return DEFAULT_URL;
  }
}

export function setApiUrl(url) {
  try {
    localStorage.setItem(KEY, url.replace(/\/+$/, ""));
  } catch {
    /* sin almacenamiento: se usa la URL por defecto */
  }
}

async function request(path, options = {}) {
  const res = await fetch(getApiUrl() + path, options);
  if (!res.ok) {
    let detail = res.statusText;
    try {
      detail = (await res.json()).detail || detail;
    } catch {
      /* respuesta sin JSON */
    }
    throw new Error(`Error ${res.status}: ${detail}`);
  }
  return res.json();
}

// Reduce la foto antes de subirla (más rápido por Wi-Fi). Si falla, se sube la original.
async function shrink(file, maxSide = 2000) {
  if (!file || !file.type.startsWith("image/")) return file;
  try {
    const bmp = await createImageBitmap(file);
    const scale = Math.min(1, maxSide / Math.max(bmp.width, bmp.height));
    const canvas = document.createElement("canvas");
    canvas.width = Math.round(bmp.width * scale);
    canvas.height = Math.round(bmp.height * scale);
    canvas.getContext("2d").drawImage(bmp, 0, 0, canvas.width, canvas.height);
    const blob = await new Promise((ok) => canvas.toBlob(ok, "image/jpeg", 0.9));
    return blob ? new File([blob], file.name.replace(/\.\w+$/, "") + ".jpg", { type: "image/jpeg" }) : file;
  } catch {
    return file;
  }
}

export const api = {
  ping: () => request("/api/status"),
  status: () => request("/api/status"),
  createInspection: (plate) =>
    request("/api/inspections", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ plate }),
    }),
  inspection: (id) => request(`/api/inspections/${id}`),
  // Sube una foto de la rueda; el backend la analiza con IA y devuelve la inspección actualizada
  uploadTyrePhoto: async (id, position, kind, file, lidar = null) => {
    const form = new FormData();
    form.append(kind, await shrink(file));
    if (lidar) form.append("lidar", JSON.stringify(lidar)); // medida del LiDAR de la misma toma
    return request(`/api/inspections/${id}/tyres/${position}`, { method: "POST", body: form });
  },
  // Foto de la medida: axle = "all" (las 4 ruedas) o "rear" (solo traseras, si llevan otra medida)
  uploadSize: async (id, axle, file) => {
    const form = new FormData();
    form.append("photo", await shrink(file));
    return request(`/api/inspections/${id}/size/${axle}`, { method: "POST", body: form });
  },
  // Lee la matrícula de una foto (para no tener que escribirla)
  readPlate: async (file) => {
    const form = new FormData();
    form.append("photo", await shrink(file, 1600));
    return request("/api/read-plate", { method: "POST", body: form });
  },
  // Fecha DOT escrita por el mecánico (4 cifras) si la IA no la ha leído
  setDot: (id, axle, dot) =>
    request(`/api/inspections/${id}/size/${axle}/dot`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ dot }),
    }),
  reanalyzeSize: (id, axle) => request(`/api/inspections/${id}/size/${axle}/analyze`, { method: "POST" }),
  reanalyzeTread: (id, position) => request(`/api/inspections/${id}/tyres/${position}/analyze-tread`, { method: "POST" }),
  deleteSize: (id, axle) => request(`/api/inspections/${id}/size/${axle}`, { method: "DELETE" }),
  uploadVideo: (id, video) => {
    const form = new FormData();
    form.append("video", video);
    return request(`/api/inspections/${id}/video`, { method: "POST", body: form });
  },
  complete: (id) => request(`/api/inspections/${id}/complete`, { method: "POST" }),
  // N5: relanzar el análisis del vídeo y confirmar/descartar un daño (confirmed | dismissed | review)
  reanalyzeVideo: (id) => request(`/api/inspections/${id}/video/analyze`, { method: "POST" }),
  reviewDamage: (id, damageId, status) =>
    request(`/api/inspections/${id}/damages/${damageId}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ status }),
    }),
  report: (id) => request(`/api/inspections/${id}/report`),
  qrUrl: (id) => `${getApiUrl()}/api/inspections/${id}/qr.svg`,
  vehicles: (q = "") => request(`/api/vehicles?q=${encodeURIComponent(q)}`),
  vehicle: (plate) => request(`/api/vehicles/${encodeURIComponent(plate)}`),
  // remote=false: solo nuestra base de datos (no gasta créditos de la API de matrículas)
  lookup: (plate, remote) => request(`/api/lookup/${encodeURIComponent(plate)}?remote=${remote ? "true" : "false"}`),
};
