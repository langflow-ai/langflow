//! [`FlowNumber`]: this crate's
//! representation of a deserialized
//! number from a flow json.

use std::fmt;

/// representation of a JSON number
#[derive(Debug, Clone)]
pub struct FlowNumber(N);

#[derive(Debug, Clone)]
enum N {
    Int(i64),
    Uint(u64),
    Float(f64),
}

impl PartialEq for FlowNumber {
    fn eq(&self, other: &Self) -> bool {
        match (&self.0, &other.0) {
            (N::Int(a), N::Int(b)) => a == b,
            (N::Uint(a), N::Uint(b)) => a == b,
            (N::Float(a), N::Float(b)) if a.is_nan() => b.is_nan(),
            (N::Float(a), N::Float(b)) => a == b && a.signum() == b.signum(),
            _ => false,
        }
    }
}

impl FlowNumber {
    /// A double as a number.
    #[must_use]
    pub fn from_f64(value: f64) -> FlowNumber {
        FlowNumber(N::Float(value))
    }

    /// The number as an `i64`, when it is an integer that one holds.
    #[must_use]
    pub fn as_i64(&self) -> Option<i64> {
        match self.0 {
            N::Int(int) => Some(int),
            N::Uint(_) | N::Float(_) => None,
        }
    }

    /// The number as a `u64`, when it is a nonnegative integer.
    #[must_use]
    pub fn as_u64(&self) -> Option<u64> {
        match self.0 {
            N::Int(int) => u64::try_from(int).ok(),
            N::Uint(int) => Some(int),
            N::Float(_) => None,
        }
    }

    /// The number as a double. A large integer rounds.
    #[must_use]
    #[expect(clippy::cast_precision_loss, reason = "a double is what is asked for")]
    pub fn as_f64(&self) -> f64 {
        match &self.0 {
            N::Int(int) => *int as f64,
            N::Uint(int) => *int as f64,
            N::Float(float) => *float,
        }
    }

    /// Whether the number has JSON text: NaN and Infinity do not.
    #[must_use]
    pub fn is_finite(&self) -> bool {
        !matches!(self.0, N::Float(float) if !float.is_finite())
    }

    /// Whether the number is an integer, as a Python `int`.
    #[must_use]
    pub fn is_integer(&self) -> bool {
        matches!(self.0, N::Int(_) | N::Uint(_))
    }
}

impl From<i64> for FlowNumber {
    fn from(int: i64) -> Self {
        FlowNumber(N::Int(int))
    }
}

impl From<u64> for FlowNumber {
    fn from(int: u64) -> Self {
        i64::try_from(int).map_or(Self(N::Uint(int)), Self::from)
    }
}

impl From<i32> for FlowNumber {
    fn from(int: i32) -> Self {
        Self::from(i64::from(int))
    }
}

impl From<u32> for FlowNumber {
    fn from(int: u32) -> Self {
        Self::from(i64::from(int))
    }
}

impl From<usize> for FlowNumber {
    fn from(int: usize) -> Self {
        Self::from(int as u64)
    }
}

/// The number's JSON text: integers in full, and doubles in the
/// shortest form that reads back as the same double (`1.0`,
/// `1e300`). NaN and Infinity are `null`, as Langflow's API writes them.
impl fmt::Display for FlowNumber {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match &self.0 {
            N::Int(int) => write!(f, "{int}"),
            N::Uint(int) => write!(f, "{int}"),
            N::Float(float) => f.write_str(&serde_json::to_string(float).map_err(|_| fmt::Error)?),
        }
    }
}

#[cfg(test)]
mod tests {
    use crate::json::FlowValue;

    #[test]
    fn numbers_keep_int_and_float_apart() {
        let value: FlowValue =
            serde_json::from_str("[1, 1.0, -9223372036854775808, 18446744073709551615]").unwrap();
        let items = value.as_array().unwrap();
        assert_ne!(items[0], items[1]);
        assert!(items[0].as_number().unwrap().is_integer());
        assert!(!items[1].as_number().unwrap().is_integer());
        assert_eq!(items[2].as_i64(), Some(i64::MIN));
        assert_eq!(items[3].as_u64(), Some(u64::MAX));
        let negative_nan = FlowValue::from(f64::NAN.copysign(-1.0));
        assert_eq!(negative_nan, FlowValue::from(f64::NAN.copysign(1.0)));
        assert!(negative_nan.as_f64().unwrap().is_sign_negative());
    }
}
