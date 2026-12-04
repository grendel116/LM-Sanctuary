use serde::{Deserialize, Serialize};
use std::fmt;

/// Deterministic 32-bit FormID with Oasis Builder / OasisVfs full, light, and dynamic namespaces.
#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash, Serialize, Deserialize)]
pub struct FormId(pub u32);

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum FormIdError {
    NullFormId,
    FullSlotOutOfRange { slot: u8 },
    FullLocalIdOutOfRange { local_id: u32 },
    LightSlotOutOfRange { light_slot: u16 },
    LightLocalIdOutOfRange { local_id: u32 },
    DynamicIdOutOfRange { seq: u32 },
    InvalidHexFormat { raw: String },
}

impl fmt::Display for FormIdError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::NullFormId => write!(f, "FormID 0x00000000 (NULL_FORM) is forbidden"),
            Self::FullSlotOutOfRange { slot } => {
                write!(f, "Full plugin slot 0x{slot:02X} exceeds maximum 0xFD")
            }
            Self::FullLocalIdOutOfRange { local_id } => {
                write!(f, "Full local_id 0x{local_id:06X} must be within 0x000001..=0xFFFFFF")
            }
            Self::LightSlotOutOfRange { light_slot } => {
                write!(f, "Light plugin slot 0x{light_slot:03X} exceeds maximum 0xFFF")
            }
            Self::LightLocalIdOutOfRange { local_id } => {
                write!(
                    f,
                    "Light local_id 0x{local_id:X} exceeds 12-bit light ceiling (0x001..=0xFFF)"
                )
            }
            Self::DynamicIdOutOfRange { seq } => {
                write!(f, "Dynamic FormID sequence 0x{seq:X} must be within 0x000001..=0xFFFFFF")
            }
            Self::InvalidHexFormat { raw } => {
                write!(f, "Invalid FormID hex string '{raw}'")
            }
        }
    }
}

impl std::error::Error for FormIdError {}

impl FormId {
    pub const NULL: FormId = FormId(0);

    pub fn require_non_null(self) -> Result<Self, FormIdError> {
        if self.0 == 0 {
            Err(FormIdError::NullFormId)
        } else {
            Ok(self)
        }
    }

    pub fn new_full(slot: u8, local_id: u32) -> Result<Self, FormIdError> {
        if slot > 0xFD {
            return Err(FormIdError::FullSlotOutOfRange { slot });
        }
        if local_id == 0 || local_id > 0x00FF_FFFF {
            return Err(FormIdError::FullLocalIdOutOfRange { local_id });
        }
        Ok(FormId(((slot as u32) << 24) | local_id))
    }

    pub fn new_light(light_slot: u16, local_id: u32) -> Result<Self, FormIdError> {
        if light_slot > 0x0FFF {
            return Err(FormIdError::LightSlotOutOfRange { light_slot });
        }
        if local_id == 0 || local_id > 0x0FFF {
            return Err(FormIdError::LightLocalIdOutOfRange { local_id });
        }
        Ok(FormId(0xFE00_0000 | ((light_slot as u32) << 12) | local_id))
    }

    pub fn new_dynamic(seq: u32) -> Result<Self, FormIdError> {
        if seq == 0 || seq > 0x00FF_FFFF {
            return Err(FormIdError::DynamicIdOutOfRange { seq });
        }
        Ok(FormId(0xFF00_0000 | seq))
    }

    pub fn from_hex_str(raw: &str) -> Result<Self, FormIdError> {
        let trimmed = raw.trim();
        let hex = trimmed
            .strip_prefix("0x")
            .or_else(|| trimmed.strip_prefix("0X"))
            .unwrap_or(trimmed);
        let parsed = u32::from_str_radix(hex, 16).map_err(|_| FormIdError::InvalidHexFormat {
            raw: raw.to_string(),
        })?;
        FormId(parsed).require_non_null()
    }

    pub fn is_light(self) -> bool {
        (self.0 >> 24) == 0xFE
    }

    pub fn is_dynamic(self) -> bool {
        (self.0 >> 24) == 0xFF
    }

    pub fn full_slot(self) -> Option<u8> {
        let prefix = (self.0 >> 24) as u8;
        if prefix <= 0xFD && self.0 != 0 {
            Some(prefix)
        } else {
            None
        }
    }

    pub fn light_slot(self) -> Option<u16> {
        if self.is_light() {
            Some(((self.0 >> 12) & 0x0FFF) as u16)
        } else {
            None
        }
    }

    pub fn local_id(self) -> u32 {
        if self.is_light() {
            self.0 & 0x0FFF
        } else {
            self.0 & 0x00FF_FFFF
        }
    }

    pub fn to_hex_string(self) -> String {
        format!("0x{:08X}", self.0)
    }
}

impl fmt::Debug for FormId {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "FormId(0x{:08X})", self.0)
    }
}

impl fmt::Display for FormId {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "0x{:08X}", self.0)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn full_and_light_form_ids_encode_cleanly() {
        let full = FormId::new_full(0x01, 0x000100).unwrap();
        assert!(!full.is_light());
        assert_eq!(full.full_slot(), Some(1));
        assert_eq!(full.local_id(), 0x100);
        assert_eq!(full.to_hex_string(), "0x01000100");

        let light = FormId::new_light(0x005, 0x0ABC).unwrap();
        assert!(light.is_light());
        assert_eq!(light.light_slot(), Some(5));
        assert_eq!(light.local_id(), 0xABC);
        assert_eq!(light.to_hex_string(), "0xFE005ABC");
    }

    #[test]
    fn rejects_null_and_light_overflow() {
        assert_eq!(FormId::NULL.require_non_null(), Err(FormIdError::NullFormId));
        assert_eq!(
            FormId::new_light(0, 0x1000),
            Err(FormIdError::LightLocalIdOutOfRange { local_id: 0x1000 })
        );
        assert_eq!(
            FormId::new_full(0xFE, 1),
            Err(FormIdError::FullSlotOutOfRange { slot: 0xFE })
        );
    }
}
