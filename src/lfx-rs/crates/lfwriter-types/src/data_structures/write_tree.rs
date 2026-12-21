//! Writes to the fields of a flow object.
//!
//! Setting `position.x` patches `position` and keeps its other keys.
//! Setting `position` to `{"x": 30}` replaces all its keys.
//! Both writes store `x` under `position`. The node at `position`
//! tells the reader which keys to keep.

use std::hash::Hash;

use super::path_tree::Node;
use crate::types::{FlowString, FlowValue};

/// The root always patches the original object.
/// Use [`Self::set`] and [`Self::delete`] to write to it.
#[derive(Debug, Clone)]
pub struct RootNode<K = FlowString> {
    node: Node<K, WriteNode<K>>,
}

/// What to do at one path.
#[derive(Debug, Clone)]
pub enum WriteNode<K = FlowString> {
    /// Keep the original children and apply the writes below this path.
    PatchChildren(Node<K, Self>),
    /// Use only these children, even when there are none.
    SetChildren(Node<K, Self>),
    /// Set a non-object value. Arrays are values in this tree.
    SetValue(FlowValue),
    /// Remove the original value.
    Delete,
}

/// Why a write cannot reach its parent.
#[derive(Debug, thiserror::Error)]
pub enum WriteError {
    /// A field path must have a key.
    #[error("the path is empty")]
    EmptyPath,
    /// A replacement has no such parent.
    #[error("the path does not exist in the tree")]
    NoSuchPath,
    /// A value cannot have children.
    #[error("a node above the path holds a value")]
    UnderValue,
    /// The batch removed an ancestor.
    #[error("a node above the path was removed")]
    UnderDelete,
}

impl<K> Default for RootNode<K> {
    fn default() -> Self {
        Self {
            node: Node::default(),
        }
    }
}

impl<K> RootNode<K> {
    /// The writes at the top level.
    #[must_use]
    pub fn as_node(&self) -> &Node<K, WriteNode<K>> {
        &self.node
    }

    /// Take the writes to apply them.
    #[must_use]
    pub fn into_node(self) -> Node<K, WriteNode<K>> {
        self.node
    }

    /// Whether the tree has no writes.
    #[must_use]
    pub fn is_empty(&self) -> bool {
        self.node.is_empty()
    }
}

impl<K: Eq + Hash + From<FlowString>> From<FlowValue> for WriteNode<K> {
    /// Expand each object into its children in key order.
    fn from(value: FlowValue) -> Self {
        let FlowValue::Object(object) = value else {
            return Self::SetValue(value);
        };
        let mut node = Node::default();
        for (key, value) in object {
            node.insert(K::from(key), Self::from(value));
        }
        Self::SetChildren(node)
    }
}

impl<K: Eq + Hash + Clone> RootNode<K> {
    /// Replace the value at `path` and all earlier writes below it.
    ///
    /// # Errors
    ///
    /// The path is empty or a write above it prevents the descent.
    pub fn set(&mut self, path: &[K], value: FlowValue) -> Result<(), WriteError>
    where
        K: From<FlowString>,
    {
        self.write(path, WriteNode::from(value))
    }

    /// Delete a field. Inside a replacement the field can be removed
    /// immediately because the original object no longer contributes keys.
    ///
    /// # Errors
    ///
    /// The path is empty or a write above it prevents the descent.
    pub fn delete(&mut self, path: &[K]) -> Result<(), WriteError> {
        self.write(path, WriteNode::Delete)
    }

    fn write(&mut self, path: &[K], write: WriteNode<K>) -> Result<(), WriteError> {
        let (key, parents) = path.split_last().ok_or(WriteError::EmptyPath)?;
        let mut node = &mut self.node;
        let mut replacing = false;
        for parent in parents {
            if node.child(parent).is_none() {
                if replacing {
                    return Err(WriteError::NoSuchPath);
                }
                node.insert(parent.clone(), WriteNode::PatchChildren(Node::default()));
            }
            node = match node.child_mut(parent).expect("the child exists") {
                WriteNode::PatchChildren(children) => children,
                WriteNode::SetChildren(children) => {
                    replacing = true;
                    children
                }
                WriteNode::SetValue(_) => return Err(WriteError::UnderValue),
                WriteNode::Delete => return Err(WriteError::UnderDelete),
            };
        }
        if replacing && matches!(write, WriteNode::Delete) {
            node.remove(key);
        } else {
            node.insert(key.clone(), write);
        }
        Ok(())
    }
}

impl<K: Eq + Hash> RootNode<K> {
    /// Cancel a write and prune the empty patches it leaves behind.
    /// A replacement is one write. Only [`Self::delete`] removes
    /// individual keys from it.
    pub fn drop_write(&mut self, path: &[K]) {
        drop_write(&mut self.node, path);
    }

    /// Find the first array written along `path` and the length of
    /// its path. The caller knows how to address items in the array.
    pub fn array_on_path_mut(&mut self, path: &[K]) -> Option<(usize, &mut Vec<FlowValue>)> {
        let mut node = &mut self.node;
        for (index, key) in path.iter().enumerate() {
            match node.child_mut(key)? {
                WriteNode::PatchChildren(children) | WriteNode::SetChildren(children) => {
                    node = children;
                }
                WriteNode::SetValue(value) => return Some((index + 1, value.as_vec_mut()?)),
                WriteNode::Delete => return None,
            }
        }
        None
    }
}

fn drop_write<K: Eq + Hash>(node: &mut Node<K, WriteNode<K>>, path: &[K]) {
    let Some((key, rest)) = path.split_first() else {
        return;
    };
    if rest.is_empty() {
        node.remove(key);
        return;
    }
    if let Some(WriteNode::PatchChildren(child)) = node.child_mut(key) {
        drop_write(child, rest);
        if child.is_empty() {
            node.remove(key);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn path<const N: usize>(keys: [&str; N]) -> [FlowString; N] {
        keys.map(FlowString::from)
    }

    fn object<const N: usize>(entries: [(&str, FlowValue); N]) -> FlowValue {
        FlowValue::Object(entries.into_iter().map(|(k, v)| (k.into(), v)).collect())
    }

    #[test]
    fn assigning_a_parent_replaces_an_earlier_patch() {
        let mut root = RootNode::default();
        let [position, x, y] = path(["position", "x", "y"]);
        root.set(&path(["position", "y"]), 20_i64.into()).unwrap();
        assert!(matches!(
            root.as_node().child(&position),
            Some(WriteNode::PatchChildren(_))
        ));

        root.set(&path(["position"]), object([("x", 30_i64.into())]))
            .unwrap();
        let Some(WriteNode::SetChildren(children)) = root.as_node().child(&position) else {
            panic!("assigning position must replace its children");
        };
        assert!(children.child(&y).is_none());
        assert!(
            matches!(children.child(&x), Some(WriteNode::SetValue(value)) if value.as_i64() == Some(30))
        );
    }

    #[test]
    fn deleting_the_last_key_keeps_nested_empty_objects() {
        let mut root = RootNode::default();
        let nested = object([("x", FlowValue::Null)]);
        root.set(&path(["a"]), object([("b", nested)])).unwrap();
        root.delete(&path(["a", "b", "x"])).unwrap();
        let Some(WriteNode::SetChildren(a)) = root.as_node().child(&"a".into()) else {
            panic!("a is a replacement");
        };
        assert!(matches!(a.child(&"b".into()), Some(WriteNode::SetChildren(b)) if b.is_empty()));
    }

    #[test]
    fn cancelling_a_delete_prunes_only_the_empty_patches() {
        let mut root = RootNode::default();
        let at = path(["a", "b"]);
        root.delete(&at).unwrap();
        let Some(WriteNode::PatchChildren(a)) = root.as_node().child(&at[0]) else {
            panic!("a is a patch");
        };
        assert!(matches!(a.child(&at[1]), Some(WriteNode::Delete)));
        root.drop_write(&at);
        assert!(root.is_empty());
    }

    #[test]
    fn writes_cannot_descend_through_a_value_a_deletion_or_a_missing_replacement_key() {
        let mut root = RootNode::default();
        let at = path(["a", "b", "c"]);
        assert!(matches!(
            root.set(&[], FlowValue::Null),
            Err(WriteError::EmptyPath)
        ));
        root.set(&at[..1], false.into()).unwrap();
        assert!(matches!(root.delete(&at), Err(WriteError::UnderValue)));
        root.delete(&at[..1]).unwrap();
        assert!(matches!(
            root.set(&at, FlowValue::Null),
            Err(WriteError::UnderDelete)
        ));
        root.set(&at[..1], object([])).unwrap();
        assert!(matches!(
            root.set(&at, FlowValue::Null),
            Err(WriteError::NoSuchPath)
        ));
        assert!(
            matches!(root.as_node().child(&at[0]), Some(WriteNode::SetChildren(a)) if a.is_empty())
        );
    }

    #[test]
    fn arrays_stay_values_even_when_their_items_are_objects() {
        let mut root = RootNode::default();
        let at = path(["a", "items"]);
        let items = FlowValue::from(vec![object([])]);
        root.set(&at[..1], object([("items", items.clone())]))
            .unwrap();
        let (length, values) = root.array_on_path_mut(&at).unwrap();
        assert_eq!(length, 2);
        assert!(values[0].is_object());
        values.clear();
        assert_eq!(items.as_array().unwrap().len(), 1);
    }
}
