//! [`FlowValue`]: a deserialized JSON value.

use std::sync::Arc;

use super::{FlowNumber, FlowObject, FlowString};

/// The representations for all
/// possible types of values in a JSON
#[derive(Debug, Clone, PartialEq, Default)]
pub enum FlowValue {
    /// `null`.
    #[default]
    Null,
    /// `true` or `false`.
    Bool(bool),
    /// A number.
    Number(FlowNumber),
    /// A string.
    String(FlowString),
    /// An array.
    Array(FlowArray),
    /// An object, its keys in insertion order.
    Object(FlowObject),
}

impl FlowValue {
    /// Whether this value is a JSON scalar, including null.
    #[must_use]
    pub fn is_scalar(&self) -> bool {
        // spell out each case to be
        // explicit and make compiler
        // errors more likely if
        // FlowValue is ever modified
        match self {
            // scalars
            Self::Null | Self::Bool(_) | Self::Number(_) | Self::String(_) => true,
            // non scalars
            Self::Array(_) | Self::Object(_) => false,
        }
    }
}

/// A shared array of flow values.
pub type FlowArray = Arc<Vec<FlowValue>>;

/// Require reflexive equality.
impl Eq for FlowValue {}

impl FlowValue {
    /// Whether the value is `null`.
    #[must_use]
    pub fn is_null(&self) -> bool {
        matches!(self, FlowValue::Null)
    }

    /// Whether the value is an array.
    #[must_use]
    pub fn is_array(&self) -> bool {
        matches!(self, FlowValue::Array(_))
    }

    /// Whether the value is an object.
    #[must_use]
    pub fn is_object(&self) -> bool {
        matches!(self, FlowValue::Object(_))
    }

    /// The string, when the value is one.
    #[must_use]
    pub fn as_str(&self) -> Option<&str> {
        match self {
            FlowValue::String(text) => Some(text),
            _ => None,
        }
    }

    /// The number, when the value is one.
    #[must_use]
    pub fn as_number(&self) -> Option<&FlowNumber> {
        match self {
            FlowValue::Number(number) => Some(number),
            _ => None,
        }
    }

    /// The number as an `i64`, when it is an integer that one
    /// holds.
    #[must_use]
    pub fn as_i64(&self) -> Option<i64> {
        self.as_number().and_then(FlowNumber::as_i64)
    }

    /// The number as a `u64`, when it is an integer that one
    /// holds.
    #[must_use]
    pub fn as_u64(&self) -> Option<u64> {
        self.as_number().and_then(FlowNumber::as_u64)
    }

    /// The number as a double.
    #[must_use]
    pub fn as_f64(&self) -> Option<f64> {
        self.as_number().map(FlowNumber::as_f64)
    }

    /// The array, when the value is one.
    #[must_use]
    pub fn as_array(&self) -> Option<&[FlowValue]> {
        match self {
            FlowValue::Array(items) => Some(items),
            _ => None,
        }
    }

    /// The array's items, when the value is an array, to change
    /// them in place.
    pub fn as_array_mut(&mut self) -> Option<&mut [FlowValue]> {
        self.as_vec_mut().map(Vec::as_mut_slice)
    }

    /// The array, when the value is one, to add or remove
    /// items. A write copies the items if another value shares them.
    pub fn as_vec_mut(&mut self) -> Option<&mut Vec<FlowValue>> {
        match self {
            FlowValue::Array(items) => Some(Arc::make_mut(items)),
            _ => None,
        }
    }

    /// The object, when the value is one.
    #[must_use]
    pub fn as_object(&self) -> Option<&FlowObject> {
        match self {
            FlowValue::Object(map) => Some(map),
            _ => None,
        }
    }

    /// The object, when the value is one, to change it.
    pub fn as_object_mut(&mut self) -> Option<&mut FlowObject> {
        match self {
            FlowValue::Object(map) => Some(map),
            _ => None,
        }
    }
}

impl PartialEq<&str> for FlowValue {
    fn eq(&self, other: &&str) -> bool {
        self.as_str() == Some(*other)
    }
}

impl PartialEq<FlowValue> for &str {
    fn eq(&self, value: &FlowValue) -> bool {
        value == self
    }
}

// --- Conversions ---------------------------------------------

impl From<&str> for FlowValue {
    fn from(value: &str) -> Self {
        FlowValue::String(value.into())
    }
}

impl From<String> for FlowValue {
    fn from(value: String) -> Self {
        FlowValue::String(value.into())
    }
}

impl From<i64> for FlowValue {
    fn from(value: i64) -> Self {
        FlowValue::Number(value.into())
    }
}

impl From<u64> for FlowValue {
    fn from(value: u64) -> Self {
        FlowValue::Number(value.into())
    }
}

impl From<usize> for FlowValue {
    fn from(value: usize) -> Self {
        FlowValue::Number(value.into())
    }
}

impl From<f64> for FlowValue {
    fn from(float: f64) -> Self {
        FlowValue::Number(FlowNumber::from_f64(float))
    }
}

impl From<bool> for FlowValue {
    fn from(flag: bool) -> Self {
        FlowValue::Bool(flag)
    }
}

/// A copy of the value. Copies share their arrays, objects, and long strings.
impl From<&FlowValue> for FlowValue {
    fn from(value: &FlowValue) -> Self {
        value.clone()
    }
}

impl<T: Into<FlowValue>> From<Vec<T>> for FlowValue {
    fn from(items: Vec<T>) -> Self {
        items.into_iter().collect()
    }
}

impl From<FlowObject> for FlowValue {
    fn from(map: FlowObject) -> Self {
        FlowValue::Object(map)
    }
}

impl<T: Into<FlowValue>> FromIterator<T> for FlowValue {
    fn from_iter<I: IntoIterator<Item = T>>(items: I) -> Self {
        FlowValue::Array(Arc::new(items.into_iter().map(Into::into).collect()))
    }
}

#[cfg(test)]
mod tests {
    #[test]
    #[cfg(target_pointer_width = "64")]
    fn a_value_takes_the_room_of_a_string() {
        use super::{FlowString, FlowValue};

        assert_eq!(
            std::mem::size_of::<FlowValue>(),
            std::mem::size_of::<FlowString>()
        );
    }
}
