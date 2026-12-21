//! Paths into a graph by object key and array index, as violations and fixes name a place.
//!
//! An operation's path is different: a [`Segment`](crate::Segment) names a list item by its key.

use std::fmt;

use crate::json::FlowValue;

/// One step of a path into a graph: an object key or an array index.
#[derive(Debug, Clone, PartialEq, Eq, Hash)]
pub enum PathPart {
    /// An object key.
    Key(String),
    /// An array index.
    Index(usize),
}

impl From<&str> for PathPart {
    fn from(key: &str) -> Self {
        Self::Key(key.to_owned())
    }
}

impl From<usize> for PathPart {
    fn from(index: usize) -> Self {
        Self::Index(index)
    }
}

impl PathPart {
    /// The part as JSON: a string key or an integer index.
    pub(crate) fn to_value(&self) -> FlowValue {
        match self {
            Self::Key(key) => FlowValue::from(key.as_str()),
            Self::Index(index) => FlowValue::from(*index),
        }
    }
}

impl fmt::Display for PathPart {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Key(key) => f.write_str(key),
            Self::Index(index) => write!(f, "{index}"),
        }
    }
}

/// A path into a graph.
pub type GraphPath = Vec<PathPart>;

/// The value at a path of object keys and array indexes.
pub(crate) fn resolve<'v>(root: &'v FlowValue, steps: &[PathPart]) -> Option<&'v FlowValue> {
    steps.iter().try_fold(root, |value, step| match step {
        PathPart::Key(key) => value.as_object()?.get(key),
        PathPart::Index(index) => value.as_array()?.get(*index),
    })
}

/// The value at a path of object keys and array indexes, to change it.
pub(crate) fn resolve_mut<'v>(
    root: &'v mut FlowValue,
    steps: &[PathPart],
) -> Option<&'v mut FlowValue> {
    steps.iter().try_fold(root, |value, step| match step {
        PathPart::Key(key) => value.as_object_mut()?.get_mut(key),
        PathPart::Index(index) => value.as_array_mut()?.get_mut(*index),
    })
}
