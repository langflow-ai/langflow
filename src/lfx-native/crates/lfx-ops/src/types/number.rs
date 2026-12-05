//! [`Number`]: a JSON number as Python reads it. `1` and `1.0` stay apart.

use std::fmt;
use std::str::FromStr;

/// A JSON number: an integer, a double, or the digits of an
/// integer too large for an `i64`.
#[derive(Debug, Clone)]
pub struct Number(pub(crate) N);

#[derive(Debug, Clone)]
pub(crate) enum N {
    Int(i64),
    /// From text with a fraction or an exponent. `1e400` is
    /// infinite, as in Python. NaN is always `f64::NAN`.
    Float(f64),
    Big(Box<str>),
}

/// Equal when both are the same integer or the same double:
/// `1` is not `1.0`, and NaN equals NaN.
impl PartialEq for Number {
    fn eq(&self, other: &Self) -> bool {
        match (&self.0, &other.0) {
            (N::Int(a), N::Int(b)) => a == b,
            (N::Float(a), N::Float(b)) => a.to_bits() == b.to_bits(),
            (N::Big(a), N::Big(b)) => a == b,
            _ => false,
        }
    }
}

/// Hashes as [`PartialEq`] compares.
impl std::hash::Hash for Number {
    fn hash<H: std::hash::Hasher>(&self, state: &mut H) {
        match &self.0 {
            N::Int(int) => int.hash(state),
            N::Float(float) => float.to_bits().hash(state),
            N::Big(digits) => digits.hash(state),
        }
    }
}

impl Number {
    /// A double as a number.
    #[must_use]
    pub fn from_f64(value: f64) -> Number {
        Number(N::Float(if value.is_nan() { f64::NAN } else { value }))
    }

    /// The number as an `i64`, when it is an integer that one holds.
    #[must_use]
    pub fn as_i64(&self) -> Option<i64> {
        match self.0 {
            N::Int(int) => Some(int),
            _ => None,
        }
    }

    /// The number as a double. A large integer rounds.
    #[must_use]
    #[expect(clippy::cast_precision_loss, reason = "a double is what is asked for")]
    pub fn as_f64(&self) -> f64 {
        match &self.0 {
            N::Int(int) => *int as f64,
            N::Float(float) => *float,
            N::Big(digits) => digits.parse().unwrap_or(f64::NAN),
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
        !matches!(self.0, N::Float(_))
    }
}

impl From<i64> for Number {
    fn from(int: i64) -> Self {
        Number(N::Int(int))
    }
}

/// `From` each other integer type for [`Number`].
macro_rules! number_from {
    ($($int:ty),*) => {$(
        impl From<$int> for Number {
            #[allow(clippy::unnecessary_fallible_conversions, reason = "one body for every type")]
            fn from(int: $int) -> Self {
                i64::try_from(int).map_or_else(|_| Number(N::Big(int.to_string().into())), Number::from)
            }
        }
    )*};
}
number_from!(i32, u32, u64, usize);

/// The text of a JSON number is not a number.
#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
#[error("not a JSON number")]
pub struct NotANumber;

/// A number from its JSON text, as Python's `json` reads it.
impl FromStr for Number {
    type Err = NotANumber;
    fn from_str(text: &str) -> Result<Self, NotANumber> {
        if !is_json_number(text) {
            return Err(NotANumber);
        }
        Ok(Number(if text.contains(['.', 'e', 'E']) {
            N::Float(text.parse().map_err(|_| NotANumber)?)
        } else {
            text.parse().map_or_else(|_| N::Big(text.into()), N::Int)
        }))
    }
}

/// Whether text has the grammar of a JSON number (RFC 8259).
fn is_json_number(text: &str) -> bool {
    let bytes = text.as_bytes();
    let mut at = usize::from(bytes.first() == Some(&b'-'));
    let digits = |at: &mut usize| {
        let start = *at;
        while bytes.get(*at).is_some_and(u8::is_ascii_digit) {
            *at += 1;
        }
        *at > start
    };
    match bytes.get(at) {
        Some(b'0') => at += 1,
        Some(b'1'..=b'9') => _ = digits(&mut at),
        _ => return false,
    }
    if bytes.get(at) == Some(&b'.') {
        at += 1;
        if !digits(&mut at) {
            return false;
        }
    }
    if matches!(bytes.get(at), Some(b'e' | b'E')) {
        at += 1;
        at += usize::from(matches!(bytes.get(at), Some(b'+' | b'-')));
        if !digits(&mut at) {
            return false;
        }
    }
    at == bytes.len()
}

/// The number's JSON text: integers in full, and doubles in the
/// shortest form that reads back as the same double (`1.0`,
/// `1e300`). NaN and Infinity are `null`, as Langflow's API writes them.
impl fmt::Display for Number {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match &self.0 {
            N::Int(int) => write!(f, "{int}"),
            N::Float(float) => f.write_str(&serde_json::to_string(float).map_err(|_| fmt::Error)?),
            N::Big(digits) => f.write_str(digits),
        }
    }
}

#[cfg(test)]
mod tests {
    use crate::json::FlowValue;

    #[test]
    fn numbers_keep_int_and_float_apart() {
        let value: FlowValue = serde_json::from_str(
            "[1, 1.0, -0.0, 1e2, 12345678901234567890123, 1e400, -5, 18446744073709551615]",
        )
        .unwrap();
        assert_eq!(
            value.to_string(),
            "[1,1.0,-0.0,100.0,12345678901234567890123,null,-5,18446744073709551615]"
        );
        let items = value.as_array().unwrap();
        assert_ne!(items[0], items[1]);
        assert!(items[0].as_number().unwrap().is_integer());
        assert!(!items[1].as_number().unwrap().is_integer());
        assert!(items[5].as_f64().unwrap().is_infinite());
        assert!(items[4].as_number().unwrap().is_integer());
        let nan = FlowValue::from(f64::NAN);
        assert_eq!(nan, nan.clone());
    }
}
