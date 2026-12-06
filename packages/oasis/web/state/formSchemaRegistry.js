// Unified Form Schema Registry — single source of truth for Oasis Builder
// Object Window groups, placeability traits, starter JSON templates, and
// live code-first teaching diagnostics.

export const TREE_GROUPS = [
  {
    id: 'Actors',
    label: 'Actors',
    children: ['Actor', 'Monster', 'Skeleton', 'Physics', 'Animation'],
  },
  {
    id: 'Items',
    label: 'Items',
    children: ['Weapon', 'Armor', 'Potion', 'Book', 'Ammo'],
  },
  {
    id: 'Audio',
    label: 'Audio',
    children: ['Soundscape', 'Sound'],
  },
  {
    id: 'Objects',
    label: 'Objects',
    children: ['Object', 'Prefab', 'Light'],
  },
  {
    id: 'World',
    label: 'World',
    children: ['Cell', 'Weather', 'Grade', 'Wind'],
  },
  {
    id: 'Effects',
    label: 'Effects',
    children: ['Particle', 'Substance', 'Shader'],
  },
  {
    id: 'Codex',
    label: 'Codex',
    children: ['Article', 'Map', 'Board'],
  },
];

export const PLACEABLE_RECORD_TYPES = new Set([
  'Item',
  'Object',
  'Actor',
  'Monster',
  'Light',
  'Prefab',
  'Particle',
]);

export const CREATE_CATEGORIES = [
  'Object',
  'Prefab',
  'Weapon',
  'Armor',
  'Potion',
  'Book',
  'Ammo',
  'Light',
  'Actor',
  'Monster',
  'Skeleton',
  'Physics',
  'Animation',
  'Particle',
  'Substance',
  'Soundscape',
  'Sound',
  'Weather',
  'Grade',
  'Wind',
  'Shader',
  'Article',
  'Map',
  'Board',
];

const f = (key, type, doc, opts = {}) => ({ key, type, doc, ...opts });

export const FORM_SCHEMAS = {
  Particle: {
    summary: 'Unified gravity- and collision-aware particle/fluid emitter (no Basins needed).',
    template: {
      definition: {
        emission_rate_hz: 24.0,
        lifetime_s: 1.2,
        initial_velocity_mps: [0.0, 1.5, 0.0],
        velocity_spread_mps: [0.4, 0.3, 0.4],
        acceleration_mps2: [0.0, 0.0, 0.0],
        size_start_m: 0.04,
        size_end_m: 0.015,
        color_start_rgba: [0.65, 0.85, 1.0, 0.85],
        color_end_rgba: [0.85, 0.95, 1.0, 0.0],
        emissive: 0.1,
        temperature_k: 294.15,
        collision_policy: 'collide',
        gravity_scale: 1.0,
        restitution: 0.25,
        friction: 0.5,
        drag: 0.15,
        particle_radius_m: 0.02,
        substance: null,
        impact_emitter: null,
        max_particles: 64,
      },
    },
    fields: [
      f('definition', 'object', 'Emitter definition block', { required: true }),
      f('definition.collision_policy', 'enum', 'World/entity collision mode', { enumValues: ['none', 'collide', 'kill_on_hit', 'stick'] }),
      f('definition.gravity_scale', 'number', 'Gravity multiplier (1.0 = 9.81 m/s^2 down)'),
      f('definition.restitution', 'number', 'Bounce elasticity (0..1)'),
      f('definition.friction', 'number', 'Surface slide damping (0..1)'),
      f('definition.substance', 'form_ref', 'Optional Substance form', { refType: 'Substance' }),
      f('definition.impact_emitter', 'form_ref', 'Sub-emitter on KillOnHit', { refType: 'Particle' }),
    ],
  },
  Sound: {
    summary: 'One-shot 3D attenuated WAV sound effect grouped by category.',
    template: {
      clip_path: 'sound/effects/barefoot_slap.wav',
      pitch_jitter: 0.08,
      max_distance_m: 14.0,
      volume: 0.7,
      category: 'footstep',
    },
    fields: [
      f('clip_path', 'string', 'VFS path to .wav file', { required: true }),
      f('pitch_jitter', 'number', 'Random pitch variation (0..0.5)'),
      f('max_distance_m', 'number', '3D attenuation cutoff in meters', { required: true }),
      f('volume', 'number', 'Base gain (0..1)', { required: true }),
      f('category', 'string', 'Category bucket (footstep, wade, door_open, ...)', { required: true }),
    ],
  },
  Soundscape: {
    summary: 'Cell background ambient + looping music tracks with crossfade.',
    template: {
      ambient_clip_path: 'sound/ambience/pool_water.wav',
      music_clip_path: null,
      volume: 0.55,
      crossfade_s: 2.0,
    },
    fields: [
      f('ambient_clip_path', 'string', 'Optional looping ambience .wav path'),
      f('music_clip_path', 'string', 'Optional looping music .wav path'),
      f('volume', 'number', 'Master soundscape volume (0..1)'),
      f('crossfade_s', 'number', 'Crossfade duration in seconds'),
    ],
  },
  Substance: {
    summary: 'Element-conserving physical material (fluid or granular) referenced by Particles.',
    template: {
      definition: {
        state: 'fluid',
        density_kg_m3: 1000.0,
        color_rgba: [0.3, 0.65, 0.9, 0.8],
        particle_radius_m: 0.02,
        material_mg_per_liter: { H2O: 1000000 },
        viscosity_pa_s: 0.001,
        surface_tension_n_m: 0.072,
      },
    },
    fields: [
      f('definition', 'object', 'Substance physical properties', { required: true }),
    ],
  },
  Wind: {
    summary: 'Foliage and cloth wind gust parameters.',
    template: {
      mesh_archetype: 'foliage',
      bend_sensitivity: 0.6,
      trunk_gust_influence: 0.2,
      transient_wind_influence: 0.8,
      leaf_transient_flutter_max: 0.35,
    },
    fields: [
      f('mesh_archetype', 'string', 'Target mesh archetype', { required: true }),
      f('bend_sensitivity', 'number', 'Primary sway sensitivity', { required: true }),
    ],
  },
  Weather: {
    summary: 'Atmosphere scattering, precipitation, and wind speed settings.',
    template: { sky_rayleigh: 0.45, sky_mie: 0.18, precipitation_rate: 0.0, wind_speed_mps: 1.2, gust_variance: 0.25 },
    fields: [
      f('sky_rayleigh', 'number', 'Rayleigh scatter', { required: true }),
      f('sky_mie', 'number', 'Mie haze', { required: true }),
      f('wind_speed_mps', 'number', 'Wind speed m/s', { required: true }),
    ],
  },
  Grade: {
    summary: 'Color grading, bloom, fog, and ambient light profile.',
    template: { exposure: 1.0, bloom_threshold: 0.95, bloom_intensity: 0.42, fog_density: 0.014, ambient_rgb: [0.02, 0.024, 0.04], accent_rgb: [0.66, 0.33, 0.97], contrast: 1.06 },
    fields: [
      f('exposure', 'number', 'Tone-mapper exposure', { required: true }),
      f('contrast', 'number', 'Post contrast', { required: true }),
    ],
  },
  Shader: {
    summary: 'Toggle and tune a WGSL shader feature.',
    template: { feature: 'custom_feature', enabled: true, settings: {} },
    fields: [
      f('feature', 'string', 'Shader feature key', { required: true }),
      f('enabled', 'boolean', 'Feature enabled', { required: true }),
    ],
  },
  Monster: {
    summary: 'Spawnable creature definition.',
    template: { display_name: 'Sanctuary Wisp', max_hp: 40, speed_mps: 2.4 },
    fields: [f('display_name', 'string', 'Creature name', { required: true })],
  },
  Skeleton: {
    summary: 'Rig bone hierarchy definition.',
    template: { display_name: 'Custom Skeleton', skeleton_path: 'meshes/actors/humanoid/skeleton.yaml' },
    fields: [f('skeleton_path', 'string', 'VFS path to skeleton.yaml', { required: true })],
  },
  Physics: {
    summary: 'XPBD softbody, wing, and cloth simulation parameters.',
    template: {
      display_name: 'Body Physics',
      schema_version: 1,
      clothed_multipliers: { amplitude_scale: 0.56, stiffness_scale: 1.52, damping_scale: 1.24 },
      regions: {},
      morph_scores: {},
      anatomy_chain: { spring_stiffness: 60.0, damping: 6.0, gravity_y: -9.81, buoyancy_acc: 9.81 },
      wings: { spring_stiffness: 40.0, damping: 4.5, gravity_y: -2.0, flutter_hz: 5.2, flutter_amp_m: 0.04 },
      cloth: { spring_stiffness: 55.0, damping: 5.0, wet_damping: 9.0, gravity_y: -9.81, wet_gravity_y: -11.0, wind_gain: 0.25 },
    },
    fields: [
      f('display_name', 'string', 'Display name in Object Window'),
      f('schema_version', 'number', 'Schema version (1)', { required: true }),
    ],
  },
  Article: {
    summary: 'Structured Codex lore/note article with visibility-scoped blocks.',
    template: {
      display_name: 'New Codex Article',
      codex_id: '',
      summary: '',
      tags: [],
      blocks: [
        { id: 'intro', kind: 'paragraph', text: '', mentions: [], visibility: ['player'] },
      ],
    },
    fields: [
      f('display_name', 'string', 'Article title'),
      f('codex_id', 'string', 'Optional linked Codex ID'),
      f('summary', 'string', 'Short article summary'),
    ],
  },
  Map: {
    summary: 'Cell atlas map with world-meter bounds and interactive Codex pins.',
    template: {
      display_name: 'Cell Atlas Map',
      cell_id: '',
      image_path: '',
      bounds_world_m: [-16, -16, 16, 16],
      pins: [],
    },
    fields: [
      f('display_name', 'string', 'Map display title'),
      f('cell_id', 'form_ref', 'Covered Cell editor_id', { refType: 'Cell' }),
      f('image_path', 'string', 'Optional VFS map image path'),
    ],
  },
  Board: {
    summary: 'Visual investigation/relationship board with nodes and edges.',
    template: {
      display_name: 'New Investigation Board',
      nodes: [],
      edges: [],
    },
    fields: [
      f('display_name', 'string', 'Board display title'),
    ],
  },
};

export function getFormSchema(recordType) {
  return FORM_SCHEMAS[recordType] || null;
}

export function validateFormData(recordType, data, catalogRecords = []) {
  const errors = [];
  const warnings = [];
  if (!data || typeof data !== 'object' || Array.isArray(data)) {
    return { ok: false, errors: ['Root JSON must be an object {...}.'], warnings };
  }
  const schema = FORM_SCHEMAS[recordType];
  if (!schema) {
    return { ok: true, errors, warnings };
  }
  const byId = new Map(catalogRecords.map((r) => [r.editor_id, r]));
  for (const field of schema.fields) {
    if (field.key.includes('.')) continue;
    const val = data[field.key];
    if (field.required && (val === undefined || val === null || val === '')) {
      errors.push(`Missing required field "${field.key}" (${field.type}).`);
      continue;
    }
    if (val === undefined || val === null) continue;
    if (field.type === 'enum' && field.enumValues && !field.enumValues.includes(val)) {
      errors.push(`"${field.key}" must be one of: ${field.enumValues.join(', ')}.`);
    }
    if (field.type === 'form_ref' && typeof val === 'string' && val.trim() && byId.size > 0) {
      const target = byId.get(val);
      if (!target) {
        warnings.push(`"${field.key}" references unknown Form "${val}".`);
      } else if (field.refType && target.record_type !== field.refType) {
        warnings.push(`"${field.key}" expects ${field.refType}, got ${target.record_type}.`);
      }
    }
  }
  return { ok: errors.length === 0, errors, warnings };
}
