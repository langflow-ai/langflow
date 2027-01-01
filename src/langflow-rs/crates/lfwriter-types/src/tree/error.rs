//! Errors encountered while applying writes to a tree.

use super::{WriteNode, write::Write};
use crate::types::FlowValue;

/// Handle invalid paths
#[derive(Debug, Clone, Copy, PartialEq, Eq, thiserror::Error)]
pub enum PathError {
    /// A field path must have a key.
    #[error("the path is empty")]
    Empty,
    /// The path continues past a deleted field or list item.
    #[error("cannot write past deleted key {0}")]
    Deleted(usize),
    /// An object key is missing.
    #[error("no value at key {0}")]
    MissingKey(usize),
    /// A list item is missing.
    #[error("no item at key {0}")]
    MissingItem(usize),
    /// An object key on a non-object value
    #[error("expected an object at key {0}")]
    ExpectedObject(usize),
    /// A list index on a non-list value.
    #[error("expected a list at key {0}")]
    ExpectedList(usize),
    /// An append would leave a gap.
    #[error("invalid list index at key {0}")]
    InvalidIndex(usize),
}

impl PathError {
    pub(super) fn offset(self, start: usize) -> Self {
        match self {
            Self::Empty => Self::Empty,
            Self::Deleted(i) => Self::Deleted(start + i),
            Self::MissingKey(i) => Self::MissingKey(start + i),
            Self::MissingItem(i) => Self::MissingItem(start + i),
            Self::ExpectedObject(i) => Self::ExpectedObject(start + i),
            Self::ExpectedList(i) => Self::ExpectedList(start + i),
            Self::InvalidIndex(i) => Self::InvalidIndex(start + i),
        }
    }
}

/// Why a write could not finish in the pending tree.
#[derive(Debug)]
pub(super) enum WriteError<'a> {
    Invalid(PathError),
    /// The remaining path needs to be attached to the tree.
    Missing {
        /// Position of the first missing key in the path.
        index: usize,
        /// The node that will receive the new child.
        parent: &'a mut WriteNode,
        /// The corresponding value in the existing object, if present.
        parent_value: Option<&'a FlowValue>,
        /// The edit to apply at the end of the path.
        write: Write,
    },
}
