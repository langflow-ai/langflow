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
    Array(Vec<FlowValue>),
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

/// `From` each listed type for [`FlowValue`], converted into
/// the variant that holds it.
macro_rules! value_from {
    ($($variant:ident: $($from:ty),+;)*) => {$($(
        impl From<$from> for FlowValue {
            fn from(value: $from) -> Self {
                FlowValue::$variant(value.into())
            }
        }
    )+)*};
}
value_from! {
    String: &str, String;
    Number: i64, u64, usize;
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

/// A [`FlowValue`] written in JSON syntax, built directly.
/// Example: `flow_value!({"id": "a", "tags": ["x", 1i64, null]})`.
/// A value can also be a Rust expression converted with `FlowValue::from`.
#[macro_export]
macro_rules! flow_value {
    (null) => {
        $crate::types::FlowValue::Null
    };
    ([$($items:tt)*]) => {
        $crate::types::FlowValue::Array($crate::flow_value_tokens!(@array [] $($items)* ,))
    };
    ({}) => {
        $crate::types::FlowValue::Object($crate::types::FlowObject::new())
    };
    ({$($entries:tt)+}) => {{
        let mut object = $crate::types::FlowObject::new();
        $crate::flow_value_tokens!(@object object [] $($entries)+ ,);
        $crate::types::FlowValue::Object(object)
    }};
    ($value:expr) => {
        $crate::types::FlowValue::from($value)
    };
}

/// Parses arrays and objects for [`flow_value!`].
#[doc(hidden)]
#[macro_export]
macro_rules! flow_value_tokens {
    // flow_value! appends a comma so every item has a separator.
    // A lone comma can be left over when the input had a trailing comma.
    (@array [$($items:expr,)*] $(,)?) => {
        ::std::vec![$($items,)*]
    };
    // Keep a single token tree intact so flow_value! can recognize
    // null and bracketed arrays or objects before parsing Rust expressions.
    (@array [$($items:expr,)*] $item:tt, $($rest:tt)*) => {
        $crate::flow_value_tokens!(@array [$($items,)* $crate::flow_value!($item),] $($rest)*)
    };
    (@array [$($items:expr,)*] $item:expr, $($rest:tt)*) => {
        $crate::flow_value_tokens!(@array [$($items,)* $crate::flow_value!($item),] $($rest)*)
    };

    // Collect key tokens until the colon, then read one value as above.
    (@object $object:ident [] $(,)?) => {};
    (@object $object:ident [$($key:tt)+] : $value:tt, $($rest:tt)*) => {
        $crate::flow_value_tokens!(@insert $object [$($key)+] $crate::flow_value!($value); $($rest)*);
    };
    (@object $object:ident [$($key:tt)+] : $value:expr, $($rest:tt)*) => {
        $crate::flow_value_tokens!(@insert $object [$($key)+] $crate::flow_value!($value); $($rest)*);
    };
    (@object $object:ident [$($key:tt)*] $next:tt $($rest:tt)*) => {
        $crate::flow_value_tokens!(@object $object [$($key)* $next] $($rest)*);
    };
    (@insert $object:ident [$($key:tt)+] $value:expr; $($rest:tt)*) => {
        let _ = $object.insert(::std::string::String::from($($key)+), $value);
        $crate::flow_value_tokens!(@object $object [] $($rest)*);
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
