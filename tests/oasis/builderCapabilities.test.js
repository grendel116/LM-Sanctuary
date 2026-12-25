import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import {
  collectPreviewDraws,
  computeAttachmentSubRigPalette,
  computeCellCeilingCutaway,
  computeHiddenBodySlots,
  resolveActorPartSpec,
  resolveActorSkinPaths,
  resolveActorVisualScale,
  resolveDrawInstanceVisuals,
  resolveSlotUsesSkinPigment,
  resolveSocketWorldMat,
} from "../../packages/oasis/web/renderer/webgpuViewport.js";
import { pickRenderedDraw } from "../../packages/oasis/web/renderer/gizmoMath.js";
import { renderObjectPreviewDrawer } from "../../packages/oasis/web/panels/objectPreviewDrawer.js";
import { starterTemplateFor, syncCkModalDialog } from "../../packages/oasis/web/panels/ckModalDialogs.js";
import {
  isolateObjectForForge,
  oasisStore,
  setActorPreviewPatch,
} from "../../packages/oasis/web/state/oasisStore.js";
import {
  clearAssetCaches,
  fetchGlbMesh,
  parseGlb,
  remapGlbSkinToSkeleton,
} from "../../packages/oasis/web/renderer/glbLoader.js";
import {
  ELEMENTAL_PBR_WGSL,
  SHADOW_DEPTH_WGSL,
  POST_TONEMAP_WGSL,
} from "../../packages/oasis/web/renderer/shaders/elementalPbrWgsl.js";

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
  assert.ok(ELEMENTAL_PBR_WGSL.includes(".a < 0.5") && ELEMENTAL_PBR_WGSL.includes("discard;"));
  assert.ok(
    ELEMENTAL_PBR_WGSL.includes("inst.skin_meta.z < 0.5 && mineral_r > 0.55"),
    "procedural stone tile grid must not stamp over textured stone floors"
  );
  assert.ok(
    ELEMENTAL_PBR_WGSL.includes("if (tex_pbr.a > 0.5)"),
    "fallback neutral PBR texture must not overwrite matte stone roughness"
  );
  assert.ok(
    ELEMENTAL_PBR_WGSL.includes("inst.skin_meta.z < 0.5 && inst.skin_meta.x > 0.5 && inst.skin_meta.x < 2.5") &&
      ELEMENTAL_PBR_WGSL.includes("albedo = pow(max(albedo, vec3<f32>(0.0)), vec3<f32>(2.2));"),
    "untextured actor skin/hair pigment must linearize cleanly"
  );
  assert.ok(
    POST_TONEMAP_WGSL.includes("agx_tonemap(exposed)") &&
      !POST_TONEMAP_WGSL.includes("pow(mapped, vec3<f32>(1.0 / 2.2))"),
    "POST_TONEMAP_WGSL must not double-gamma agx_tonemap sRGB output"
  );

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
              diffuse_map: "textures/armor/synth_tunic_d.png",
            },
          },
        },
      },
      {
        editor_id: "synth:actor_clothed",
        record_type: "Actor",
        data: {
          body_morphs: { Muscular: 0.5 },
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
  assert.equal(outfitDraw.isApparel, true);
  assert.equal(outfitDraw.skinPaths?.albedo, "textures/armor/synth_tunic_d.png");
  assert.deepEqual(outfitDraw.morphWeights, { Muscular: 0.5 });
  assert.deepEqual(outfitDraw.albedo, [0.25, 0.55, 0.85]);
  assert.equal(outfitDraw.roughness, 0.34);
});

test("remapGlbSkinToSkeleton remaps scrambled GLB joint indices by name and normalizes weights", () => {
  const skeletonDef = {
    bones: [
      { name: "Root", parent: null, rest_pos: [0, 0, 0] },
      { name: "Pelvis", parent: "Root", rest_pos: [0, 0.935, 0] },
      { name: "Head", parent: "Pelvis", rest_pos: [0, 0.671, 0.042] },
      { name: "UpperArm.R", parent: "Pelvis", rest_pos: [-0.193, 0.51, 0.012] },
      { name: "WingMid.R", parent: "Pelvis", rest_pos: [-0.44, 0.545, -0.22] },
    ],
  };
  const idMat = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1];
  const parsed = {
    vertexCount: 2,
    positions: new Float32Array([0, 1.6, 0, -0.2, 1.44, 0]),
    normals: new Float32Array([0, 0, 1, 0, 0, 1]),
    tangents: new Float32Array([1, 0, 0, 1, 1, 0, 0, 1]),
    uvs: new Float32Array([0, 0, 1, 0]),
    joints: new Uint16Array([
      2, 0, 0, 0, // Head (index 2 in scrambled list)
      3, 1, 0, 0, // UpperArm.R + WeaponHand.R (ancestor Pelvis)
    ]),
    weights: new Float32Array([
      1.0, 0, 0, 0,
      0.6, 0.2, 0, 0, // unnormalized sum 0.8 -> normalized to 0.75 / 0.25
    ]),
    indices: new Uint32Array([0, 1, 0]),
    morphTargets: [],
    skinJoints: [
      { name: "WingMid.R", ancestorNames: ["Pelvis"], restWorldMatrix: idMat, inverseBindMatrix: idMat },
      { name: "WeaponHand.R", ancestorNames: ["Pelvis"], restWorldMatrix: idMat, inverseBindMatrix: idMat },
      { name: "Head", ancestorNames: ["Pelvis"], restWorldMatrix: idMat, inverseBindMatrix: idMat },
      { name: "UpperArm.R", ancestorNames: ["Pelvis"], restWorldMatrix: idMat, inverseBindMatrix: idMat },
    ],
    skinRemapped: false,
  };
  const out = remapGlbSkinToSkeleton(parsed, skeletonDef);
  assert.equal(out.skinRemapped, true);
  assert.equal(out.joints[0], 2); // Head
  assert.equal(out.joints[4], 3); // UpperArm.R
  assert.equal(out.joints[5], 1); // WeaponHand.R ancestor -> Pelvis (1)
  assert.ok(Math.abs(out.weights[4] - 0.75) < 1e-5);
  assert.ok(Math.abs(out.weights[5] - 0.25) < 1e-5);
});

test("fetchGlbMesh negative-caches 404 GLBs and clearAssetCaches resets it", async () => {
  clearAssetCaches();
  const prevFetch = globalThis.fetch;
  let calls = 0;
  globalThis.fetch = async () => {
    calls += 1;
    return { ok: false, status: 404 };
  };
  try {
    assert.equal(await fetchGlbMesh("meshes/missing_synth.glb"), null);
    assert.equal(await fetchGlbMesh("meshes/missing_synth.glb"), null);
    assert.equal(calls, 1, "expected 404 GLB to be negative-cached without 60fps retry storm");
    clearAssetCaches();
    assert.equal(await fetchGlbMesh("meshes/missing_synth.glb"), null);
    assert.equal(calls, 2, "expected clearAssetCaches to allow retry after reload");
  } finally {
    globalThis.fetch = prevFetch;
    clearAssetCaches();
  }
});

test("morphSkeletonDef shifts rest_pos pivots cleanly and caches per morph signature", async () => {
  const { morphSkeletonDef, evaluateAnimationPalette } = await import(
    "../../packages/oasis/web/renderer/webgpuViewport.js"
  );
  const skel = {
    bones: [
      { name: "Root", parent: null, rest_pos: [0, 0, 0] },
      { name: "Chest", parent: "Root", rest_pos: [0, 1.3, 0] },
      { name: "UpperArm.L", parent: "Chest", rest_pos: [0.19, 0.14, 0] },
      { name: "Forearm.L", parent: "UpperArm.L", rest_pos: [0.27, 0, 0] },
    ],
    morph_bone_deltas: {
      female: {
        "UpperArm.L": [-0.06, 0, 0],
        "Forearm.L": [-0.02, 0, 0],
      },
    },
  };
  assert.equal(morphSkeletonDef(skel, {}), skel);
  const m1 = morphSkeletonDef(skel, { female: 1.0 });
  const m2 = morphSkeletonDef(skel, { female: 1.0 });
  assert.equal(m1, m2, "expected cached morphed skeleton reference");
  assert.ok(Math.abs(m1.bones[2].rest_pos[0] - 0.13) < 1e-6);
  assert.ok(Math.abs(m1.bones[3].rest_pos[0] - 0.25) < 1e-6);
  const ev = evaluateAnimationPalette(m1, {}, 0);
  // Rest palette must be identity for every bone
  for (let bi = 0; bi < 4; bi++) {
    assert.ok(Math.abs(ev.paletteFloats[bi * 16 + 0] - 1.0) < 1e-5);
    assert.ok(Math.abs(ev.paletteFloats[bi * 16 + 12]) < 1e-5);
  }
});

test("Phase 1 isolated Actor, Apparel Item, and Animation previews honor height_m, slot masking, mannequin drape, and skeletonDef", () => {
  const synthSkel = {
    bones: [
      { name: "Root", parent: null, rest_pos: [0, 0, 0] },
      { name: "Pelvis", parent: "Root", rest_pos: [0, 0.95, 0] },
    ],
  };
  const catalog = {
    skeleton: synthSkel,
    records: [
      {
        editor_id: "synth:item_wrap",
        record_type: "Item",
        data: {
          item_class: "Armor",
          apparel_slot: "waist_wrap",
          mesh_path: "meshes/props/synth_wrap_folded.glb",
          worn_mesh_path: "meshes/armor/synth_wrap_worn.glb",
          hide_slots: ["pelvis_attachment"],
          parts: {
            cloth: {
              material_mg: { Bio: 50000, Ex: 1000 },
              pigment_rgb: [0.92, 0.90, 0.86],
              finish_roughness: 0.72,
              diffuse_map: "textures/armor/synth_wrap_d.png",
            },
          },
        },
      },
      {
        editor_id: "synth:actor_hero",
        record_type: "Actor",
        data: {
          height_m: 1.803,
          body_morphs: { muscular: 0.25 },
          body_meshes: {
            body: "meshes/actors/humanoid/body_base.glb",
            head: "meshes/actors/humanoid/heads/head_default.glb",
            pelvis_attachment: "meshes/actors/synth/pelvis_att.glb",
          },
          starting_outfit: ["synth:item_wrap"],
        },
      },
      {
        editor_id: "synth:anim_idle",
        record_type: "Animation",
        data: {
          clip_name: "idle_breathe",
          duration_s: 1.0,
          looping: true,
        },
      },
    ],
  };

  // 1. Actor isolated preview: live actorPreview morphs + height_m scaling + pelvis_attachment masked by waist_wrap
  const actorRes = collectPreviewDraws({
    previewMode: "object",
    selectedObjectId: "synth:actor_hero",
    catalog,
    actorPreview: {
      editorId: "synth:actor_hero",
      morphs: { muscular: 1.0, large: 0.5 },
      heightM: 2.0,
      clipId: "__tpose__",
      playing: false,
      timeS: 0,
    },
  });
  assert.ok(!actorRes.draws.some((d) => d.meshPath === "meshes/actors/synth/pelvis_att.glb"), "pelvis_attachment must be hidden by waist_wrap");
  const bodyDraw = actorRes.draws.find((d) => d.meshPath === "meshes/actors/humanoid/body_base.glb");
  assert.ok(bodyDraw);
  assert.equal(bodyDraw.morphWeights?.muscular, 1.0);
  assert.ok(Math.abs(bodyDraw.scale[1] - 2.0 / 1.803) < 1e-3, `expected height_m scale ~1.109, got ${bodyDraw.scale[1]}`);

  // Verify computeHiddenBodySlots hides both canonical pelvis and legacy pelvis_attachment when waist_wrap is worn,
  // and resolveActorPartSpec resolves back/wings and pelvis/pelvis_attachment aliases cleanly
  const byId = new Map(catalog.records.map((r) => [r.editor_id, r]));
  const hiddenMask = computeHiddenBodySlots(catalog.records[1], byId);
  assert.ok(hiddenMask.has("pelvis"), "explicit hide_slots must hide canonical pelvis slot");
  assert.ok(hiddenMask.has("pelvis_attachment"), "explicit hide_slots must hide legacy pelvis_attachment alias");
  assert.ok(hiddenMask.has("genital"), "explicit hide_slots must hide genital alias");
  const unmaskedWrapById = new Map(byId);
  unmaskedWrapById.set("synth:item_wrap", {
    ...byId.get("synth:item_wrap"),
    data: { ...byId.get("synth:item_wrap").data, hide_slots: [] },
  });
  const wrapHidden = computeHiddenBodySlots(catalog.records[1], unmaskedWrapById);
  assert.ok(!wrapHidden.has("pelvis"), "waist_wrap without explicit hide_slots must keep pelvis visible");
  assert.ok(!wrapHidden.has("pelvis_attachment"), "waist_wrap without explicit hide_slots must keep pelvis_attachment visible");
  const aliasParts = {
    back: { pigment_rgb: [0.9, 0.8, 0.7] },
    pelvis: { pigment_rgb: [0.85, 0.7, 0.6] },
  };
  assert.deepEqual(resolveActorPartSpec(aliasParts, "wings")?.pigment_rgb, [0.9, 0.8, 0.7]);
  assert.deepEqual(resolveActorPartSpec(aliasParts, "pelvis_attachment")?.pigment_rgb, [0.85, 0.7, 0.6]);

  // 2. Item apparel isolated preview: defaults to worn_mesh_path on mannequin with isApparel=true, metallic=0, thinFilm>0
  const itemWornRes = collectPreviewDraws({
    previewMode: "object",
    selectedObjectId: "synth:item_wrap",
    catalog,
    itemPreview: { editorId: "synth:item_wrap", showMannequin: true, female: true, viewMode: "worn" },
  });
  assert.ok(itemWornRes.draws.some((d) => d.meshPath === "meshes/actors/humanoid/body_base.glb"), "expected mannequin body");
  const wornDraw = itemWornRes.draws.find((d) => d.meshPath === "meshes/armor/synth_wrap_worn.glb");
  assert.ok(wornDraw, "expected worn_mesh_path draw");
  assert.equal(wornDraw.isApparel, true);
  assert.equal(wornDraw.metallic, 0.0, "cloth Armor must not be forced to 0.8 chrome");
  assert.ok(wornDraw.thinFilm > 0.5, "Ex material should set thinFilm");
  assert.deepEqual(wornDraw.morphWeights, { female: 1.0 });

  // 2b. Switching to world pickup view renders mesh_path without mannequin
  const itemWorldRes = collectPreviewDraws({
    previewMode: "object",
    selectedObjectId: "synth:item_wrap",
    catalog,
    itemPreview: { editorId: "synth:item_wrap", showMannequin: true, female: false, viewMode: "world" },
  });
  assert.ok(itemWorldRes.draws.some((d) => d.meshPath === "meshes/props/synth_wrap_folded.glb"));
  assert.ok(!itemWorldRes.draws.some((d) => d.meshPath === "meshes/actors/humanoid/body_base.glb"));

  // 3. Animation isolated preview passes skeletonDef onto starting_outfit draws and masks hidden slots
  const animRes = collectPreviewDraws({
    previewMode: "object",
    selectedObjectId: "synth:anim_idle",
    catalog,
    animEditor: { editorId: "synth:anim_idle", previewActor: "synth:actor_hero", tracks: { Pelvis: [{ time_s: 0, rot_deg: [0, 0, 0] }] } },
  });
  const animOutfitDraw = animRes.draws.find((d) => d.meshPath === "meshes/armor/synth_wrap_worn.glb");
  assert.ok(animOutfitDraw && animOutfitDraw.skeletonDef, "expected skeletonDef on Animation preview starting_outfit");
  assert.ok(!animRes.draws.some((d) => d.meshPath === "meshes/actors/synth/pelvis_att.glb"));
});

test("resolveEffectiveMorphWeights and evaluateMorphedGlb blend gender-conditioned macros with legacy fallback", async () => {
  const { resolveEffectiveMorphWeights, evaluateMorphedGlb } = await import(
    "../../packages/oasis/web/renderer/glbLoader.js"
  );
  const parsed = {
    vertexCount: 3,
    positions: new Float32Array([0, 0, 0, 1, 0, 0, 0, 0, -1]),
    normals: new Float32Array([0, 1, 0, 0, 1, 0, 0, 1, 0]),
    indices: new Uint16Array([0, 1, 2]),
    morphTargets: [
      { name: "female", posDeltas: new Float32Array([0, 1, 0, 0, 1, 0, 0, 1, 0]), normDeltas: null },
      { name: "muscular", posDeltas: new Float32Array([2, 0, 0, 2, 0, 0, 2, 0, 0]), normDeltas: null },
      { name: "female_muscular", posDeltas: new Float32Array([0, 0, 4, 0, 0, 4, 0, 0, 4]), normDeltas: null },
    ],
  };

  // Male (female=0, muscular=1)
  const em = resolveEffectiveMorphWeights(parsed.morphTargets, { muscular: 1.0 });
  assert.equal(em.muscular, 1.0);
  assert.equal(em.female_muscular, 0.0);

  // Female (female=1, muscular=1) -> +1.0 Y (female) + 4.0 Z (female_muscular), 0.0 X
  const vf = evaluateMorphedGlb(parsed, { female: 1.0, muscular: 1.0 });
  assert.ok(Math.abs(vf.positions[0]) < 1e-5);
  assert.ok(Math.abs(vf.positions[1] - 1.0) < 1e-5);
  assert.ok(Math.abs(vf.positions[2] - 4.0) < 1e-5);

  // 50/50 blend (female=0.5, muscular=1.0) -> +1.0 X, +0.5 Y, +2.0 Z
  const vmid = evaluateMorphedGlb(parsed, { female: 0.5, muscular: 1.0 });
  assert.ok(Math.abs(vmid.positions[0] - 1.0) < 1e-5);
  assert.ok(Math.abs(vmid.positions[1] - 0.5) < 1e-5);
  assert.ok(Math.abs(vmid.positions[2] - 2.0) < 1e-5);

  // Legacy fallback without female_muscular
  const legacyParsed = { ...parsed, morphTargets: parsed.morphTargets.slice(0, 2) };
  const vl = evaluateMorphedGlb(legacyParsed, { female: 1.0, muscular: 1.0 });
  assert.ok(Math.abs(vl.positions[0] - 2.0) < 1e-5);
  assert.ok(Math.abs(vl.positions[1] - 1.0) < 1e-5);
});

test("webgpuViewport end-to-end Cell, Actor, Apparel, Animation draw paths and mountWebGpuViewport frame tick have zero undefined identifiers", async () => {
  const {
    collectPreviewDraws,
    mountWebGpuViewport,
    resolveActorEffectiveMorphs,
    resolveActorPartSpec,
  } = await import("../../packages/oasis/web/renderer/webgpuViewport.js");

  const skeleton = {
    bones: [
      { name: "Root", parent: null, rest_pos: [0, 0, 0] },
      { name: "Pelvis", parent: "Root", rest_pos: [0, 0.95, 0] },
      { name: "Chest", parent: "Pelvis", rest_pos: [0, 0.42, 0] },
      { name: "Head", parent: "Chest", rest_pos: [0, 0.30, 0] },
    ],
    morph_bone_deltas: { female: { Pelvis: [0, -0.02, 0] } },
  };
  const actorRec = {
    editor_id: "synth:actor_visitor",
    record_type: "Actor",
    data: {
      sex: "male",
      height_m: 1.803,
      body_morphs: { muscular: 0.5 },
      body_parts: {
        body: { pigment_rgb: [1.0, 1.0, 1.0], finish_roughness: 0.5, material_mg: { Bio: 50000 } },
        eyes: { pigment_rgb: [0.2, 0.6, 0.95], finish_roughness: 0.05 },
      },
      skin_albedo_path: "textures/actors/synth/skin_d.png",
      body_meshes: {
        body: "meshes/actors/humanoid/body_base.glb",
        head: "meshes/actors/humanoid/heads/head_default.glb",
        eyes: "meshes/actors/humanoid/eyes/eyes_default.glb",
      },
      starting_outfit: [],
      mind: { default_posture: "standing" },
    },
  };
  const cellRec = {
    editor_id: "synth:cell_main",
    record_type: "Cell",
    data: {
      bounds_m: [16, 8, 16],
      placed_refs: [
        { ref_id: "ref_actor_1", base: "synth:actor_visitor", position: [0, 0, 0], rotation_deg: [0, 0, 0], scale: 1.0 },
      ],
    },
  };
  const animRec = {
    editor_id: "synth:anim_idle",
    record_type: "Animation",
    data: {
      clip_name: "idle_breathe",
      duration_s: 1.0,
      looping: true,
      tracks: { Pelvis: [{ time_s: 0, rot_deg: [0, 0, 0] }] },
    },
  };
  const catalog = {
    skeleton,
    records: [cellRec, actorRec, animRec],
    light_placer_rules: [],
  };

  assert.deepEqual(resolveActorEffectiveMorphs(actorRec, { body_morphs: { large: 0.25 } }), {
    muscular: 0.5,
    large: 0.25,
  });
  assert.equal(resolveActorPartSpec(actorRec.data.body_parts, "head")?.finish_roughness, 0.5);

  // 1. Cell preview (exercises evaluateActorPosturePalette with overrideMorphs === null!)
  const cellRes = collectPreviewDraws({
    previewMode: "cell",
    activeCellId: "synth:cell_main",
    catalog,
  });
  const cellBody = cellRes.draws.find((d) => d.meshPath === "meshes/actors/humanoid/body_base.glb");
  const cellHead = cellRes.draws.find((d) => d.meshPath === "meshes/actors/humanoid/heads/head_default.glb");
  assert.ok(cellBody && cellHead, "expected Cell mode body & head draws");
  assert.deepEqual(cellHead.albedo, cellBody.albedo, "Cell head must inherit body pigment_rgb");
  assert.equal(cellHead.roughness, cellBody.roughness, "Cell head must inherit body finish_roughness");

  // 2. Isolated Actor preview WITHOUT actorPreview drawer (exercises overrideMorphs === null)
  const isoActorRes = collectPreviewDraws({
    previewMode: "object",
    selectedObjectId: "synth:actor_visitor",
    catalog,
  });
  const isoBody = isoActorRes.draws.find((d) => d.meshPath === "meshes/actors/humanoid/body_base.glb");
  const isoHead = isoActorRes.draws.find((d) => d.meshPath === "meshes/actors/humanoid/heads/head_default.glb");
  assert.ok(isoBody && isoHead);
  assert.deepEqual(isoHead.albedo, isoBody.albedo, "Isolated Actor head must match body pigment_rgb");
  assert.equal(isoHead.roughness, isoBody.roughness, "Isolated Actor head must match body finish_roughness");

  // 3. Mount mountWebGpuViewport against a mock WebGPU runtime + DOM and tick a frame cleanly
  const makeEl = (tag) => {
    const el = {
      tagName: tag.toUpperCase(),
      className: "",
      style: {},
      children: [],
      textContent: "",
      clientWidth: 640,
      clientHeight: 360,
      width: 640,
      height: 360,
      setAttribute() {},
      addEventListener() {},
      removeEventListener() {},
      getBoundingClientRect: () => ({ left: 0, top: 0, width: 640, height: 360 }),
      append(...nodes) { this.children.push(...nodes); },
      appendChild(n) { this.children.push(n); return n; },
      replaceChildren(...nodes) { this.children = [...nodes]; },
      getContext() {
        return {
          configure() {},
          getCurrentTexture: () => ({ createView: () => ({}) }),
        };
      },
    };
    return el;
  };
  const fakeDoc = { createElement: makeEl };
  const hostEl = makeEl("div");
  const fakePass = {
    setPipeline() {}, setBindGroup() {}, setVertexBuffer() {}, setIndexBuffer() {},
    draw() {}, drawIndexed() {}, end() {},
  };
  const fakeDevice = {
    limits: { maxTextureDimension2D: 4096 },
    lost: new Promise(() => {}),
    createShaderModule: () => ({}),
    createBindGroupLayout: () => ({}),
    createPipelineLayout: () => ({}),
    createRenderPipelineAsync: async () => ({ getBindGroupLayout: () => ({}) }),
    createBuffer: () => ({ destroy() {} }),
    createTexture: () => ({ createView: () => ({}), destroy() {} }),
    createSampler: () => ({}),
    createBindGroup: () => ({}),
    createCommandEncoder: () => ({
      beginRenderPass: () => fakePass,
      finish: () => ({}),
    }),
    queue: { writeBuffer() {}, writeTexture() {}, submit() {} },
    destroy() {},
  };

  const origNav = globalThis.navigator;
  const origDoc = globalThis.document;
  const origRaf = globalThis.requestAnimationFrame;
  const origCaf = globalThis.cancelAnimationFrame;
  const origFetch = globalThis.fetch;
  const origBufUsage = globalThis.GPUBufferUsage;
  const origTexUsage = globalThis.GPUTextureUsage;
  const origShaderStage = globalThis.GPUShaderStage;
  let queuedFrame = null;
  try {
    Object.defineProperty(globalThis, "navigator", {
      configurable: true,
      value: { gpu: { requestAdapter: async () => ({ requestDevice: async () => fakeDevice }), getPreferredCanvasFormat: () => "bgra8unorm" } },
    });
    globalThis.document = fakeDoc;
    globalThis.GPUBufferUsage = { UNIFORM: 64, VERTEX: 32, INDEX: 16, STORAGE: 128, COPY_DST: 8 };
    globalThis.GPUTextureUsage = { TEXTURE_BINDING: 4, RENDER_ATTACHMENT: 16, COPY_DST: 2 };
    globalThis.GPUShaderStage = { VERTEX: 1, FRAGMENT: 2, COMPUTE: 4 };
    globalThis.requestAnimationFrame = (cb) => { queuedFrame = cb; return 1; };
    globalThis.cancelAnimationFrame = () => {};
    globalThis.fetch = async () => ({ ok: false, status: 404, arrayBuffer: async () => new ArrayBuffer(0) });

    let mode = "cell";
    const vp = mountWebGpuViewport(hostEl, {
      getState: () => ({
        catalog,
        previewMode: mode,
        activeCellId: "synth:cell_main",
        selectedObjectId: "synth:actor_visitor",
        gizmoMode: "translate",
        assetRev: 1,
      }),
    });
    assert.equal(vp.isWebGpuActive, true);
    // Allow async GPU init microtasks to complete, then tick both cell & object frames
    for (let i = 0; i < 12; i++) await new Promise((r) => setTimeout(r, 5));
    assert.ok(typeof queuedFrame === "function", "expected render loop RAF callback scheduled");
    queuedFrame();
    mode = "object";
    queuedFrame();
    assert.ok(!hostEl.children[0]?.children?.[1]?.textContent?.includes("WebGPU Error"), `Unexpected WebGPU error in HUD: ${hostEl.children[0]?.children?.[1]?.textContent}`);
    vp.destroy();
  } finally {
    Object.defineProperty(globalThis, "navigator", { configurable: true, value: origNav });
    globalThis.document = origDoc;
    globalThis.requestAnimationFrame = origRaf;
    globalThis.cancelAnimationFrame = origCaf;
    globalThis.fetch = origFetch;
    globalThis.GPUBufferUsage = origBufUsage;
    globalThis.GPUTextureUsage = origTexUsage;
    globalThis.GPUShaderStage = origShaderStage;
  }
});

test("Actor preview sliders accumulate sequentially with preserved DOM nodes and zero eye-texture leak", async () => {
  const actorRec = {
    editor_id: "synth:actor_demo",
    record_type: "Actor",
    data: {
      sex: "female",
      height_m: 1.702,
      body_morphs: { female: 1.0 },
      body_parts: {
        body: { pigment_rgb: [0.92, 0.77, 0.69], finish_roughness: 0.5, material_mg: { Bio: 44000 } },
        eyes: {
          pigment_rgb: [0.68, 0.24, 0.98],
          finish_roughness: 0.05,
          diffuse_map: "textures/actors/synth/eye_violet_d.png",
          emissive_map: "textures/actors/synth/eye_violet_e.png",
        },
        wings: {
          pigment_rgb: [1.0, 0.92, 0.72],
          finish_roughness: 0.26,
          diffuse_map: "textures/actors/synth/wings_d.png",
        },
      },
      body_meshes: {
        body: "meshes/actors/humanoid/body_base.glb",
        head: "meshes/actors/humanoid/heads/head_default.glb",
        eyes: "meshes/actors/humanoid/eyes/eyes_default.glb",
        wings: "meshes/actors/synth/demo_wings.glb",
      },
      starting_outfit: [],
      mind: { default_posture: "idle" },
    },
  };
  const catalog = {
    records: [
      actorRec,
      {
        editor_id: "synth:cell_main",
        record_type: "Cell",
        data: {
          placed_refs: [
            { ref_id: "ref_demo", base: "synth:actor_demo", position: [0, 0, 0], rotation_deg: [0, 0, 0], scale: 1.0 },
          ],
        },
      },
    ],
    skeleton: {
      bones: [{ name: "Root", rest_pos: [0, 0, 0] }, { name: "Pelvis", parent: "Root", rest_pos: [0, 0.95, 0] }],
    },
  };

  // 1. Zero eye-texture leakage onto untextured body/head skin slots across all 3 draw modes
  assert.equal(resolveActorSkinPaths(actorRec), null);
  for (const modeArgs of [
    { previewMode: "object", selectedObjectId: "synth:actor_demo", catalog },
    {
      previewMode: "object",
      selectedObjectId: "synth:anim_idle",
      animEditor: { editorId: "synth:anim_idle", previewActor: "synth:actor_demo", tracks: {} },
      catalog: {
        ...catalog,
        records: [
          ...catalog.records,
          { editor_id: "synth:anim_idle", record_type: "Animation", data: { clip_name: "idle", duration_s: 1.0 } },
        ],
      },
    },
    { previewMode: "cell", activeCellId: "synth:cell_main", catalog },
  ]) {
    const { draws } = collectPreviewDraws(modeArgs);
    const bodyDraw = draws.find((d) => d.meshPath === "meshes/actors/humanoid/body_base.glb");
    const headDraw = draws.find((d) => d.meshPath === "meshes/actors/humanoid/heads/head_default.glb");
    const eyesDraw = draws.find((d) => d.meshPath === "meshes/actors/humanoid/eyes/eyes_default.glb");
    const wingsDraw = draws.find((d) => d.meshPath === "meshes/actors/synth/demo_wings.glb");
    assert.ok(bodyDraw && headDraw && eyesDraw && wingsDraw);
    assert.equal(bodyDraw.skinPaths, null, `${modeArgs.previewMode}: body must not inherit eye/wing textures`);
    assert.equal(headDraw.skinPaths, null, `${modeArgs.previewMode}: head must not inherit eye/wing textures`);
    assert.deepEqual(bodyDraw.albedo, [0.92, 0.77, 0.69]);
    assert.deepEqual(headDraw.albedo, [0.92, 0.77, 0.69]);
    assert.equal(eyesDraw.skinPaths?.albedo, "textures/actors/synth/eye_violet_d.png");
    assert.equal(wingsDraw.skinPaths?.albedo, "textures/actors/synth/wings_d.png");
  }

  // 2. Persistent DOM + sequential slider drags with setActorPreviewPatch + oasisStore
  const makeMockEl = (tag) => {
    const el = {
      tagName: tag.toUpperCase(),
      className: "",
      style: {},
      dataset: {},
      children: [],
      listeners: new Map(),
      _text: "",
      hidden: false,
      value: "",
      get textContent() {
        return this._text;
      },
      set textContent(v) {
        this._text = String(v);
      },
      addEventListener(type, fn) {
        if (!this.listeners.has(type)) this.listeners.set(type, []);
        this.listeners.get(type).push(fn);
      },
      dispatch(type) {
        for (const fn of this.listeners.get(type) || []) fn({ target: this });
      },
      append(...nodes) {
        for (const n of nodes) this.appendChild(n);
      },
      appendChild(n) {
        this.children.push(n);
        n.parentNode = this;
        return n;
      },
      replaceChildren(...nodes) {
        this.children = [];
        for (const n of nodes) this.appendChild(n);
      },
      contains(target) {
        let cur = target;
        while (cur) {
          if (cur === this) return true;
          cur = cur.parentNode || null;
        }
        return false;
      },
      querySelector(sel) {
        const walk = (node, pred) => {
          for (const ch of node.children || []) {
            if (pred(ch)) return ch;
            const found = walk(ch, pred);
            if (found) return found;
          }
          return null;
        };
        if (sel.startsWith(".")) {
          const cls = sel.slice(1);
          return walk(this, (n) => String(n.className || "").split(/\s+/).includes(cls));
        }
        const attrM = /^\[([^=\]]+)="([^"]+)"\]$/.exec(sel);
        if (attrM) {
          const [, attr, val] = attrM;
          const dsKey = attr.startsWith("data-")
            ? attr.slice(5).replace(/-([a-z])/g, (_m, c) => c.toUpperCase())
            : null;
          return walk(this, (n) => (dsKey ? n.dataset?.[dsKey] === val : n[attr] === val));
        }
        return null;
      },
    };
    return el;
  };

  const origDoc = globalThis.document;
  const prevState = oasisStore.get();
  try {
    const mockDoc = {
      activeElement: null,
      createElement: makeMockEl,
    };
    globalThis.document = mockDoc;
    oasisStore.set({
      catalog,
      previewMode: "object",
      objectForgeOpen: true,
      selectedObjectId: "synth:actor_demo",
      actorPreview: { editorId: null, morphs: {}, actorScale: 1.0, clipId: "", playing: true, timeS: 0 },
    });
    await isolateObjectForForge("synth:actor_demo");

    const hostEl = makeMockEl("div");
    const render = () =>
      renderObjectPreviewDrawer(hostEl, {
        state: oasisStore.get(),
        targetRecord: actorRec,
        onActorPatch: (patch) => setActorPreviewPatch(patch),
      });
    render();

    const inpFemale = hostEl.querySelector('[data-actor-field="female"]');
    const inpScale = hostEl.querySelector('[data-actor-field="actor_scale"]');
    const inpSlim = hostEl.querySelector('[data-actor-field="slim"]');
    const inpMuscular = hostEl.querySelector('[data-actor-field="muscular"]');
    const inpLarge = hostEl.querySelector('[data-actor-field="large"]');
    const resetBtn = hostEl.querySelector('[data-ck-action="actor-reset-sliders"]');
    assert.ok(inpFemale && inpScale && inpSlim && inpMuscular && inpLarge && resetBtn);

    const dragSlider = (inp, val) => {
      mockDoc.activeElement = inp;
      inp.dispatch("pointerdown");
      inp.value = String(val);
      inp.dispatch("input");
      render();
      inp.dispatch("pointerup");
      mockDoc.activeElement = null;
      render();
    };

    dragSlider(inpFemale, 1.0);
    dragSlider(inpLarge, 0.8);
    dragSlider(inpFemale, 0.25);
    dragSlider(inpMuscular, 0.7);
    dragSlider(inpSlim, 0.35);
    dragSlider(inpScale, 1.15);

    // Every DOM node must survive re-renders cleanly with exact object identity
    assert.equal(hostEl.querySelector('[data-actor-field="female"]'), inpFemale);
    assert.equal(hostEl.querySelector('[data-actor-field="large"]'), inpLarge);
    assert.equal(hostEl.querySelector('[data-actor-field="muscular"]'), inpMuscular);
    assert.equal(hostEl.querySelector('[data-actor-field="slim"]'), inpSlim);
    assert.equal(hostEl.querySelector('[data-actor-field="actor_scale"]'), inpScale);

    const ap = oasisStore.get().actorPreview;
    assert.deepEqual(ap.morphs, { female: 0.25, large: 0.8, muscular: 0.7, slim: 0.35 });
    assert.equal(ap.actorScale, 1.15);
    assert.equal(hostEl.querySelector('[data-actor-readout="female"]').textContent, "0.25");
    assert.equal(hostEl.querySelector('[data-actor-readout="actor_scale"]').textContent, "1.15x");
    assert.equal(hostEl.querySelector('[data-actor-readout="large"]').textContent, "0.80");
    assert.equal(hostEl.querySelector('[data-actor-readout="muscular"]').textContent, "0.70");

    // collectPreviewDraws must see all 4 accumulated morphs and uniform 1.15x scale at once
    const isoDraws = collectPreviewDraws(oasisStore.get()).draws;
    const isoBody = isoDraws.find((d) => d.meshPath === "meshes/actors/humanoid/body_base.glb");
    assert.deepEqual(isoBody.morphWeights, { female: 0.25, large: 0.8, muscular: 0.7, slim: 0.35 });
    assert.deepEqual(isoBody.scale, [1.15, 1.15, 1.15]);

    // Reset restores defaults cleanly in place without tearing down DOM
    resetBtn.dispatch("click");
    render();
    assert.equal(hostEl.querySelector('[data-actor-field="female"]'), inpFemale);
    assert.deepEqual(oasisStore.get().actorPreview.morphs, { female: 1.0 });
    assert.equal(oasisStore.get().actorPreview.actorScale, 1);
    assert.equal(inpScale.value, "1");
    assert.equal(inpLarge.value, "0");
    assert.equal(inpFemale.value, "1");

    // Verify resolveActorVisualScale applies scale after female height and uses 1.803 - 0.101 * female
    const humanoidRec = { data: { body_meshes: { body: "meshes/actors/humanoid/body_base.glb" }, height_m: 1.702 } };
    assert.ok(Math.abs(resolveActorVisualScale(humanoidRec, { female: 1.0 })[1] - 1.0) < 1e-4);
    assert.ok(Math.abs(resolveActorVisualScale({ data: { body_meshes: { body: "meshes/actors/humanoid/body_base.glb" }, height_m: 1.7525 } }, { female: 0.5 })[1] - 1.0) < 1e-4);
    assert.ok(Math.abs(resolveActorVisualScale({ data: { body_meshes: { body: "meshes/actors/humanoid/body_base.glb" }, scale: 1.15 } }, { female: 1.0 })[1] - 1.15) < 1e-4);
  } finally {
    oasisStore.set(prevState);
    globalThis.document = origDoc;
  }
});

test("53-bone socket attachments, shader jiggle, and sub-rig palettes work on synthetic rigs", () => {
  // 1. WGSL shaders must include shader spring jiggle and signed roughness floor
  for (const wgsl of [ELEMENTAL_PBR_WGSL, SHADOW_DEPTH_WGSL]) {
    assert.ok(wgsl.includes("fn eval_body_shader_jiggle("), "missing eval_body_shader_jiggle");
    assert.ok(wgsl.includes("inst.skin_meta.w < 0.0"), "missing negative skin_meta.w jiggle trigger");
  }
  assert.ok(ELEMENTAL_PBR_WGSL.includes("abs(inst.skin_meta.w)"), "missing abs(inst.skin_meta.w) roughness floor");

  // 2. Logical sockets and legacy bone aliases resolve with and without animEval
  const synthSkel = {
    bones: [
      { name: "Root", parent: null, rest_pos: [0, 0, 0], rest_rot: [0, 0, 0, 1] },
      { name: "Pelvis", parent: "Root", rest_pos: [0, 0.95, 0], rest_rot: [0, 0, 0, 1] },
      { name: "Chest", parent: "Pelvis", rest_pos: [0, 0.42, 0], rest_rot: [0, 0, 0, 1] },
      { name: "Head", parent: "Chest", rest_pos: [0, 0.3, 0], rest_rot: [0, 0, 0, 1] },
      { name: "Forearm.L", parent: "Chest", rest_pos: [0.3, 0.1, 0], rest_rot: [0, 0, 0, 1] },
      { name: "Forearm.R", parent: "Chest", rest_pos: [-0.3, 0.1, 0], rest_rot: [0, 0, 0, 1] },
      { name: "Hand.L", parent: "Forearm.L", rest_pos: [0.22, 0, 0], rest_rot: [0, 0, 0, 1] },
      { name: "Hand.R", parent: "Forearm.R", rest_pos: [-0.22, 0, 0], rest_rot: [0, 0, 0, 1] },
    ],
    sockets: {
      head_mount: { parent_bone: "Head", local_pos: [0, 0.12, 0], local_euler_deg: [0, 0, 0] },
      back_mount: { parent_bone: "Chest", local_pos: [0, 0.17, -0.125], local_euler_deg: [0, 0, 0] },
      tail_mount: { parent_bone: "Pelvis", local_pos: [0, 0.02, -0.1], local_euler_deg: [0, 0, 0] },
      pelvis_mount: { parent_bone: "Pelvis", local_pos: [0, -0.06, 0.08], local_euler_deg: [0, 0, 0] },
      hip_sheath_l: { parent_bone: "Pelvis", local_pos: [0.16, -0.02, 0], local_euler_deg: [0, 0, 0] },
      hip_sheath_r: { parent_bone: "Pelvis", local_pos: [-0.16, -0.02, 0], local_euler_deg: [0, 0, 0] },
      left_shield: { parent_bone: "Forearm.L", local_pos: [0, 0, 0.04], local_euler_deg: [0, 0, 0] },
      right_shield: { parent_bone: "Forearm.R", local_pos: [0, 0, 0.04], local_euler_deg: [0, 0, 0] },
      left_hand: { parent_bone: "Hand.L", local_pos: [0.05, 0, 0], local_euler_deg: [0, 0, 0] },
      right_hand: { parent_bone: "Hand.R", local_pos: [-0.05, 0, 0], local_euler_deg: [0, 0, 0] },
    },
  };

  for (const sockName of Object.keys(synthSkel.sockets)) {
    const m = resolveSocketWorldMat(null, synthSkel, sockName);
    assert.ok(m && m.length === 16, `expected mat4 for socket ${sockName}`);
  }
  const aliasPairs = [
    ["WeaponHand.L", "left_hand"],
    ["WeaponHand.R", "right_hand"],
    ["EquipNode.L", "left_hand"],
    ["EquipNode.R", "right_hand"],
    ["HipEquip.L", "hip_sheath_l"],
    ["HipEquip.R", "hip_sheath_r"],
    ["ShieldNode.L", "left_shield"],
    ["BackMount", "back_mount"],
    ["PelvisMount", "pelvis_mount"],
  ];
  for (const [alias, canon] of aliasPairs) {
    assert.deepEqual(
      Array.from(resolveSocketWorldMat(null, synthSkel, alias)),
      Array.from(resolveSocketWorldMat(null, synthSkel, canon)),
      `alias ${alias} -> ${canon} mismatch`,
    );
  }
  const nameToIdx = new Map(synthSkel.bones.map((b, i) => [b.name, i]));
  const worldMats = synthSkel.bones.map((_, i) => {
    const m = new Float32Array(16);
    m[0] = m[5] = m[10] = m[15] = 1;
    m[12] = i * 0.1;
    m[13] = 1.0;
    m[14] = -0.2;
    return m;
  });
  const animBack = resolveSocketWorldMat({ nameToIdx, worldMats }, synthSkel, "back_mount");
  // Chest is index 2 -> pos [0.2, 1.0, -0.2] + local [0, 0.17, -0.125]
  assert.ok(Math.abs(animBack[12] - 0.2) < 1e-5);
  assert.ok(Math.abs(animBack[13] - 1.17) < 1e-5);
  assert.ok(Math.abs(animBack[14] - (-0.325)) < 1e-5);

  // 3. remapGlbSkinToSkeleton must preserve local sub-rig joints on socket attachments
  const subRigParsed = {
    attachSocket: "back_mount",
    physicsMode: "wings",
    skinJoints: [
      { name: "WingMount", restWorldMatrix: new Float32Array([1,0,0,0, 0,1,0,0, 0,0,1,0, 0,0,0,1]) },
      { name: "WingMid.L", restWorldMatrix: new Float32Array([1,0,0,0, 0,1,0,0, 0,0,1,0, 0.15,0.02,0,1]) },
      { name: "WingTip.L", restWorldMatrix: new Float32Array([1,0,0,0, 0,1,0,0, 0,0,1,0, 0.35,0.05,0,1]) },
    ],
    primitives: [{ joints: new Uint16Array([0, 1, 2, 0]), weights: new Float32Array([0.2, 0.5, 0.3, 0]) }],
  };
  const remapped = remapGlbSkinToSkeleton(subRigParsed, synthSkel);
  assert.deepEqual(Array.from(remapped.primitives[0].joints), [0, 1, 2, 0]);

  // 4. computeAttachmentSubRigPalette emits finite mat4s with Y-axis wing flutter
  const pal = computeAttachmentSubRigPalette(subRigParsed, 0.25);
  assert.equal(pal.length, 3 * 16);
  for (let i = 0; i < pal.length; i += 1) {
    assert.ok(Number.isFinite(pal[i]), `non-finite palette value at ${i}`);
  }
  // WingMid.L should rotate around Y relative to identity
  assert.ok(Math.abs(pal[16 + 2]) > 1e-3, "expected non-zero Y-rotation flutter on WingMid.L");

  // 5. computeAttachmentSubRigPalette emits smooth progressive multi-link wave sway for hair_chain
  const mkWm = (x, y, z) => new Float32Array([1,0,0,0, 0,1,0,0, 0,0,1,0, x,y,z,1]);
  const hairParsed = {
    attachSocket: "head_mount",
    physicsMode: "hair_chain",
    skinJoints: [
      { name: "HairRoot", ancestorNames: [], restWorldMatrix: mkWm(0, 0, 0) },
      { name: "HairBack.1", ancestorNames: ["HairRoot"], restWorldMatrix: mkWm(0, -0.06, -0.065) },
      { name: "HairBack.2", ancestorNames: ["HairBack.1"], restWorldMatrix: mkWm(0, -0.16, -0.085) },
      { name: "HairBack.3", ancestorNames: ["HairBack.2"], restWorldMatrix: mkWm(0, -0.26, -0.112) },
      { name: "HairBack.4", ancestorNames: ["HairBack.3"], restWorldMatrix: mkWm(0, -0.37, -0.136) },
      { name: "HairFront.L.1", ancestorNames: ["HairRoot"], restWorldMatrix: mkWm(0.075, -0.055, 0.022) },
      { name: "HairFront.L.2", ancestorNames: ["HairFront.L.1"], restWorldMatrix: mkWm(0.075, -0.135, 0.028) },
      { name: "HairFront.L.3", ancestorNames: ["HairFront.L.2"], restWorldMatrix: mkWm(0.074, -0.215, 0.035) },
      { name: "HairFront.R.1", ancestorNames: ["HairRoot"], restWorldMatrix: mkWm(-0.082, -0.055, 0.020) },
      { name: "HairFront.R.2", ancestorNames: ["HairFront.R.1"], restWorldMatrix: mkWm(-0.084, -0.135, 0.027) },
      { name: "HairFront.R.3", ancestorNames: ["HairFront.R.2"], restWorldMatrix: mkWm(-0.084, -0.215, 0.034) },
    ],
  };
  const hIdent = [1,0,0,0, 0,1,0,0, 0,0,1,0, 0,0,0,1];
  const skinVert = (palBuf, ji, p) => {
    const o = ji * 16;
    return [
      palBuf[o + 0] * p[0] + palBuf[o + 4] * p[1] + palBuf[o + 8] * p[2] + palBuf[o + 12],
      palBuf[o + 1] * p[0] + palBuf[o + 5] * p[1] + palBuf[o + 9] * p[2] + palBuf[o + 13],
      palBuf[o + 2] * p[0] + palBuf[o + 6] * p[1] + palBuf[o + 10] * p[2] + palBuf[o + 14],
    ];
  };
  let maxBackTipDisp = 0;
  let maxBackUpperDisp = 0;
  for (const t of [0.15, 0.55, 1.05, 1.55]) {
    const hPal = computeAttachmentSubRigPalette(hairParsed, t);
    assert.equal(hPal.length, 11 * 16);
    assert.ok(hPal.every((v) => Number.isFinite(v)), "non-finite hair subrig matrix");
    for (let k = 0; k < 16; k += 1) {
      assert.ok(Math.abs(hPal[k] - hIdent[k]) < 1e-6, "HairRoot must remain identity");
    }
    const pUp = skinVert(hPal, 1, [0, -0.12, -0.075]);
    const pTip = skinVert(hPal, 4, [0, -0.45, -0.14]);
    maxBackUpperDisp = Math.max(maxBackUpperDisp, Math.hypot(pUp[0], pUp[1] + 0.12, pUp[2] + 0.075));
    maxBackTipDisp = Math.max(maxBackTipDisp, Math.hypot(pTip[0], pTip[1] + 0.45, pTip[2] + 0.14));
  }
  assert.ok(maxBackTipDisp >= 0.008, `Expected HairBack.4 tip disp >= 0.008m, got ${maxBackTipDisp}`);
  assert.ok(maxBackTipDisp > maxBackUpperDisp * 2.0, "Expected progressive wave amplification from link 1 to tip 4");
});

function buildMinimalAttachmentGlb({
  attachSocket = "pelvis_mount",
  physicsMode = "pelvis_pendulum",
  useSkinPigment = undefined,
  baseColorFactor = [1.0, 1.0, 1.0, 1.0],
  metallicFactor = 0.0,
  roughnessFactor = 0.52,
} = {}) {
  const pos = new Float32Array([0, 0, 0, 0.02, 0, 0, 0, 0.02, 0]);
  const nrm = new Float32Array([0, 0, 1, 0, 0, 1, 0, 0, 1]);
  const idx = new Uint16Array([0, 1, 2]);
  const binLen = pos.byteLength + nrm.byteLength + idx.byteLength + 2;
  const bin = new Uint8Array(Math.ceil(binLen / 4) * 4);
  bin.set(new Uint8Array(pos.buffer), 0);
  bin.set(new Uint8Array(nrm.buffer), pos.byteLength);
  bin.set(new Uint8Array(idx.buffer), pos.byteLength + nrm.byteLength);

  const oasisAtt = { attach_socket: attachSocket, physics_mode: physicsMode };
  if (typeof useSkinPigment === "boolean") oasisAtt.use_skin_pigment = useSkinPigment;
  const gltf = {
    asset: { version: "2.0" },
    scene: 0,
    scenes: [{ nodes: [0] }],
    nodes: [{ mesh: 0 }],
    meshes: [{ primitives: [{ attributes: { POSITION: 0, NORMAL: 1 }, indices: 2, material: 0 }] }],
    materials: [{
      name: "SynthAttMat",
      pbrMetallicRoughness: { baseColorFactor, metallicFactor, roughnessFactor },
    }],
    buffers: [{ byteLength: bin.byteLength }],
    bufferViews: [
      { buffer: 0, byteOffset: 0, byteLength: pos.byteLength, target: 34962 },
      { buffer: 0, byteOffset: pos.byteLength, byteLength: nrm.byteLength, target: 34962 },
      { buffer: 0, byteOffset: pos.byteLength + nrm.byteLength, byteLength: idx.byteLength, target: 34963 },
    ],
    accessors: [
      { bufferView: 0, componentType: 5126, count: 3, type: "VEC3" },
      { bufferView: 1, componentType: 5126, count: 3, type: "VEC3" },
      { bufferView: 2, componentType: 5123, count: 3, type: "SCALAR" },
    ],
    extras: { oasis_attachment: oasisAtt },
  };
  let jsonBytes = new TextEncoder().encode(JSON.stringify(gltf));
  const jPad = (4 - (jsonBytes.byteLength % 4)) % 4;
  if (jPad) {
    const tmp = new Uint8Array(jsonBytes.byteLength + jPad);
    tmp.set(jsonBytes);
    tmp.fill(0x20, jsonBytes.byteLength);
    jsonBytes = tmp;
  }
  const total = 12 + 8 + jsonBytes.byteLength + 8 + bin.byteLength;
  const out = new ArrayBuffer(total);
  const dv = new DataView(out);
  dv.setUint32(0, 0x46546c67, true);
  dv.setUint32(4, 2, true);
  dv.setUint32(8, total, true);
  dv.setUint32(12, jsonBytes.byteLength, true);
  dv.setUint32(16, 0x4e4f534a, true);
  new Uint8Array(out, 20, jsonBytes.byteLength).set(jsonBytes);
  dv.setUint32(20 + jsonBytes.byteLength, bin.byteLength, true);
  dv.setUint32(24 + jsonBytes.byteLength, 0x004e4942, true);
  new Uint8Array(out, 28 + jsonBytes.byteLength, bin.byteLength).set(bin);
  return out;
}

test("data-driven use_skin_pigment inherits actor skin pigment only when opted in and mounts socket at bone height", () => {
  const synthSkel = {
    bones: [
      { name: "Root", parent: null, rest_pos: [0, 0, 0], rest_rot: [0, 0, 0, 1] },
      { name: "Pelvis", parent: "Root", rest_pos: [0, 0.97, 0.016], rest_rot: [0, 0, 0, 1] },
      { name: "Chest", parent: "Pelvis", rest_pos: [0, 0.26, -0.036], rest_rot: [0, 0, 0, 1] },
    ],
    sockets: {
      pelvis_mount: { parent_bone: "Pelvis", local_pos: [0, -0.062, 0.082], local_euler_deg: [0, 0, 0] },
      back_mount: { parent_bone: "Chest", local_pos: [0, 0.17, -0.125], local_euler_deg: [0, 0, 0] },
      tail_mount: { parent_bone: "Pelvis", local_pos: [0, -0.03, -0.10], local_euler_deg: [0, 0, 0] },
    },
  };
  const actorRec = {
    editor_id: "synth:actor_skin_optin",
    record_type: "Actor",
    data: {
      height_m: 1.803,
      body_parts: {
        body: { pigment_rgb: [0.87, 0.70, 0.60], finish_roughness: 0.5, material_mg: { Bio: 50000, H2O: 14000 } },
      },
      body_meshes: {
        body: "meshes/actors/synth/body.glb",
        pelvis: "meshes/actors/synth/male_bits.glb",
        back: "meshes/actors/synth/brass_pack.glb",
        tail: { path: "meshes/actors/synth/furry_tail.glb", use_skin_pigment: true },
      },
    },
  };
  const catalog = { skeleton: synthSkel, records: [actorRec] };
  const res = collectPreviewDraws({
    previewMode: "object",
    selectedObjectId: "synth:actor_skin_optin",
    catalog,
    actorPreview: { editorId: "synth:actor_skin_optin", clipId: "__tpose__" },
  });

  const bodyDraw = res.draws.find((d) => d.slotName === "body");
  const pelvisDraw = res.draws.find((d) => d.slotName === "pelvis");
  const backDraw = res.draws.find((d) => d.slotName === "back");
  const tailDraw = res.draws.find((d) => d.slotName === "tail");
  assert.ok(bodyDraw && pelvisDraw && backDraw && tailDraw);

  // a) pelvis attachment with use_skin_pigment=true mounts at pelvis_mount (Y > 0.80m) & matches body skin pigment
  const parsedSkinPelvis = parseGlb(buildMinimalAttachmentGlb({
    attachSocket: "pelvis_mount",
    physicsMode: "pelvis_pendulum",
    useSkinPigment: true,
    baseColorFactor: [1.0, 1.0, 1.0, 1.0],
    roughnessFactor: 0.52,
  }));
  const visBody = resolveDrawInstanceVisuals(bodyDraw, null, synthSkel, 0);
  const visPelvis = resolveDrawInstanceVisuals(pelvisDraw, parsedSkinPelvis, synthSkel, 0);
  assert.ok(visPelvis.modelMatrix[13] > 0.80, `Expected pelvis mounted at Y>0.80m, got ${visPelvis.modelMatrix[13]}`);
  assert.deepEqual(visPelvis.albedo, visBody.albedo, "use_skin_pigment=true pelvis must match body skin pigment");
  assert.equal(visPelvis.roughness, visBody.roughness);
  assert.equal(visPelvis.matClass, 1.0);

  // b) Non-skin attachment on exact same pelvis socket (use_skin_pigment=false, brass material) must NOT be tinted as skin!
  const parsedBrassPelvis = parseGlb(buildMinimalAttachmentGlb({
    attachSocket: "pelvis_mount",
    physicsMode: "none",
    useSkinPigment: false,
    baseColorFactor: [0.85, 0.65, 0.20, 1.0],
    metallicFactor: 0.9,
    roughnessFactor: 0.25,
  }));
  const visBrass = resolveDrawInstanceVisuals(pelvisDraw, parsedBrassPelvis, synthSkel, 0);
  assert.ok(visBrass.modelMatrix[13] > 0.80);
  assert.deepEqual(visBrass.albedo, [0.85, 0.65, 0.20]);
  assert.equal(visBrass.metallic, 0.9);
  assert.equal(visBrass.matClass, 0.0);

  // c) Back non-skin attachment (use_skin_pigment=false) stays un-tinted by skin_pigment
  const parsedBack = parseGlb(buildMinimalAttachmentGlb({
    attachSocket: "back_mount",
    physicsMode: "none",
    useSkinPigment: false,
    baseColorFactor: [0.30, 0.40, 0.70, 1.0],
    metallicFactor: 0.4,
    roughnessFactor: 0.35,
  }));
  const visBack = resolveDrawInstanceVisuals(backDraw, parsedBack, synthSkel, 0);
  assert.ok(visBack.modelMatrix[13] > 1.20);
  assert.deepEqual(visBack.albedo, [0.30, 0.40, 0.70]);
  assert.equal(visBack.matClass, 0.0);

  // d) YAML body_meshes.tail.use_skin_pigment=true overrides GLB use_skin_pigment=false
  const parsedTailNoSkin = parseGlb(buildMinimalAttachmentGlb({
    attachSocket: "tail_mount",
    physicsMode: "chain",
    useSkinPigment: false,
    baseColorFactor: [0.1, 0.2, 0.3, 1.0],
  }));
  const visTail = resolveDrawInstanceVisuals(tailDraw, parsedTailNoSkin, synthSkel, 0);
  assert.deepEqual(visTail.albedo, visBody.albedo);
  assert.equal(visTail.matClass, 1.0);
  assert.equal(resolveSlotUsesSkinPigment("pelvis", null, null, parsedBrassPelvis), false);
});

test("Cell View omits redundant Bodyslide/Import controls and fetchGlbMesh uses no-store + cache busting", async () => {
  const { renderCellView } = await import("../../packages/oasis/web/panels/cellView.js");

  function makeNode(tag) {
    const attrs = new Map();
    const listeners = {};
    return {
      tagName: String(tag).toUpperCase(),
      children: [],
      dataset: {},
      textContent: "",
      value: "",
      checked: false,
      disabled: false,
      className: "",
      type: "",
      min: "",
      max: "",
      step: "",
      title: "",
      placeholder: "",
      hidden: false,
      appendChild(c) { this.children.push(c); return c; },
      append(...cs) { for (const c of cs) if (c && typeof c === "object") this.children.push(c); },
      replaceChildren(...cs) { this.children = []; this.append(...cs); },
      setAttribute(k, v) { attrs.set(k, String(v)); },
      getAttribute(k) { return attrs.get(k) ?? null; },
      addEventListener(ev, fn) { (listeners[ev] ||= []).push(fn); },
      querySelector() { return null; },
    };
  }
  function collectTextAndAttrs(node, out = { texts: [], labels: [], actions: [] }) {
    if (!node || typeof node !== "object") return out;
    if (node.textContent) out.texts.push(node.textContent);
    const al = node.getAttribute?.("aria-label");
    if (al) out.labels.push(al);
    if (node.dataset?.ckAction) out.actions.push(node.dataset.ckAction);
    for (const ch of node.children || []) collectTextAndAttrs(ch, out);
    return out;
  }

  const prevDoc = globalThis.document;
  const prevFetch = globalThis.fetch;
  try {
    globalThis.document = {
      createElement: (tag) => makeNode(tag),
      createDocumentFragment: () => makeNode("frag"),
    };
    const hostEl = makeNode("div");
    renderCellView(hostEl, {
      records: [
        {
          editor_id: "synth:actor_sebile",
          record_type: "Actor",
          data: { body_meshes: { body: "meshes/body.glb", head: "meshes/head.glb" }, body_morphs: { female: 1.0 } },
        },
        {
          editor_id: "synth:cell_pool",
          record_type: "Cell",
          data: {
            display_name: "Synth Pool",
            worldspace: "Interiors",
            placed_refs: [
              { ref_id: "sebile_01", base: "synth:actor_sebile", position: [1, 0, -2], rotation_deg: [0, 90, 0], scale: 1.0, disabled: false },
            ],
          },
        },
      ],
      bodyMorphs: { "meshes/body.glb": ["female", "female_slim", "female_muscular", "female_large", "proportions"] },
      activeCellId: "synth:cell_pool",
      selectedRefId: "sebile_01",
    });
    const dump = collectTextAndAttrs(hostEl);
    assert.ok(!dump.texts.includes("Bodyslide"), "Cell View must not render Bodyslide header");
    assert.ok(!dump.texts.includes("female_slim"), "Cell View must not expose internal female_slim slider");
    assert.ok(!dump.texts.includes("Import Slot"), "Cell View must not render Import Slot");
    assert.ok(!dump.texts.includes("Import Edited GLB"), "Cell View must not render Import Edited GLB");
    assert.ok(!dump.actions.includes("import-actor-mesh"), "Cell View must not have import-actor-mesh button");
    for (const reqLabel of ["Pos X", "Pos Y", "Pos Z", "Rot X°", "Rot Y°", "Rot Z°", "Scale", "Disabled", "→ Program", "Inspect Base"]) {
      assert.ok(dump.texts.includes(reqLabel), `Cell View missing '${reqLabel}'`);
    }

    clearAssetCaches();
    const fetchCalls = [];
    const glbA = buildMinimalAttachmentGlb({ attachSocket: "pelvis_mount", physicsMode: "none" });
    const glbB = buildMinimalAttachmentGlb({ attachSocket: "back_mount", physicsMode: "wings" });
    let replyBuf = glbA;
    globalThis.fetch = async (url, init = {}) => {
      fetchCalls.push({ url, cache: init.cache });
      return { ok: true, arrayBuffer: async () => replyBuf };
    };
    const p1 = await fetchGlbMesh("animations/idle_breathe.glb", 1);
    assert.ok(p1 && fetchCalls[0].url.includes("rev=1") && fetchCalls[0].cache === "no-store");
    assert.equal(p1.attachSocket, "pelvis_mount");
    replyBuf = glbB;
    clearAssetCaches();
    const p2 = await fetchGlbMesh("animations/idle_breathe.glb", 2);
    assert.ok(p2 && fetchCalls.length === 2 && fetchCalls[1].url.includes("rev=2"));
    assert.equal(p2.attachSocket, "back_mount");
  } finally {
    globalThis.document = prevDoc;
    globalThis.fetch = prevFetch;
    clearAssetCaches();
  }
});

test("Web Builder socket-pinned two-zone hair XPBD keeps crown locked, drapes free locks, and clears body capsules", async () => {
  const {
    createSocketClothState,
    stepSocketClothState,
    evaluateAnimationPalette,
    resolveSocketWorldMat,
    quatFromEulerXyzDeg,
  } = await import("../../packages/oasis/web/renderer/webgpuViewport.js");

  const skelDef = {
    bones: [
      { name: "Root", parent: null, rest_pos: [0, 0, 0] },
      { name: "Pelvis", parent: "Root", rest_pos: [0, 0.93, 0] },
      { name: "Chest", parent: "Pelvis", rest_pos: [0, 0.29, 0] },
      { name: "Neck", parent: "Chest", rest_pos: [0, 0.32, 0] },
      { name: "Head", parent: "Neck", rest_pos: [0, 0.11, 0.01] },
      { name: "UpperArm.L", parent: "Chest", rest_pos: [0.13, 0.23, -0.05] },
      { name: "Forearm.L", parent: "UpperArm.L", rest_pos: [0.28, 0, 0] },
      { name: "UpperArm.R", parent: "Chest", rest_pos: [-0.13, 0.23, -0.05] },
      { name: "Forearm.R", parent: "UpperArm.R", rest_pos: [-0.28, 0, 0] },
    ],
    sockets: {
      head_mount: { parent_bone: "Head", local_pos: [0, 0.08, 0], local_euler_deg: [0, 0, 0] },
    },
  };

  const cols = 7;
  const rows = 8;
  const positions = new Float32Array(cols * rows * 3);
  const normals = new Float32Array(cols * rows * 3);
  for (let r = 0; r < rows; r += 1) {
    const fy = r / (rows - 1);
    const y = 0.06 - fy * 0.44;
    const z = r <= 2 ? -0.105 : -0.125 - (fy - 0.3) * 0.04;
    for (let c = 0; c < cols; c += 1) {
      const idx = r * cols + c;
      const u = (c / (cols - 1)) * 2 - 1;
      positions[idx * 3 + 0] = u * 0.10;
      positions[idx * 3 + 1] = y;
      positions[idx * 3 + 2] = z;
      normals[idx * 3 + 2] = -1;
    }
  }
  const idxList = [];
  for (let r = 0; r < rows - 1; r += 1) {
    for (let c = 0; c < cols - 1; c += 1) {
      const a = r * cols + c, b = a + 1, d = (r + 1) * cols + c, e = d + 1;
      idxList.push(a, d, b, b, d, e);
    }
  }
  const clothCfg = {
    enabled: true,
    pin_mode: "socket_y",
    pin_threshold: -0.080,
    structural_compliance: 0.00001,
    shear_compliance: 0.00008,
    bend_compliance: 0.0018,
    damping: 0.91,
    thickness_m: 0.0,
    world_velocity_scale: 0.25,
    collider_groups: ["head", "neck", "chest", "arms"],
  };
  const cState = createSocketClothState(
    {
      vertexCount: cols * rows,
      positions,
      normals,
      indices: new Uint32Array(idxList),
      attachSocket: "head_mount",
      clothSim: clothCfg,
    },
    clothCfg
  );

  let maxPinErr = 0;
  let maxFreeSway = 0;
  let evaluated = null;
  for (let tick = 0; tick < 90; tick += 1) {
    const t = tick / 60;
    const yawDeg = Math.sin(t * 4.5) * 35;
    const pitchDeg = Math.cos(t * 2.2) * 15;
    const tracks = {
      Head: [{ time_s: 0, rot_quat: quatFromEulerXyzDeg([pitchDeg, yawDeg, 0]) }],
    };
    const animEval = evaluateAnimationPalette(skelDef, tracks, 0);
    evaluated = stepSocketClothState(cState, skelDef, animEval, 1 / 60);
    const sockM = resolveSocketWorldMat(animEval, skelDef, "head_mount");
    const neckPos = [animEval.worldMats[3][12], animEval.worldMats[3][13], animEval.worldMats[3][14]];

    for (let i = 0; i < cols * rows; i += 1) {
      const px = evaluated.positions[i * 3];
      const py = evaluated.positions[i * 3 + 1];
      const pz = evaluated.positions[i * 3 + 2];
      assert.ok(Number.isFinite(px) && Number.isFinite(py) && Number.isFinite(pz));

      const rx = positions[i * 3], ry = positions[i * 3 + 1], rz = positions[i * 3 + 2];
      const ax = sockM[0] * rx + sockM[4] * ry + sockM[8] * rz + sockM[12];
      const ay = sockM[1] * rx + sockM[5] * ry + sockM[9] * rz + sockM[13];
      const az = sockM[2] * rx + sockM[6] * ry + sockM[10] * rz + sockM[14];
      const d = Math.hypot(px - ax, py - ay, pz - az);
      if (ry >= -0.080) {
        if (d > maxPinErr) maxPinErr = d;
      } else {
        if (tick > 15 && d > maxFreeSway) maxFreeSway = d;
        assert.ok(d < 0.60, `free hair tip exploded: ${d}`);
        const dNeck = Math.hypot(px - neckPos[0], py - neckPos[1], pz - neckPos[2]);
        assert.ok(dNeck >= 0.045, `hair penetrated neck capsule: ${dNeck}`);
      }
    }
  }
  assert.ok(maxPinErr < 1e-4, `pinned crown drifted: ${maxPinErr}`);
  assert.ok(maxFreeSway > 0.005, `free hair barely moved: ${maxFreeSway}`);

  // Also verify explicit clothPinMask overrides Y-threshold in createSocketClothState
  const customMask = new Uint8Array(cols * rows);
  customMask[0] = 1;
  customMask[cols * rows - 1] = 1;
  const maskedState = createSocketClothState(
    {
      vertexCount: cols * rows,
      positions,
      normals,
      indices: new Uint32Array(idxList),
      attachSocket: "head_mount",
      clothSim: clothCfg,
      clothPinMask: customMask,
    },
    clothCfg
  );
  let pinCnt = 0;
  for (let i = 0; i < maskedState.simCount; i += 1) {
    if (maskedState.simInvMass[i] === 0) pinCnt += 1;
  }
  assert.equal(pinCnt, 2, "expected explicit clothPinMask to pin exactly 2 masked vertices");
});

test("Web Builder skinned hybrid cloth_sim locks pinned shell to rig, swings cord tails, and clears thigh/pelvis colliders", async () => {
  const {
    createSocketClothState,
    stepSocketClothState,
    evaluateAnimationPalette,
  } = await import("../../packages/oasis/web/renderer/webgpuViewport.js");

  const skelDef = {
    bones: [
      { name: "Root", parent: null, rest_pos: [0, 0, 0] },
      { name: "Pelvis", parent: "Root", rest_pos: [0, 0.93, 0] },
      { name: "Thigh.L", parent: "Pelvis", rest_pos: [0.09, -0.06, 0] },
      { name: "Calf.L", parent: "Thigh.L", rest_pos: [0, -0.40, 0] },
      { name: "Thigh.R", parent: "Pelvis", rest_pos: [-0.09, -0.06, 0] },
      { name: "Calf.R", parent: "Thigh.R", rest_pos: [0, -0.40, 0] },
    ],
  };

  const posList = [];
  const normList = [];
  const jointList = [];
  const weightList = [];
  const pinList = [];
  const idxList = [];

  // Pinned 2x2 front patch (4 verts) skinned to Pelvis (bone 1)
  for (let j = 0; j < 2; j += 1) {
    for (let i = 0; i < 2; i += 1) {
      posList.push(-0.04 + i * 0.08, 0.92 + j * 0.06, 0.12);
      normList.push(0, 0, 1);
      jointList.push(1, 0, 0, 0);
      weightList.push(1, 0, 0, 0);
      pinList.push(1);
    }
  }
  idxList.push(0, 1, 2, 1, 3, 2);

  // Two 6-sided 5.2 cm hanging hip cords (Ring 0 pinned, Rings 1..6 free)
  for (const sign of [-1, 1]) {
    const baseV = posList.length / 3;
    const rings = 7;
    const segs = 6;
    const rad = 0.00125;
    for (let r = 0; r < rings; r += 1) {
      const frac = r / (rings - 1);
      const y = 1.02 - frac * 0.052;
      const x0 = sign * (0.168 + 0.008 * frac);
      const z0 = 0.015;
      for (let s = 0; s < segs; s += 1) {
        const ang = (Math.PI * 2 * s) / segs;
        const nx = Math.cos(ang), nz = Math.sin(ang);
        posList.push(x0 + nx * rad, y, z0 + nz * rad);
        normList.push(nx, 0, nz);
        jointList.push(1, 0, 0, 0);
        weightList.push(1, 0, 0, 0);
        pinList.push(r === 0 ? 1 : 0);
      }
    }
    for (let r = 0; r < rings - 1; r += 1) {
      for (let s = 0; s < segs; s += 1) {
        const sn = (s + 1) % segs;
        const a = baseV + r * segs + s;
        const b = baseV + r * segs + sn;
        const c = baseV + (r + 1) * segs + s;
        const d = baseV + (r + 1) * segs + sn;
        idxList.push(a, c, b, b, c, d);
      }
    }
  }

  const nv = posList.length / 3;
  const clothCfg = {
    enabled: true,
    pin_mode: "bone_weight",
    pin_threshold: 0.99,
    structural_compliance: 0.000001,
    shear_compliance: 0.00002,
    bend_compliance: 0.0008,
    damping: 0.88,
    world_velocity_scale: 0.35,
    thickness_m: 0.0,
    collider_groups: ["pelvis", "thighs"],
  };
  const cState = createSocketClothState(
    {
      vertexCount: nv,
      positions: new Float32Array(posList),
      normals: new Float32Array(normList),
      joints: new Uint16Array(jointList),
      weights: new Float32Array(weightList),
      indices: new Uint32Array(idxList),
      attachSocket: null,
      clothSim: clothCfg,
      clothPinMask: new Uint8Array(pinList),
    },
    clothCfg
  );
  assert.equal(cState.isSkinned, true);

  let maxPinErr = 0;
  let maxFreeSway = 0;
  for (let tick = 0; tick < 60; tick += 1) {
    const t = tick / 60;
    const pelvYaw = Math.sin(t * 5.0) * 18.0;
    const tracks = { Pelvis: [{ time_s: 0, rot_deg: [0, pelvYaw, 0] }] };
    const animEval = evaluateAnimationPalette(skelDef, tracks, 0);
    const evaluated = stepSocketClothState(cState, skelDef, animEval, 1 / 60);
    const pal = animEval.paletteFloats;
    const pelvM = animEval.worldMats[1];
    const pelvCx = pelvM[0] * 0 + pelvM[4] * (-0.005) + pelvM[8] * 0.0213 + pelvM[12];
    const pelvCy = pelvM[1] * 0 + pelvM[5] * (-0.005) + pelvM[9] * 0.0213 + pelvM[13];
    const pelvCz = pelvM[2] * 0 + pelvM[6] * (-0.005) + pelvM[10] * 0.0213 + pelvM[14];

    for (let oi = 0; oi < nv; oi += 1) {
      const px = evaluated.positions[oi * 3];
      const py = evaluated.positions[oi * 3 + 1];
      const pz = evaluated.positions[oi * 3 + 2];
      assert.ok(Number.isFinite(px) && Number.isFinite(py) && Number.isFinite(pz));

      const rx = posList[oi * 3], ry = posList[oi * 3 + 1], rz = posList[oi * 3 + 2];
      // Pelvis bone = index 1 -> offset 16
      const ax = pal[16] * rx + pal[20] * ry + pal[24] * rz + pal[28];
      const ay = pal[17] * rx + pal[21] * ry + pal[25] * rz + pal[29];
      const az = pal[18] * rx + pal[22] * ry + pal[26] * rz + pal[30];
      const d = Math.hypot(px - ax, py - ay, pz - az);
      if (pinList[oi]) {
        if (d > maxPinErr) maxPinErr = d;
      } else {
        if (tick > 10 && d > maxFreeSway) maxFreeSway = d;
        assert.ok(d < 0.25, `free cord exploded: ${d}`);
        const dPelv = Math.hypot((px - pelvCx) / 0.1639, (py - pelvCy) / 0.120, (pz - pelvCz) / 0.1043);
        assert.ok(dPelv > 0.90, `cord penetrated pelvis: ${dPelv}`);
      }
    }
  }
  assert.ok(maxPinErr < 1e-4, `pinned bikini shell drifted: ${maxPinErr}`);
  assert.ok(maxFreeSway > 0.005, `free cord tails barely moved: ${maxFreeSway}`);
});

test("Web Builder cloth_sim outfit shell updates live across Female/Large morph slider changes and exposes worn preview cloth fields", async () => {
  const {
    createSocketClothState,
    updateSocketClothMorph,
    stepSocketClothState,
    evaluateAnimationPalette,
  } = await import("../../packages/oasis/web/renderer/webgpuViewport.js");
  const { evaluateMorphedGlb } = await import("../../packages/oasis/web/renderer/glbLoader.js");

  const skelDef = {
    bones: [
      { name: "Root", parent: null, rest_pos: [0, 0, 0] },
      { name: "Pelvis", parent: "Root", rest_pos: [0, 0.93, 0] },
    ],
  };

  // Synthetic 6-vertex cloth shell: 4 pinned waist-patch verts + 2 free dangling tie verts, with female + large morph targets
  const basePos = new Float32Array([
    -0.05, 0.92, 0.10,
     0.05, 0.92, 0.10,
    -0.05, 0.98, 0.10,
     0.05, 0.98, 0.10,
     0.15, 0.98, 0.02, // vert 4: pinned anchor for tie
     0.15, 0.92, 0.02, // vert 5: free tie tip
  ]);
  const normals = new Float32Array([
    0, 0, 1,  0, 0, 1,  0, 0, 1,  0, 0, 1,
    1, 0, 0,  1, 0, 0,
  ]);
  const joints = new Uint16Array([
    1, 0, 0, 0,  1, 0, 0, 0,  1, 0, 0, 0,  1, 0, 0, 0,
    1, 0, 0, 0,  1, 0, 0, 0,
  ]);
  const weights = new Float32Array([
    1, 0, 0, 0,  1, 0, 0, 0,  1, 0, 0, 0,  1, 0, 0, 0,
    1, 0, 0, 0,  1, 0, 0, 0,
  ]);
  const indices = new Uint32Array([
    0, 1, 2,  1, 3, 2,
    4, 5, 1,
  ]);
  const pinMask = new Uint8Array([1, 1, 1, 1, 1, 0]);
  const clothCfg = {
    enabled: true,
    pin_mode: "bone_weight",
    pin_threshold: 0.99,
    structural_compliance: 0.000001,
    bend_compliance: 0.001,
    damping: 0.9,
    thickness_m: 0.0,
    collider_groups: [],
  };

  const femalePosDeltas = new Float32Array([
    -0.02, 0.00, 0.01,
     0.02, 0.00, 0.01,
    -0.01, 0.01, 0.02,
     0.01, 0.01, 0.02,
     0.03, 0.00, 0.00,
     0.03, -0.01, 0.00,
  ]);
  const largePosDeltas = new Float32Array([
     0.00, 0.00, 0.04,
     0.00, 0.00, 0.04,
     0.00, 0.00, 0.04,
     0.00, 0.00, 0.04,
     0.05, 0.00, 0.00,
     0.05, 0.00, 0.00,
  ]);

  const parsedGlb = {
    vertexCount: 6,
    positions: basePos,
    normals,
    uvs: new Float32Array(12),
    joints,
    weights,
    indices,
    attachSocket: null,
    clothSim: clothCfg,
    clothPinMask: pinMask,
    morphTargets: [
      { name: "female", posDeltas: femalePosDeltas, normDeltas: null },
      { name: "large", posDeltas: largePosDeltas, normDeltas: null },
    ],
  };

  const animEval = evaluateAnimationPalette(skelDef, { Pelvis: [{ time_s: 0, rot_deg: [0, 12, 0] }] }, 0);
  const pal = animEval.paletteFloats;
  const evalRiggedPt = (rx, ry, rz) => [
    pal[16] * rx + pal[20] * ry + pal[24] * rz + pal[28],
    pal[17] * rx + pal[21] * ry + pal[25] * rz + pal[29],
    pal[18] * rx + pal[22] * ry + pal[26] * rz + pal[30],
  ];

  const cState = createSocketClothState(parsedGlb, clothCfg, "");
  assert.equal(cState.morphSig, "");

  // 1. Apply { female: 1.0 } morph
  const sigFem = "female:1.000";
  const evalFem = evaluateMorphedGlb(parsedGlb, { female: 1.0 });
  assert.equal(updateSocketClothMorph(cState, evalFem.positions, sigFem, animEval), true);
  let stepped = stepSocketClothState(cState, skelDef, animEval, 1 / 60);
  for (let i = 0; i < 5; i += 1) {
    const [ex, ey, ez] = evalRiggedPt(evalFem.positions[i * 3], evalFem.positions[i * 3 + 1], evalFem.positions[i * 3 + 2]);
    const err = Math.hypot(stepped.positions[i * 3] - ex, stepped.positions[i * 3 + 1] - ey, stepped.positions[i * 3 + 2] - ez);
    assert.ok(err < 1e-4, `female pinned vert ${i} err=${err}`);
  }

  // 2. Repeated call with identical morphSig is a no-op
  assert.equal(updateSocketClothMorph(cState, evalFem.positions, sigFem, animEval), false);

  // 3. Apply { female: 1.0, large: 1.0 } morph while already initialized
  const prevTip = [stepped.positions[15], stepped.positions[16], stepped.positions[17]];
  const sigFemLarge = "female:1.000,large:1.000";
  const evalFemLarge = evaluateMorphedGlb(parsedGlb, { female: 1.0, large: 1.0 });
  assert.equal(updateSocketClothMorph(cState, evalFemLarge.positions, sigFemLarge, animEval), true);
  const [oldRigX, oldRigY, oldRigZ] = evalRiggedPt(evalFem.positions[15], evalFem.positions[16], evalFem.positions[17]);
  const [newRigX, newRigY, newRigZ] = evalRiggedPt(evalFemLarge.positions[15], evalFemLarge.positions[16], evalFemLarge.positions[17]);
  // Check simPos/simPrev shifted smoothly by morphed anchor delta before step
  const expectedAnchorShift = Math.hypot(newRigX - oldRigX, newRigY - oldRigY, newRigZ - oldRigZ);
  assert.ok(expectedAnchorShift > 0.04, "expected large morph to shift free tie rest anchor");
  stepped = stepSocketClothState(cState, skelDef, animEval, 1 / 60);
  for (let i = 0; i < 5; i += 1) {
    const [ex, ey, ez] = evalRiggedPt(evalFemLarge.positions[i * 3], evalFemLarge.positions[i * 3 + 1], evalFemLarge.positions[i * 3 + 2]);
    const err = Math.hypot(stepped.positions[i * 3] - ex, stepped.positions[i * 3 + 1] - ey, stepped.positions[i * 3 + 2] - ez);
    assert.ok(err < 1e-4, `female+large pinned vert ${i} err=${err}`);
  }
  const actualTipMove = Math.hypot(stepped.positions[15] - prevTip[0], stepped.positions[16] - prevTip[1], stepped.positions[17] - prevTip[2]);
  assert.ok(actualTipMove > 0.03, `free tie tip should follow morphed anchor: ${actualTipMove}`);
  const expectedEdge01 = Math.hypot(
    evalFemLarge.positions[0] - evalFemLarge.positions[3],
    evalFemLarge.positions[1] - evalFemLarge.positions[4],
    evalFemLarge.positions[2] - evalFemLarge.positions[5]
  );
  assert.ok(expectedEdge01 > 0.09);
  const expectedAnchor5 = Math.hypot(
    evalFemLarge.positions[15] - evalFemLarge.positions[12],
    evalFemLarge.positions[16] - evalFemLarge.positions[13],
    evalFemLarge.positions[17] - evalFemLarge.positions[14]
  );
  assert.ok(Math.abs(cState.anchorRestDist[cState.origToSim[5]] - expectedAnchor5) < 1e-5);

  // 4. Resetting morph back to empty signature returns pinned verts to base rest pose
  assert.equal(updateSocketClothMorph(cState, basePos, "", animEval), true);
  stepped = stepSocketClothState(cState, skelDef, animEval, 1 / 60);
  for (let i = 0; i < 5; i += 1) {
    const [ex, ey, ez] = evalRiggedPt(basePos[i * 3], basePos[i * 3 + 1], basePos[i * 3 + 2]);
    const err = Math.hypot(stepped.positions[i * 3] - ex, stepped.positions[i * 3 + 1] - ey, stepped.positions[i * 3 + 2] - ez);
    assert.ok(err < 1e-4, `reset base pinned vert ${i} err=${err}`);
  }

  // 5. Isolated Item worn preview exposes slotName, editorId, animEval, and yamlClothSim
  const wornPreviewRes = collectPreviewDraws({
    previewMode: "object",
    selectedObjectId: "synth:item_bikini",
    animTracksCache: { "synth:anim_idle": { Pelvis: [{ time_s: 0, rot_deg: [0, 5, 0] }] } },
    itemPreview: { editorId: "synth:item_bikini", showMannequin: true, female: true, viewMode: "worn" },
    catalog: {
      skeleton: skelDef,
      records: [
        {
          editor_id: "synth:item_bikini",
          record_type: "Item",
          data: {
            apparel_slot: "swimwear",
            worn_mesh_path: "meshes/outfits/synth_bikini.glb",
            cloth_sim: clothCfg,
          },
        },
        {
          editor_id: "synth:anim_idle",
          record_type: "Animation",
          data: { clip_name: "idle_breathe" },
        },
      ],
    },
  });
  const wornClothDraw = wornPreviewRes.draws.find((d) => d.meshPath === "meshes/outfits/synth_bikini.glb");
  assert.ok(wornClothDraw, "expected isolated worn preview draw");
  assert.equal(wornClothDraw.editorId, "synth:item_bikini");
  assert.equal(wornClothDraw.slotName, "swimwear");
  assert.equal(wornClothDraw.yamlClothSim?.enabled, true);
  assert.ok(wornClothDraw.animEval?.paletteFloats, "expected animEval on isolated worn preview draw");
});

test("New Base Object modal uses full-width fields and populates CORE humanoid Actor defaults", () => {
  const fem = starterTemplateFor("Actor", "synth:actor_female");
  assert.equal(fem.sex, "female");
  assert.equal(fem.scale, 1.0);
  assert.equal(fem.height_m, 1.702);
  assert.deepEqual(fem.body_morphs, { female: 1.0 });
  assert.equal(fem.skeleton_path, "meshes/actors/humanoid/skeleton.glb");
  assert.equal(fem.anim_rules_path, "meshes/actors/humanoid/animations/replacer_rules.yaml");
  assert.deepEqual(fem.body_meshes, {
    body: "meshes/actors/humanoid/body_base.glb",
    head: "meshes/actors/humanoid/heads/head_default.glb",
    eyes: "meshes/actors/humanoid/eyes/eyes_default.glb",
  });
  assert.equal(fem.body_parts?.eyes?.diffuse_map, "textures/actors/humanoid/eye_brown_d.png");
  assert.deepEqual(fem.starting_outfit, []);

  for (const rel of [
    fem.skeleton_path,
    fem.anim_rules_path,
    fem.body_meshes.body,
    fem.body_meshes.head,
    fem.body_meshes.eyes,
    fem.body_parts.eyes.diffuse_map,
  ]) {
    assert.ok(fs.existsSync(`packages/oasis/plugins/core.oesm/${rel}`), `Missing CORE asset on disk: ${rel}`);
  }

  const male = starterTemplateFor("Actor", "synth:actor_male", { sex: "male", controller: "program" });
  assert.equal(male.sex, "male");
  assert.equal(male.height_m, 1.803);
  assert.deepEqual(male.body_morphs, {});
  assert.equal(male.mind?.controller, "program");

  const makeMockEl = (tag, doc) => {
    const el = {
      tagName: String(tag).toUpperCase(),
      ownerDocument: doc,
      className: "",
      style: {},
      dataset: {},
      attributes: {},
      children: [],
      listeners: new Map(),
      _text: "",
      hidden: false,
      value: "",
      open: false,
      classList: {
        toggle(cls, force) {
          const set = new Set(String(el.className || "").split(/\s+/).filter(Boolean));
          const has = set.has(cls);
          const next = force === undefined ? !has : Boolean(force);
          if (next) set.add(cls);
          else set.delete(cls);
          el.className = [...set].join(" ");
          return next;
        },
        contains(cls) {
          return String(el.className || "").split(/\s+/).filter(Boolean).includes(cls);
        },
      },
      get textContent() {
        return this._text;
      },
      set textContent(v) {
        this._text = String(v);
      },
      setAttribute(k, v) {
        this.attributes[k] = String(v);
      },
      getAttribute(k) {
        return this.attributes[k];
      },
      addEventListener(type, fn) {
        if (!this.listeners.has(type)) this.listeners.set(type, []);
        this.listeners.get(type).push(fn);
      },
      dispatch(type, extra = {}) {
        for (const fn of this.listeners.get(type) || []) fn({ target: this, preventDefault() {}, ...extra });
      },
      append(...nodes) {
        for (const n of nodes) this.appendChild(n);
      },
      appendChild(n) {
        this.children.push(n);
        n.parentNode = this;
        return n;
      },
      replaceChildren(...nodes) {
        this.children = [];
        for (const n of nodes) this.appendChild(n);
      },
      showModal() {
        this.open = true;
      },
      close() {
        this.open = false;
      },
      querySelector(sel) {
        return this.querySelectorAll(sel)[0] || null;
      },
      querySelectorAll(sel) {
        const out = [];
        const match = (n) => {
          if (sel.startsWith(".")) return String(n.className || "").split(/\s+/).includes(sel.slice(1));
          const attrM = /^\[([^=\]]+)="([^"]+)"\]$/.exec(sel);
          if (attrM) {
            const [, attr, val] = attrM;
            const dsKey = attr.startsWith("data-")
              ? attr.slice(5).replace(/-([a-z])/g, (_m, c) => c.toUpperCase())
              : null;
            return dsKey ? n.dataset?.[dsKey] === val : n[attr] === val || n.attributes?.[attr] === val;
          }
          return String(n.tagName || "").toLowerCase() === sel.toLowerCase();
        };
        const walk = (node) => {
          for (const ch of node.children || []) {
            if (match(ch)) out.push(ch);
            walk(ch);
          }
        };
        walk(this);
        return out;
      },
    };
    return el;
  };

  const mockDoc = {
    createElement(tag) {
      return makeMockEl(tag, mockDoc);
    },
  };
  const dialogEl = makeMockEl("dialog", mockDoc);
  let createdPayload = null;

  const origDoc = globalThis.document;
  try {
    globalThis.document = mockDoc;
    syncCkModalDialog(dialogEl, {
      state: {
        activeModal: "object_create",
        createObjectCategory: "Actor",
        catalog: { active_plugin: "sanctuary.oesp", active_plugin_id: "sanctuary", records: [] },
      },
      onCreateObject: (payload) => {
        createdPayload = payload;
      },
    });
  } finally {
    globalThis.document = origDoc;
  }

  assert.equal(dialogEl.open, true);
  assert.equal(dialogEl.querySelectorAll(".oasis-ref-field").length, 0, "must not use narrow 68px .oasis-ref-field in modal");
  assert.ok(dialogEl.querySelectorAll(".oasis-modal-field").length >= 2, "expected full-width .oasis-modal-field controls");

  const catSel = dialogEl.querySelector('[data-field="create-category"]');
  const idInp = dialogEl.querySelector('[data-field="create-editor-id"]');
  const ta = dialogEl.querySelector(".oasis-code-editor");
  const actorBar = dialogEl.querySelector(".oasis-create-actor-bar");
  const femBtn = dialogEl.querySelector('[data-actor-preset="female"]');
  const maleBtn = dialogEl.querySelector('[data-actor-preset="male"]');
  const ctrlSel = dialogEl.querySelector('[data-actor-preset="controller"]');
  const createBtn = dialogEl.querySelector('[data-ck-action="confirm-create-object"]');
  assert.ok(catSel && idInp && ta && actorBar && femBtn && maleBtn && ctrlSel && createBtn);
  assert.equal(femBtn.textContent, "Female");
  assert.equal(maleBtn.textContent, "Male");
  assert.equal(actorBar.querySelectorAll(".oasis-form-pill").length, 0, "must not show non-adjustable CORE pill");

  // Switch preset from Female to Male and controller -> player
  maleBtn.dispatch("click");
  ctrlSel.value = "player";
  ctrlSel.dispatch("change");
  idInp.value = "sanctuary:actor_new_hero";
  createBtn.dispatch("click");

  assert.ok(createdPayload, "expected onCreateObject to be called");
  assert.equal(createdPayload.editor_id, "sanctuary:actor_new_hero");
  assert.equal(createdPayload.record_type, "Actor");
  assert.equal(createdPayload.data.sex, "male");
  assert.equal(createdPayload.data.height_m, 1.803);
  assert.equal(createdPayload.data.mind?.controller, "player");
  assert.equal(createdPayload.data.skeleton_path, "meshes/actors/humanoid/skeleton.glb");
  assert.equal(createdPayload.data.body_meshes?.head, "meshes/actors/humanoid/heads/head_default.glb");
});

test("Cell ceiling cutaway hides roof refs, clips shader fragments, and skips clipped ceiling triangles on pick", () => {
  // 1. Inside-room eye stays visible; outside/overhead/zoomed-out activates ceiling + near-wall cutaway
  const inside = computeCellCeilingCutaway({
    previewMode: "cell",
    eye: [1.5, 2.2, 2.0],
    camPitch: 0.25,
    camDist: 4.5,
    cellData: { bounds_m: [14, 6, 14] },
  });
  assert.deepEqual(inside, { hideCeiling: false, ceilingClipY: null, cutawayXz: [-1e6, 1e6, -1e6, 1e6] });

  const overhead = computeCellCeilingCutaway({
    previewMode: "cell",
    eye: [0.0, 5.2, 3.0],
    camPitch: 0.44,
    camDist: 9.8,
    cellData: { bounds_m: [14, 6, 14] },
  });
  assert.equal(overhead.hideCeiling, true);
  assert.equal(overhead.ceilingClipY, 4.38);
  assert.deepEqual(overhead.cutawayXz, [-1e6, 1e6, -1e6, 1e6]);

  const zoomedOutSouthWest = computeCellCeilingCutaway({
    previewMode: "cell",
    eye: [-8.2, 3.2, 8.2],
    camPitch: 0.72,
    camDist: 10.5,
    cellData: { bounds_m: [14, 6, 14], interior: true },
  });
  assert.equal(zoomedOutSouthWest.hideCeiling, true);
  assert.equal(zoomedOutSouthWest.ceilingClipY, 4.38);
  assert.ok(Math.abs(zoomedOutSouthWest.cutawayXz[0] - -6.38) < 1e-4);
  assert.equal(zoomedOutSouthWest.cutawayXz[1], 1e6);
  assert.equal(zoomedOutSouthWest.cutawayXz[2], -1e6);
  assert.ok(Math.abs(zoomedOutSouthWest.cutawayXz[3] - 6.38) < 1e-4);

  const manualHide = computeCellCeilingCutaway({
    previewMode: "cell",
    eye: [1.0, 1.5, 1.0],
    camPitch: 0.2,
    camDist: 3.0,
    activePlane: 0,
    hideAbovePlane: true,
  });
  assert.deepEqual(manualHide, { hideCeiling: true, ceilingClipY: 3.0, cutawayXz: [-1e6, 1e6, -1e6, 1e6] });

  const objectMode = computeCellCeilingCutaway({
    previewMode: "object",
    eye: [0, 12, 10],
    camPitch: 1.0,
    camDist: 15,
  });
  assert.deepEqual(objectMode, { hideCeiling: false, ceilingClipY: null, cutawayXz: [-1e6, 1e6, -1e6, 1e6] });

  // 2. collectPreviewDraws filters is_roof / building_role='roof' when hideCeiling=true
  const synthCatalog = {
    records: [
      { editor_id: "synth:floor_tile", record_type: "Prefab", data: { building_role: "floor", mesh_path: "meshes/synth_floor.glb" } },
      { editor_id: "synth:roof_slab", record_type: "Prefab", data: { building_role: "roof", mesh_path: "meshes/synth_roof.glb" } },
      { editor_id: "synth:arch_vault", record_type: "Object", data: { mesh_path: "meshes/synth_vault.glb" } },
      {
        editor_id: "synth:cell_cutaway",
        record_type: "Cell",
        data: {
          bounds_m: [14, 6, 14],
          placed_refs: [
            { ref_id: "ref_floor", base: "synth:floor_tile", position: [0, 0, 0], is_roof: false },
            { ref_id: "ref_roof", base: "synth:roof_slab", position: [0, 3, 0], is_roof: false },
            { ref_id: "ref_vault", base: "synth:arch_vault", position: [0, 4.5, 0], is_roof: true },
          ],
        },
      },
    ],
  };
  const visible = collectPreviewDraws({ catalog: synthCatalog, previewMode: "cell", activeCellId: "synth:cell_cutaway", hideCeiling: false });
  assert.deepEqual(visible.effectiveRefs.map((r) => r.ref_id), ["ref_floor", "ref_roof", "ref_vault"]);
  const culled = collectPreviewDraws({ catalog: synthCatalog, previewMode: "cell", activeCellId: "synth:cell_cutaway", hideCeiling: true });
  assert.deepEqual(culled.effectiveRefs.map((r) => r.ref_id), ["ref_floor"]);

  // 3. pickRenderedDraw skips clipped ceiling (> maxWorldY) and clipped near-wall triangles (cutawayXz)
  const mockMeshes = new Map([
    [
      "ceil::",
      {
        bounds: { min: [-2, 4.8, -2], max: [2, 5.2, 2] },
        positions: new Float32Array([-2, 5, -2, -2, 5, 2, 2, 5, 2, 2, 5, -2]),
        indices: new Uint32Array([0, 1, 2, 0, 2, 3]),
      },
    ],
    [
      "south_wall::",
      {
        bounds: { min: [-2, 0.2, 6.4], max: [2, 3.5, 7.0] },
        positions: new Float32Array([-2, 0.5, 6.7, 2, 0.5, 6.7, 2, 3.5, 6.7, -2, 3.5, 6.7]),
        indices: new Uint32Array([0, 1, 2, 0, 2, 3]),
      },
    ],
    [
      "floor::",
      {
        bounds: { min: [-2, -0.1, -2], max: [2, 0.1, 2] },
        positions: new Float32Array([-2, 0, -2, -2, 0, 2, 2, 0, 2, 2, 0, -2]),
        indices: new Uint32Array([0, 1, 2, 0, 2, 3]),
      },
    ],
  ]);
  const pickDraws = [
    { refId: "ref_roof_mesh", editorId: "synth:roof_slab", _meshKey: "ceil::", pos: [0, 0, 0], rotDeg: [0, 0, 0], scale: [1, 1, 1] },
    { refId: "ref_floor_mesh", editorId: "synth:floor_tile", _meshKey: "floor::", pos: [0, 0, 0], rotDeg: [0, 0, 0], scale: [1, 1, 1] },
  ];
  assert.equal(pickRenderedDraw([0, 10, 0], [0, -1, 0], pickDraws, mockMeshes, [], new Map(), Infinity)?.refId, "ref_roof_mesh");
  assert.equal(pickRenderedDraw([0, 10, 0], [0, -1, 0], pickDraws, mockMeshes, [], new Map(), 4.38)?.refId, "ref_floor_mesh");

  const wallPickDraws = [
    { refId: "ref_south_wall", editorId: "synth:south_wall", _meshKey: "south_wall::", pos: [0, 0, 0], rotDeg: [0, 0, 0], scale: [1, 1, 1] },
    { refId: "ref_floor_mesh", editorId: "synth:floor_tile", _meshKey: "floor::", pos: [0, 0, 0], rotDeg: [0, 0, 0], scale: [1, 1, 1] },
  ];
  assert.equal(pickRenderedDraw([0, 3.0, 9.0], [0, -0.35, -1.0], wallPickDraws, mockMeshes, [], new Map(), 4.38, [-1e6, 1e6, -1e6, 1e6])?.refId, "ref_south_wall");
  assert.equal(pickRenderedDraw([0, 3.0, 9.0], [0, -0.35, -1.0], wallPickDraws, mockMeshes, [], new Map(), 4.38, [-1e6, 1e6, -1e6, 6.38])?.refId, "ref_floor_mesh");

  // 4. ELEMENTAL_PBR_WGSL includes cutaway_xz, guarded tangent orthogonalization, and post-fs_shade clip discard
  assert.ok(ELEMENTAL_PBR_WGSL.includes("cutaway_xz: vec4<f32>"));
  assert.ok(ELEMENTAL_PBR_WGSL.includes("var t_orth = raw_t - N * dot(N, raw_t);"), "missing guarded tangent orthogonalization");
  const fsMainIdx = ELEMENTAL_PBR_WGSL.indexOf("fn fs_main(");
  const fsCutoutIdx = ELEMENTAL_PBR_WGSL.indexOf("fn fs_cutout(");
  assert.ok(fsMainIdx > 0 && fsCutoutIdx > fsMainIdx);
  const mainBody = ELEMENTAL_PBR_WGSL.slice(fsMainIdx, fsCutoutIdx);
  const cutoutBody = ELEMENTAL_PBR_WGSL.slice(fsCutoutIdx);
  for (const body of [mainBody, cutoutBody]) {
    assert.ok(body.includes("fs_shade(in)"), "clip check must follow fs_shade uniform control flow");
    assert.ok(body.includes("frame.fx_flags.z > 1.5"), "missing ceiling clip threshold check");
    assert.ok(body.includes("frame.cutaway_xz"), "missing near-wall cutaway_xz check");
    assert.ok(body.includes("discard;"), "missing discard in fragment entry");
  }

  // 5. parseGlb computes orthogonal fallback tangents when TANGENT attribute is omitted (including ±X normals)
  const posArr = new Float32Array([0, 0, 0, 0, 1, 0, 0, 0, 1]);
  const nrmArr = new Float32Array([-1, 0, 0, -1, 0, 0, 1, 0, 0]);
  const idxArr = new Uint16Array([0, 1, 2]);
  const binChunk = Buffer.concat([Buffer.from(posArr.buffer), Buffer.from(nrmArr.buffer), Buffer.from(idxArr.buffer)]);
  const binPad = (4 - (binChunk.length % 4)) % 4;
  const paddedBin = Buffer.concat([binChunk, Buffer.alloc(binPad)]);
  const gltfJson = JSON.stringify({
    asset: { version: "2.0" },
    buffers: [{ byteLength: paddedBin.length }],
    bufferViews: [
      { buffer: 0, byteOffset: 0, byteLength: posArr.byteLength },
      { buffer: 0, byteOffset: posArr.byteLength, byteLength: nrmArr.byteLength },
      { buffer: 0, byteOffset: posArr.byteLength + nrmArr.byteLength, byteLength: idxArr.byteLength },
    ],
    accessors: [
      { bufferView: 0, componentType: 5126, count: 3, type: "VEC3", min: [0, 0, 0], max: [0, 1, 1] },
      { bufferView: 1, componentType: 5126, count: 3, type: "VEC3" },
      { bufferView: 2, componentType: 5123, count: 3, type: "SCALAR" },
    ],
    meshes: [{ primitives: [{ attributes: { POSITION: 0, NORMAL: 1 }, indices: 2 }] }],
    nodes: [{ mesh: 0 }],
    scenes: [{ nodes: [0] }],
    scene: 0,
  });
  const jsonBuf = Buffer.from(gltfJson, "utf8");
  const jsonPad = (4 - (jsonBuf.length % 4)) % 4;
  const paddedJson = Buffer.concat([jsonBuf, Buffer.alloc(jsonPad, 0x20)]);
  const totalLen = 12 + 8 + paddedJson.length + 8 + paddedBin.length;
  const glbBuf = Buffer.alloc(totalLen);
  glbBuf.write("glTF", 0, 4, "ascii");
  glbBuf.writeUInt32LE(2, 4);
  glbBuf.writeUInt32LE(totalLen, 8);
  glbBuf.writeUInt32LE(paddedJson.length, 12);
  glbBuf.writeUInt32LE(0x4e4f534a, 16);
  paddedJson.copy(glbBuf, 20);
  const binHdrOff = 20 + paddedJson.length;
  glbBuf.writeUInt32LE(paddedBin.length, binHdrOff);
  glbBuf.writeUInt32LE(0x004e4942, binHdrOff + 4);
  paddedBin.copy(glbBuf, binHdrOff + 8);
  const parsedNoTan = parseGlb(glbBuf.buffer.slice(glbBuf.byteOffset, glbBuf.byteOffset + glbBuf.byteLength));
  for (let i = 0; i < 3; i += 1) {
    const nx = parsedNoTan.normals[i * 3];
    const ny = parsedNoTan.normals[i * 3 + 1];
    const nz = parsedNoTan.normals[i * 3 + 2];
    const tx = parsedNoTan.tangents[i * 4];
    const ty = parsedNoTan.tangents[i * 4 + 1];
    const tz = parsedNoTan.tangents[i * 4 + 2];
    const dot = nx * tx + ny * ty + nz * tz;
    assert.ok(Math.abs(dot) < 1e-4, `tangent[${i}] parallel to ±X normal: dot=${dot}`);
    assert.ok(Math.abs(Math.hypot(tx, ty, tz) - 1.0) < 1e-4);
  }
});
