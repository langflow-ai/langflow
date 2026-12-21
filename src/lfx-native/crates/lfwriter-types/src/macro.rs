/// Builds a [`FlowValue`](crate::types::FlowValue) from JSON-like syntax.
/// Mostly for convenience and readability of tests.
///
/// ```
/// use lfwriter_types::flow_value;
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
        $crate::types::FlowValue::Array(::std::sync::Arc::new(::std::vec![
            $( $crate::flow_value!($item) ),*
        ]))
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
