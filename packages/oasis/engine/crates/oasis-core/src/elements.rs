use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;

pub const MAX_ELEMENTS: usize = 32;

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ElementDef {
    pub index: u8,
    pub symbol: String,
    pub name: String,
    pub category: String,
    pub density_kg_m3: f32,
    pub melt_c: Option<f32>,
    pub boil_or_ignite_c: Option<f32>,
    pub thermal_conductivity: f32,
    pub base_albedo_rgb: [f32; 3],
    pub metallic: f32,
    pub roughness: f32,
    pub subsurface: f32,
    pub luminescence: f32,
    pub thin_film_iridescence: f32,
    pub oxidizes: bool,
    pub pyrolyzes_to: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ElementsFile {
    pub schema_version: u32,
    pub genesis_ambient_kg: BTreeMap<String, u64>,
    pub elements: Vec<ElementDef>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ElementTable {
    pub elements: Vec<ElementDef>,
    pub genesis_ambient_kg: BTreeMap<String, u64>,
    symbol_to_index: BTreeMap<String, usize>,
}

impl ElementTable {
    pub fn from_file_spec(spec: ElementsFile) -> Result<Self, String> {
        if spec.elements.is_empty() || spec.elements.len() > MAX_ELEMENTS {
            return Err(format!(
                "Element table must define 1..={MAX_ELEMENTS} elements, got {}",
                spec.elements.len()
            ));
        }

        let mut symbol_to_index = BTreeMap::new();
        for (expected_idx, el) in spec.elements.iter().enumerate() {
            if el.index as usize != expected_idx {
                return Err(format!(
                    "Element '{}' has non-contiguous index {} (expected {})",
                    el.symbol, el.index, expected_idx
                ));
            }
            if symbol_to_index.insert(el.symbol.clone(), expected_idx).is_some() {
                return Err(format!("Duplicate element symbol '{}'", el.symbol));
            }
            if el.density_kg_m3 <= 0.0 || !el.density_kg_m3.is_finite() {
                return Err(format!(
                    "E_PBR_BOUNDS: Element '{}' density_kg_m3 must be > 0",
                    el.symbol
                ));
            }
            for (ch_idx, ch) in el.base_albedo_rgb.iter().enumerate() {
                if !(*ch >= 0.0 && *ch <= 1.0) {
                    return Err(format!(
                        "E_PBR_BOUNDS: Element '{}' albedo[{}]={} outside 0..=1",
                        el.symbol, ch_idx, ch
                    ));
                }
            }
            for (name, val) in [
                ("metallic", el.metallic),
                ("roughness", el.roughness),
                ("subsurface", el.subsurface),
                ("thin_film_iridescence", el.thin_film_iridescence),
            ] {
                if !(val >= 0.0 && val <= 1.0) {
                    return Err(format!(
                        "E_PBR_BOUNDS: Element '{}' {}={} outside 0..=1",
                        el.symbol, name, val
                    ));
                }
            }
            if el.luminescence < 0.0 || !el.luminescence.is_finite() {
                return Err(format!(
                    "E_PBR_BOUNDS: Element '{}' luminescence={} must be >= 0",
                    el.symbol, el.luminescence
                ));
            }
        }

        for el in &spec.elements {
            if let Some(target) = &el.pyrolyzes_to {
                if !symbol_to_index.contains_key(target) {
                    return Err(format!(
                        "E_ELEMENT_UNKNOWN: Element '{}' pyrolyzes_to unknown element '{}'",
                        el.symbol, target
                    ));
                }
            }
        }

        for sym in spec.genesis_ambient_kg.keys() {
            if !symbol_to_index.contains_key(sym) {
                return Err(format!(
                    "E_ELEMENT_UNKNOWN: genesis_ambient_kg references unknown element '{sym}'"
                ));
            }
        }

        Ok(Self {
            elements: spec.elements,
            genesis_ambient_kg: spec.genesis_ambient_kg,
            symbol_to_index,
        })
    }

    pub fn index_of(&self, symbol: &str) -> Option<usize> {
        self.symbol_to_index.get(symbol).copied()
    }

    pub fn get(&self, index: usize) -> Option<&ElementDef> {
        self.elements.get(index)
    }

    pub fn len(&self) -> usize {
        self.elements.len()
    }

    pub fn is_empty(&self) -> bool {
        self.elements.is_empty()
    }
}
