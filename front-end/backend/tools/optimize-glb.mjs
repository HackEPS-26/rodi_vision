// Optimiza un GLB de Sketchfab para el visor holográfico:
//   - quita texturas y coordenadas UV (el holograma no las usa)
//   - une vértices y simplifica la malla hasta ~N triángulos (meshoptimizer)
//   - conserva los nombres de los nodos (se usan para encontrar las ruedas)
//
// Uso: node optimize-glb.mjs entrada.glb salida.glb [triángulos=80000]
// Imprime JSON: {"before": n, "after": n}
import { NodeIO } from "@gltf-transform/core";
import { ALL_EXTENSIONS } from "@gltf-transform/extensions";
import { dedup, prune, simplify, weld } from "@gltf-transform/functions";
import { MeshoptSimplifier } from "meshoptimizer";

const [, , input, output, targetArg = "80000"] = process.argv;
if (!input || !output) {
  console.error("Uso: node optimize-glb.mjs entrada.glb salida.glb [triángulos]");
  process.exit(2);
}

await MeshoptSimplifier.ready;
const io = new NodeIO().registerExtensions(ALL_EXTENSIONS);
const doc = await io.read(input);
const root = doc.getRoot();

const triangles = () =>
  root
    .listMeshes()
    .flatMap((m) => m.listPrimitives())
    .reduce((n, p) => {
      const idx = p.getIndices();
      const pos = p.getAttribute("POSITION");
      return n + (idx ? idx.getCount() : pos ? pos.getCount() : 0) / 3;
    }, 0);

const before = triangles();

// Fuera texturas y atributos que solo sirven para texturas o color
for (const t of root.listTextures()) t.dispose();
for (const mesh of root.listMeshes()) {
  for (const prim of mesh.listPrimitives()) {
    for (const sem of prim.listSemantics()) {
      if (sem.startsWith("TEXCOORD_") || sem.startsWith("COLOR_") || sem === "TANGENT") prim.setAttribute(sem, null);
    }
  }
}

const ratio = Math.min(1, Number(targetArg) / Math.max(before, 1));
const steps = [dedup(), weld()];
if (ratio < 1) steps.push(simplify({ simplifier: MeshoptSimplifier, ratio, error: 0.02 }));
steps.push(prune());
await doc.transform(...steps);

await io.write(output, doc);
console.log(JSON.stringify({ before: Math.round(before), after: Math.round(triangles()) }));
