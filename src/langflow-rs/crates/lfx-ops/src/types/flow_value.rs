//! [`FlowValue`]: a deserialized JSON value.

use super::{FlowNumber, FlowObject, FlowString};

/// A JSON value.
///
/// Use [`Self::as_object`] for key lookup and [`Self::as_array`] for positional lookup.
///
/// ```compile_fail
/// use lfx_ops::types::FlowValue;
///
/// let value = FlowValue::Null;
/// let _ = &value["key"];
/// ```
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
    Array(Vec<FlowValue>), // TODO: wrap this in an Arc
    /// An object, its keys in insertion order.
    Object(FlowObject),
}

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
        match self {
            FlowValue::Array(items) => Some(items),
            _ => None,
        }
    }

    /// The array, when the value is one, to add or remove
    /// items.
    pub fn as_vec_mut(&mut self) -> Option<&mut Vec<FlowValue>> {
        match self {
            FlowValue::Array(items) => Some(items),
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

/// The JSON text of a value, compact, with its characters above
/// U+007F as they are. A value equals a string when it holds
/// that string.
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

/// A copy of the value. Copies share their objects and long
/// strings.
impl From<&FlowValue> for FlowValue {
    fn from(value: &FlowValue) -> Self {
        value.clone()
    }
}

impl<T: Into<FlowValue>> From<Vec<T>> for FlowValue {
    fn from(items: Vec<T>) -> Self {
        FlowValue::Array(items.into_iter().map(Into::into).collect())
    }
}

impl From<FlowObject> for FlowValue {
    fn from(map: FlowObject) -> Self {
        FlowValue::Object(map)
    }
}

impl<T: Into<FlowValue>> FromIterator<T> for FlowValue {
    fn from_iter<I: IntoIterator<Item = T>>(items: I) -> Self {
        FlowValue::Array(items.into_iter().map(Into::into).collect())
    }
}

/// Builds a [`FlowValue`] from JSON-like syntax. Values can also be Rust
/// expressions whose results convert with [`FlowValue::from`]. For a
/// multi-token array item, object key, or object value, use a local variable
/// or wrap the expression in parentheses.
///
/// ```
/// use lfx_ops::flow_value;
/// use lfx_ops::types::FlowString;
///
/// let tags = ["draft", "published"];
/// let first_tag = tags[0];
/// let node = flow_value!({"id": "a", "tags": [first_tag, null]});
/// assert_eq!(node.as_object().unwrap()["tags"].as_array().unwrap()[0], "draft");
/// ```
#[macro_export]
macro_rules! flow_value {
    (null) => {
        $crate::types::FlowValue::Null
    };
    // Match token trees so nested objects, arrays, and `null` can match again.
    ([ $( $item:tt ),* $(,)? ]) => {
        $crate::types::FlowValue::Array(::std::vec![
            $( $crate::flow_value!($item) ),*
        ])
    };
    ({}) => {
        $crate::types::FlowValue::Object($crate::types::FlowObject::new())
    };
    ({ $( $key:tt : $value:tt ),+ $(,)? }) => {{
        let mut object = $crate::types::FlowObject::new();
        $(
            let _ = object.insert(
                $crate::types::FlowString::from($key),
                $crate::flow_value!($value),
            );
        )+
        $crate::types::FlowValue::Object(object)
    }};
    (($value:expr)) => {
        $crate::types::FlowValue::from($value)
    };
    ($value:expr) => {
        $crate::types::FlowValue::from($value)
    };
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    #[cfg(target_pointer_width = "64")]
    fn a_value_takes_the_room_of_a_string() {
        assert_eq!(std::mem::size_of::<FlowValue>(), 32);
    }
}
