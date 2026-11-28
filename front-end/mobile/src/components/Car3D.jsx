import { useEffect, useRef } from "react";
import { createCarViewer } from "@shared/car3d.js";
import { getApiUrl } from "../api";

// Los modelos se copian a public/models al compilar (npm run sync-models)
const MODEL_BASE = `${import.meta.env.BASE_URL}models/`;

/**
 * Coche 3D holográfico. Envuelve shared/car3d.js para React.
 * wheels: { front_left: { status, label }, ... }  ·  status: ok|plan|change|illegal|done|pending
 */
export default function Car3D({
  body = "hatchback-sports",
  model3d = null, // modelo real del coche (Sketchfab): { url, credit }
  color = null,
  wheels = null,
  scanning = false,
  sizeLabel = null,
  damages = null,
  hud = null,
  autoRotate = true,
  rotateSpeed = 1.1,
  onWheelClick = null,
  height = 240,
}) {
  const box = useRef(null);
  const viewer = useRef(null);
  const click = useRef(onWheelClick);
  useEffect(() => {
    click.current = onWheelClick;
  }, [onWheelClick]);

  useEffect(() => {
    viewer.current = createCarViewer(box.current, {
      modelBase: MODEL_BASE,
      body,
      modelUrl: model3d?.url ? getApiUrl() + model3d.url : null,
      credit: model3d?.credit,
      hud,
      onWheelClick: (pos) => click.current && click.current(pos),
    });
    return () => viewer.current.dispose();
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  const url = model3d?.url ? getApiUrl() + model3d.url : null;
  const credit = model3d?.credit || null;
  useEffect(() => void viewer.current?.setModel({ body, url, credit }), [body, url, credit]);
  useEffect(() => viewer.current?.setColor(color), [color]);
  const wheelsKey = JSON.stringify(wheels || {});
  useEffect(() => viewer.current?.setWheels(JSON.parse(wheelsKey)), [wheelsKey]);
  useEffect(() => viewer.current?.setScanning(scanning), [scanning]);
  useEffect(() => viewer.current?.setSizeLabel(sizeLabel), [sizeLabel]);
  const damagesKey = JSON.stringify(damages || []);
  useEffect(() => viewer.current?.setDamages(JSON.parse(damagesKey)), [damagesKey]);
  useEffect(() => viewer.current?.setHud(hud), [hud]);
  useEffect(() => viewer.current?.setAutoRotate(autoRotate, rotateSpeed), [autoRotate, rotateSpeed]);

  return <div className="car3d-wrap" style={{ height }} ref={box} />;
}
