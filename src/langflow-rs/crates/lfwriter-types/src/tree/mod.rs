//! A tree for representing edits inside JSON-shaped objects.

mod error;
mod list_node;
pub mod node;
pub mod write;
pub mod write_tree;

pub use error::{ApplyError, PathError};
pub use list_node::ListNode;
pub use node::Node;
pub use write_tree::{Key, WriteNode};
