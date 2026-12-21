//! Provides a tree representing
//! JSON structure.
//! Preserves order of object keys.
//!
//! The tree is built with
//! the [`Node`] struct, recursively.
//! Its' methods accept
//! a `path` argument,
//! which represents a JSON
//! key path.

use std::hash::Hash;

use super::ordered::OrderedMap;
use crate::types::{FlowString, FlowValue};

/// A tree node. Its `value` is
/// either a scalar or a collection
/// of descendants.
#[derive(Debug, Clone)]
pub struct Node<K, D> {
    /// The scalar or children stored at this path.
    pub value: NodeValue<K, D>,
}
/// The possible types
/// inside [`Node::value`].
/// `Scalar(D)` describes
/// a flat `D`-typed value,
/// typically a string, boolean, or integer.
/// Whereas,
/// `Children(OrderedMap<Node<K, D>, K>)`
/// describes an _object_ where
/// each `K`-typed key
/// identifies a child node.
///
/// The value of a JSON key
/// can be a flat scalar type
/// or a nested object,
/// This enum enforces the xor aspect.
#[derive(Debug, Clone)]
pub enum NodeValue<K, D> {
    /// A leaf value.
    Scalar(D),
    /// Child nodes in insertion order.
    Children(OrderedMap<Node<K, D>, K>),
}

/// The path does not exist in the tree.
#[derive(Debug, thiserror::Error)]
#[error("the path does not exist in the tree")]
pub struct NoSuchPathError;

/// The node at the second last key of `path` holds a scalar,
/// so it cannot take a child.
#[derive(Debug, thiserror::Error)]
#[error("the second last key of the path holds a scalar")]
pub struct AttachToLeafScalarError;

/// Why a subtree cannot be put at a path.
#[derive(Debug)]
pub enum PathTreeError {
    /// The parent path does not exist.
    NoSuchPath(NoSuchPathError),
    /// The parent holds a scalar.
    AttachToLeafScalar(AttachToLeafScalarError),
}

impl<K, D> Default for Node<K, D> {
    fn default() -> Self {
        Self {
            value: NodeValue::Children(OrderedMap::new()),
        }
    }
}

impl<K: Eq + Hash + From<FlowString>, D: From<FlowValue>> From<FlowValue> for Node<K, D> {
    /// Build a subtree, preserving object key order.
    fn from(value: FlowValue) -> Self {
        let FlowValue::Object(object) = value else {
            return Self {
                value: NodeValue::Scalar(D::from(value)),
            };
        };
        let mut children = OrderedMap::new();
        for (key, value) in object {
            children.insert(K::from(key), Self::from(value));
        }
        Self {
            value: NodeValue::Children(children),
        }
    }
}

impl<K, D> Node<K, D> {
    /// false if the node has >=1
    /// child or a scalar value
    pub fn is_empty(&self) -> bool {
        matches!(&self.value, NodeValue::Children(children) if children.is_empty())
    }

    /// Consume the node and yield its children in insertion order.
    pub fn into_children(self) -> impl Iterator<Item = (K, Self)> {
        let children = match self.value {
            NodeValue::Children(children) => Some(children),
            NodeValue::Scalar(_) => None,
        };
        children.into_iter().flat_map(OrderedMap::into_entries)
    }
}

impl<K: Clone + Eq + Hash, D> Node<K, D> {
    /// Get the child with the given key.
    pub fn child(&self, key: &K) -> Option<&Self> {
        let NodeValue::Children(children) = &self.value else {
            return None;
        };
        children.get(key)
    }

    /// Get the node at `path` by mutable reference.
    pub fn at_mut(&mut self, path: &[K]) -> Option<&mut Self> {
        let mut node = self;
        for key in path {
            let NodeValue::Children(children) = &mut node.value else {
                return None;
            };
            node = children.get_mut(key)?;
        }
        Some(node)
    }

    /// Set the scalar at `path`.
    ///
    /// # Errors
    ///
    /// There is no such path in the tree or the second last
    /// node is a leaf holding a scalar.
    pub fn set(&mut self, path: &[K], data: D) -> Result<(), PathTreeError> {
        self.attach(
            path,
            Self {
                value: NodeValue::Scalar(data),
            },
        )
    }

    /// Put the subtree at `path`, or replace `self` when `path`
    /// is empty.
    ///
    /// # Errors
    ///
    /// There is no such path in the tree or the second last
    /// node is a leaf holding a scalar.
    pub fn attach(&mut self, path: &[K], subtree: Self) -> Result<(), PathTreeError> {
        let Some((key, parent_path)) = path.split_last() else {
            // path is empty
            // so set self to
            // provided subtree
            *self = subtree;
            return Ok(());
        };
        let parent = self
            .at_mut(parent_path)
            .ok_or(PathTreeError::NoSuchPath(NoSuchPathError))?;
        let NodeValue::Children(children) = &mut parent.value else {
            return Err(PathTreeError::AttachToLeafScalar(AttachToLeafScalarError));
        };
        children.insert(key.clone(), subtree);
        Ok(())
    }

    /// Find the first scalar along `path`, with the length of
    /// its path.
    pub fn data_on_path_mut(&mut self, path: &[K]) -> Option<(usize, &mut D)> {
        let mut node = self;
        let mut keys = path.iter();
        loop {
            match &mut node.value {
                NodeValue::Scalar(data) => return Some((path.len() - keys.len(), data)),
                NodeValue::Children(children) => node = children.get_mut(keys.next()?)?,
            }
        }
    }
}

/// Remove the node obtained
/// by traversing `path`
/// and prune the stale
/// trailing segment
/// of nodes that no longer
/// have descendants nor data.
/// An empty `path` does not
/// drop any node.
pub fn drop_path<K: Hash + Eq, D>(node: &mut Node<K, D>, path: &[K]) {
    // node has no data nor descendants
    if node.is_empty() {
        return;
    }
    // path is empty
    let Some((next_key, rest)) = path.split_first() else {
        return;
    };
    // we have not walked
    // the whole path
    // but there is no subtree
    // left to traverse any further
    // thus: path is not in the tree
    let NodeValue::Children(children) = &mut node.value else {
        return;
    };

    // reached the node to delete
    if rest.is_empty() {
        children.remove(next_key);
        return;
    }

    let Some(next) = children.get_mut(next_key) else {
        return;
    };
    // continue search
    drop_path(next, rest);

    // prune child if no longer holds data
    if next.is_empty() {
        children.remove(next_key);
    }
}

#[cfg(test)]
mod tests {
    use super::{Node, NodeValue, PathTreeError};

    #[test]
    fn attach_leaves_the_tree_unchanged_when_the_parent_cannot_hold_children() {
        let mut tree = Node::<&str, i32>::default();
        assert!(matches!(
            tree.attach(&["missing", "leaf"], Node::default()),
            Err(PathTreeError::NoSuchPath(_))
        ));
        assert!(tree.is_empty());

        tree.set(&["scalar"], 1).unwrap();
        assert!(matches!(
            tree.attach(&["scalar", "leaf"], Node::default()),
            Err(PathTreeError::AttachToLeafScalar(_))
        ));
        assert!(matches!(
            tree.child(&"scalar").unwrap().value,
            NodeValue::Scalar(1)
        ));
    }
}
