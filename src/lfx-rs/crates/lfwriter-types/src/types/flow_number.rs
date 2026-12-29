//! [`FlowNumber`]: this crate's
//! representation of a deserialized
//! number from a flow json.
//!
//! When deserializing
//! JSON text, every integer
//! that is greater than [`u64::MAX`]
//! or less than [`i64::MIN`]
//! is decoded as [`f64`].
//! So they can lose precision.
//!
//! OTOH, When decoding from
//! Python ints, every integer
//! that is greater than [`u64::MAX`]
//! or less than [`i64::MIN`] is rejected.
//! This resembles orjson's behavior
//! which is already used throughout Langflow.

/// representation of a JSON number
#[derive(Debug, Clone)]
pub enum FlowNumber {
    /// default for positive
    /// and negative integers
    Int(i64),
    /// used for
    /// positive integers
    /// larger than `i64::MAX`.
    Uint(u64),
    /// floating point numbers and NaNs
    Float(f64),
}

impl PartialEq for FlowNumber {
    fn eq(&self, other: &Self) -> bool {
        match (self, other) {
            (Self::Int(a), Self::Int(b)) => a == b,
            (Self::Uint(a), Self::Uint(b)) => a == b,
            (Self::Float(a), Self::Float(b)) if a.is_nan() => b.is_nan(),
            (Self::Float(a), Self::Float(b)) => a == b && a.signum() == b.signum(),
            _ => false,
        }
    }
}

/// We treat all NaNs as equal in `PartialEq`, so equality is reflexive.
impl Eq for FlowNumber {}

impl FlowNumber {
    /// A double as a number.
    #[must_use]
    pub fn from_f64(value: f64) -> FlowNumber {
        Self::Float(value)
    }

    /// The number as an `i64`, when stored as [`Self::Int`].
    #[must_use]
    pub fn as_i64(&self) -> Option<i64> {
        match *self {
            Self::Int(int) => Some(int),
            Self::Uint(_) | Self::Float(_) => None,
        }
    }

    /// The number as a `u64`, when it is a nonnegative integer.
    #[must_use]
    pub fn as_u64(&self) -> Option<u64> {
        match *self {
            Self::Int(int) => u64::try_from(int).ok(),
            Self::Uint(int) => Some(int),
            Self::Float(_) => None,
        }
    }

    /// The number as an array index, when it is a nonnegative integer that fits.
    #[must_use]
    pub fn as_usize(&self) -> Option<usize> {
        usize::try_from(self.as_u64()?).ok()
    }

    /// The number as a double. A large integer rounds.
    #[must_use]
    #[expect(clippy::cast_precision_loss, reason = "a double is what is asked for")]
    pub fn as_f64(&self) -> f64 {
        match *self {
            Self::Int(int) => int as f64,
            Self::Uint(int) => int as f64,
            Self::Float(float) => float,
        }
    }

    /// Whether the number is finite
    #[must_use]
    pub fn is_finite(&self) -> bool {
        !matches!(self, Self::Float(float) if !float.is_finite())
    }

    /// Whether the number is an integer, as a Python `int`.
    #[must_use]
    pub fn is_integer(&self) -> bool {
        matches!(self, Self::Int(_) | Self::Uint(_))
    }

    /// Writes JSON, preserving `1.0` as a float and encoding non-finite values as `null`.
    ///
    /// # Errors
    /// Returns a serialization error if writing the number fails.
    pub fn write_json(&self, buf: &mut Vec<u8>) -> serde_json::Result<()> {
        match self {
            Self::Int(int) => serde_json::to_writer(buf, int),
            Self::Uint(int) => serde_json::to_writer(buf, int),
            Self::Float(float) => serde_json::to_writer(buf, float),
        }
    }
}

impl From<i64> for FlowNumber {
    fn from(int: i64) -> Self {
        Self::Int(int)
    }
}

impl From<u64> for FlowNumber {
    fn from(int: u64) -> Self {
        i64::try_from(int).map_or(Self::Uint(int), Self::from)
    }
}

impl From<usize> for FlowNumber {
    fn from(int: usize) -> Self {
        Self::from(int as u64)
    }
}

#[cfg(test)]
mod tests {
    use crate::types::FlowValue;

    #[test]
    fn numbers_keep_int_and_float_apart() {
        let items = [
            FlowValue::from(1_i64),
            FlowValue::from(1.0),
            FlowValue::from(i64::MIN),
            FlowValue::from(u64::MAX),
        ];
        assert_ne!(items[0], items[1]);
        assert!(items[0].as_number().unwrap().is_integer());
        assert!(!items[1].as_number().unwrap().is_integer());
        assert_eq!(items[2].as_i64(), Some(i64::MIN));
        assert_eq!(items[3].as_u64(), Some(u64::MAX));
        assert_eq!(items[0].as_number().unwrap().as_usize(), Some(1));
        assert_eq!(items[1].as_number().unwrap().as_usize(), None);
        assert_eq!(items[2].as_number().unwrap().as_usize(), None);
        assert_eq!(
            items[3].as_number().unwrap().as_usize(),
            usize::try_from(u64::MAX).ok()
        );
        let negative_nan = FlowValue::from(f64::NAN.copysign(-1.0));
        assert_eq!(negative_nan, FlowValue::from(f64::NAN.copysign(1.0)));
        assert!(negative_nan.as_f64().unwrap().is_sign_negative());
    }
}
