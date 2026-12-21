use super::FlowValue;

/// A path component that may name an object key.
pub trait AsKey {
    /// The object key, or `None` when this part is not one,
    /// such as a segment that names a list item.
    fn as_key(&self) -> Option<&str>;
}

/// Any string-like part, such as a `String`, a `&str` or a
/// `FlowString`, is an object key.
impl<S: AsRef<str>> AsKey for S {
    fn as_key(&self) -> Option<&str> {
        Some(self.as_ref())
    }
}

/// A path part as it arrives in JSON: a string is an object
/// key, and anything else, such as `{"key": ...}`, is not.
impl AsKey for FlowValue {
    fn as_key(&self) -> Option<&str> {
        self.as_str()
    }
}
