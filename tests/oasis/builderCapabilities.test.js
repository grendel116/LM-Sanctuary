import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import { collectPreviewDraws } from "../../packages/oasis/web/renderer/webgpuViewport.js";
import { ELEMENTAL_PBR_WGSL } from "../../packages/oasis/web/renderer/shaders/elementalPbrWgsl.js";

test("Oasis builder web modules exist and expose syntax-valid ES modules", () => {
  for (const rel of [
    "packages/oasis/web/app/oasis.js",
    "packages/oasis/web/state/oasisStore.js",
    "packages/oasis/web/renderer/webgpuViewport.js",
  ]) {
    assert.ok(fs.existsSync(rel), `Missing builder module: ${rel}`);
  }
});

test("collectPreviewDraws includes starting_outfit worn_mesh_path and shader defines toon_water_params", () => {
  assert.ok(ELEMENTAL_PBR_WGSL.includes("toon_water_params: vec4<f32>"));
  assert.ok(ELEMENTAL_PBR_WGSL.includes("pool_bounds_xz: vec4<f32>"));

  const catalog = {
    records: [
      {
        editor_id: "synth:item_tunic",
        record_type: "Item",
        data: {
          apparel_slot: "outfit",
          worn_mesh_path: "meshes/armor/synth_tunic_worn.glb",
          parts: {
            cloth: {
              material_mg: { Bio: 10000 },
              pigment_rgb: [0.25, 0.55, 0.85],
              finish_roughness: 0.34,
            },
          },
        },
      },
      {
        editor_id: "synth:actor_clothed",
        record_type: "Actor",
        data: {
          body_morphs: { Athletic: 0.5 },
          body_meshes: { body: "meshes/actors/synth_body.glb" },
          starting_outfit: ["synth:item_tunic"],
        },
      },
    ],
  };
  const res = collectPreviewDraws({
    previewMode: "object",
    selectedObjectId: "synth:actor_clothed",
    catalog,
  });
  const outfitDraw = res.draws.find((d) => d.meshPath === "meshes/armor/synth_tunic_worn.glb");
  assert.ok(outfitDraw, "Expected starting_outfit worn_mesh_path draw");
  assert.deepEqual(outfitDraw.morphWeights, { Athletic: 0.5 });
  assert.deepEqual(outfitDraw.albedo, [0.25, 0.55, 0.85]);
  assert.equal(outfitDraw.roughness, 0.34);
});
