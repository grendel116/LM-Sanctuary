use crate::elements::{ElementTable, MAX_ELEMENTS};
use serde::{Deserialize, Serialize};
use std::fmt;

pub const MG_PER_KG: u64 = 1_000_000;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum PoolBucket {
    Ambient = 0,
    Build = 1,
    Bound = 2,
    Waste = 3,
}

impl PoolBucket {
    pub const ALL: [PoolBucket; 4] = [
        PoolBucket::Ambient,
        PoolBucket::Build,
        PoolBucket::Bound,
        PoolBucket::Waste,
    ];

    pub fn as_index(self) -> usize {
        self as usize
    }

    pub fn label(self) -> &'static str {
        match self {
            Self::Ambient => "Ambient",
            Self::Build => "Build",
            Self::Bound => "Bound",
            Self::Waste => "Waste",
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum PoolError {
    InvalidElementIndex { index: usize, max: usize },
    InsufficientPoolMass {
        symbol: String,
        bucket: PoolBucket,
        requested_mg: u64,
        available_mg: u64,
    },
    Overflow { symbol: String },
}

impl fmt::Display for PoolError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::InvalidElementIndex { index, max } => {
                write!(f, "Element index {index} out of bounds (max {max})")
            }
            Self::InsufficientPoolMass {
                symbol,
                bucket,
                requested_mg,
                available_mg,
            } => write!(
                f,
                "Insufficient '{}' mass in {} pool: requested {} mg, available {} mg",
                symbol,
                bucket.label(),
                requested_mg,
                available_mg
            ),
            Self::Overflow { symbol } => {
                write!(f, "Mass overflow for element '{symbol}'")
            }
        }
    }
}

impl std::error::Error for PoolError {}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct PoolTransferEvent {
    pub element: String,
    pub from: PoolBucket,
    pub to: PoolBucket,
    pub amount_mg: u64,
    pub reason: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ElementPoolAudit {
    pub symbol: String,
    pub genesis_mg: u64,
    pub ambient_mg: u64,
    pub build_mg: u64,
    pub bound_mg: u64,
    pub waste_mg: u64,
    pub total_mg: u64,
    pub delta_mg: i128,
    pub conserved: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct PoolAuditReport {
    pub all_conserved: bool,
    pub total_delta_mg: i128,
    pub elements: Vec<ElementPoolAudit>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ResourcePools {
    pub element_count: usize,
    pub symbols: Vec<String>,
    pub genesis_mg: Vec<u64>,
    pub buckets_mg: [Vec<u64>; 4],
    pub transfer_count: u64,
    pub recent_transfers: Vec<PoolTransferEvent>,
}

impl ResourcePools {
    pub fn from_elements(table: &ElementTable) -> Result<Self, PoolError> {
        let count = table.len().min(MAX_ELEMENTS);
        let mut symbols = Vec::with_capacity(count);
        let mut genesis_mg = vec![0u64; count];
        let mut ambient = vec![0u64; count];
        let build = vec![0u64; count];
        let bound = vec![0u64; count];
        let waste = vec![0u64; count];

        for (i, el) in table.elements.iter().take(count).enumerate() {
            symbols.push(el.symbol.clone());
            let kg = table.genesis_ambient_kg.get(&el.symbol).copied().unwrap_or(0);
            let mg = kg
                .checked_mul(MG_PER_KG)
                .ok_or_else(|| PoolError::Overflow {
                    symbol: el.symbol.clone(),
                })?;
            genesis_mg[i] = mg;
            ambient[i] = mg;
        }

        Ok(Self {
            element_count: count,
            symbols,
            genesis_mg,
            buckets_mg: [ambient, build, bound, waste],
            transfer_count: 0,
            recent_transfers: Vec::new(),
        })
    }

    pub fn transfer(
        &mut self,
        element_idx: usize,
        from: PoolBucket,
        to: PoolBucket,
        amount_mg: u64,
        reason: &str,
    ) -> Result<(), PoolError> {
        if element_idx >= self.element_count {
            return Err(PoolError::InvalidElementIndex {
                index: element_idx,
                max: self.element_count,
            });
        }
        if amount_mg == 0 || from == to {
            return Ok(());
        }

        let from_idx = from.as_index();
        let to_idx = to.as_index();
        let available = self.buckets_mg[from_idx][element_idx];
        if amount_mg > available {
            return Err(PoolError::InsufficientPoolMass {
                symbol: self.symbols[element_idx].clone(),
                bucket: from,
                requested_mg: amount_mg,
                available_mg: available,
            });
        }

        let next_to = self.buckets_mg[to_idx][element_idx]
            .checked_add(amount_mg)
            .ok_or_else(|| PoolError::Overflow {
                symbol: self.symbols[element_idx].clone(),
            })?;

        self.buckets_mg[from_idx][element_idx] = available - amount_mg;
        self.buckets_mg[to_idx][element_idx] = next_to;
        self.transfer_count += 1;

        if self.recent_transfers.len() >= 64 {
            self.recent_transfers.remove(0);
        }
        self.recent_transfers.push(PoolTransferEvent {
            element: self.symbols[element_idx].clone(),
            from,
            to,
            amount_mg,
            reason: reason.to_string(),
        });

        Ok(())
    }

    pub fn audit(&self) -> PoolAuditReport {
        let mut elements = Vec::with_capacity(self.element_count);
        let mut all_conserved = true;
        let mut total_delta_mg: i128 = 0;

        for i in 0..self.element_count {
            let ambient_mg = self.buckets_mg[0][i];
            let build_mg = self.buckets_mg[1][i];
            let bound_mg = self.buckets_mg[2][i];
            let waste_mg = self.buckets_mg[3][i];
            let genesis_mg = self.genesis_mg[i];
            let total_mg = ambient_mg
                .saturating_add(build_mg)
                .saturating_add(bound_mg)
                .saturating_add(waste_mg);
            let delta_mg = (ambient_mg as i128)
                + (build_mg as i128)
                + (bound_mg as i128)
                + (waste_mg as i128)
                - (genesis_mg as i128);
            let conserved = delta_mg == 0;
            if !conserved {
                all_conserved = false;
            }
            total_delta_mg += delta_mg;
            elements.push(ElementPoolAudit {
                symbol: self.symbols[i].clone(),
                genesis_mg,
                ambient_mg,
                build_mg,
                bound_mg,
                waste_mg,
                total_mg,
                delta_mg,
                conserved,
            });
        }

        PoolAuditReport {
            all_conserved,
            total_delta_mg,
            elements,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::elements::{ElementDef, ElementsFile};
    use std::collections::BTreeMap;

    fn sample_table() -> ElementTable {
        let mut genesis = BTreeMap::new();
        genesis.insert("Fe".to_string(), 100);
        let spec = ElementsFile {
            schema_version: 1,
            genesis_ambient_kg: genesis,
            elements: vec![ElementDef {
                index: 0,
                symbol: "Fe".to_string(),
                name: "Iron".to_string(),
                category: "Metal".to_string(),
                density_kg_m3: 7870.0,
                melt_c: Some(1538.0),
                boil_or_ignite_c: None,
                thermal_conductivity: 80.0,
                base_albedo_rgb: [0.56, 0.57, 0.58],
                metallic: 1.0,
                roughness: 0.35,
                subsurface: 0.0,
                luminescence: 0.0,
                thin_film_iridescence: 0.0,
                oxidizes: true,
                pyrolyzes_to: None,
            }],
        };
        ElementTable::from_file_spec(spec).unwrap()
    }

    #[test]
    fn pools_conserve_exact_milligrams_and_fail_loud_on_underflow() {
        let table = sample_table();
        let mut pools = ResourcePools::from_elements(&table).unwrap();
        pools
            .transfer(0, PoolBucket::Ambient, PoolBucket::Build, 4_200_000, "spawn_prop")
            .unwrap();
        pools
            .transfer(0, PoolBucket::Build, PoolBucket::Waste, 120_000, "scrap")
            .unwrap();

        let report = pools.audit();
        assert!(report.all_conserved);
        assert_eq!(report.total_delta_mg, 0);

        let err = pools
            .transfer(0, PoolBucket::Build, PoolBucket::Bound, 99_999_999, "overdraw")
            .unwrap_err();
        assert!(matches!(err, PoolError::InsufficientPoolMass { .. }));
    }
}
