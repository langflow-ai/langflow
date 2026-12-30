//! A convenient interface
//! for representing edits
//! to JSON objects.
//!
//! Uses [`super::Node`]
//! to form a tree that
//! represents paths in a JSON object.
//! Each node in such a path
//! represents a key in the JSON object
//! (as in, the key of a key-value pair),
//! or a list index.
//! Each node carries information
//! about how it wants to modify
//! the particular value associated
//! with the key or list index it represents.

use std::borrow::Borrow;
use std::collections::VecDeque;
use std::hash::Hash;
use std::sync::Arc;

use super::{ListNode, Node};
use crate::maps::hash::HashSet;
use crate::types::{FlowObject, FlowString, FlowValue};

/// Object key or list index
/// along a path in JSON
#[derive(Debug, Clone, PartialEq, Eq, Hash)]
pub enum Key {
    /// A key of an object.
    ObjectKey(FlowString),
    /// An index of a list.
    ListIndex(usize),
}

impl Key {
    fn as_object_key(&self) -> Option<&str> {
        match self {
            Self::ObjectKey(s) => Some(s.as_str()),
            Self::ListIndex(_) => None,
        }
    }
}

/// A root node wrapper
/// for convenience
#[derive(Debug, Default, Clone)]
pub struct Root {
    node: Node<FlowString, WriteNode>,
}

/// The variants of a node.
///
/// Recall that each node
/// in the tree represents
/// a key in the JSON object,
/// that of a key-value pair,
/// or an index in a list.
///
/// Each variant
/// in this enum describes
/// how such a node wants
/// to write to the value
/// associated with its key.
#[derive(Debug, Clone)]
pub enum WriteNode {
    /// Walk the object
    /// held under this node's
    /// corresponding key.
    WalkObject(Node<FlowString, Self>),
    /// Walk the list
    /// held under this node's
    /// corresponding key.
    WalkList(ListNode),
    /// Set the value
    /// held under this node's
    /// corresponding key to
    /// a new object.
    SetObject(Node<FlowString, Self>),
    /// Set the value
    /// held under this node's
    /// corresponding key to
    /// a new list.
    SetList(ListNode),
    /// Set the value
    /// held under this node's
    /// corresponding key to
    /// a scalar value.
    SetScalar(FlowValue),
    /// Remove this node
    /// and thus its
    /// corresponding
    /// key in the JSON.
    Delete,
}

impl WriteNode {
    /// Track edits to an existing object.
    #[must_use]
    pub fn new_walk_object() -> Self {
        Self::WalkObject(Node::default())
    }
    /// Track edits to an existing list of length `len`.
    #[must_use]
    pub fn new_walk_list(len: usize) -> Self {
        Self::WalkList(ListNode::new(len))
    }
    /// Create an empty replacement object.
    #[must_use]
    pub fn new_set_object() -> Self {
        Self::SetObject(Node::default())
    }
    /// Whether this node sets a scalar value.
    #[must_use]
    pub fn is_set_scalar(&self) -> bool {
        match self {
            // only one that's true
            Self::SetScalar(_) => true,
            Self::WalkObject(_)
            | Self::WalkList(_)
            | Self::SetObject(_)
            | Self::SetList(_)
            | Self::Delete => false,
        }
    }
}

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

// Each queued pair links a node to the value it fills in the result.
// Reads borrow nodes. Standalone conversion takes ownership of them.
// A replacement already contains all its children in insertion order.
// Insert all fields before borrowing their values for the next level.
fn build_object<'a, Child: Borrow<WriteNode>>(
    target: &'a mut FlowValue,
    fields: impl Iterator<Item = (FlowString, Child)>,
    pending: &mut VecDeque<(Child, &'a mut FlowValue)>,
) {
    let mut object = FlowObject::new();
    let mut children = Vec::new();
    for (key, child) in fields {
        if matches!(child.borrow(), WriteNode::Delete) {
            continue;
        }
        object.insert(key, FlowValue::Null);
        children.push(child);
    }
    *target = FlowValue::Object(object);
    // FlowObject visits fields in the same order we inserted them.
    let mut children = children.into_iter();
    let object = target.as_object_mut().expect("just assigned an object");
    object.for_each_mut(|_, field| {
        let child = children.next().expect("each inserted field has one child");
        pending.push_back((child, field));
    });
}

fn build_list<'a, Child: Borrow<WriteNode>>(
    target: &'a mut FlowValue,
    items: impl Iterator<Item = Child>,
    pending: &mut VecDeque<(Child, &'a mut FlowValue)>,
) {
    // New items are inserted in index order.
    let mut children = Vec::new();
    for child in items {
        if !matches!(child.borrow(), WriteNode::Delete) {
            children.push(child);
        }
    }
    *target = FlowValue::Array(Arc::new(vec![FlowValue::Null; children.len()]));
    let output = target.as_array_mut().expect("just assigned an array");
    pending.extend(children.into_iter().zip(output));
}

impl From<WriteNode> for FlowValue {
    /// Create a [`FlowValue`] from a [`WriteNode`].
    ///
    /// Materialize a node without a base. Only edited fields are available.
    /// Unspecified list items and a standalone deletion become JSON null.
    fn from(value: WriteNode) -> Self {
        match value {
            WriteNode::SetScalar(value) => return value,
            WriteNode::Delete => return Self::Null,
            _ => {}
        }

        // We own the tree, so move each key and value into the result.
        let mut result = Self::Null;
        let mut pending = VecDeque::from([(value, &mut result)]);
        while let Some((node, target)) = pending.pop_front() {
            match node {
                WriteNode::SetScalar(value) => *target = value,
                WriteNode::Delete => *target = Self::Null,
                WriteNode::SetObject(fields) | WriteNode::WalkObject(fields) => {
                    build_object(target, fields.into_children(), &mut pending);
                }
                WriteNode::SetList(list) => {
                    let items = list.into_node().into_children().map(|(_, child)| child);
                    build_list(target, items, &mut pending);
                }
                WriteNode::WalkList(list) => {
                    // Standalone walks can be sparse and edited out of order.
                    let len = list.len();
                    let mut node = list.into_node();
                    let items = (0..len).map(|index| {
                        node.remove_child(&index)
                            .unwrap_or(WriteNode::SetScalar(Self::Null))
                    });
                    build_list(target, items, &mut pending);
                }
            }
        }
        result
    }
}

impl From<FlowValue> for WriteNode {
    /// Create a [`WriteNode`] from a [`FlowValue`].
    fn from(value: FlowValue) -> Self {
        // TODO: use for loop, not recursion.
        match value {
            FlowValue::Object(object) => {
                let mut node = Node::default();
                for (key, value) in object {
                    node.insert_child(key, Self::from(value));
                }
                Self::SetObject(node)
            }
            FlowValue::Array(items) => {
                Self::SetList(ListNode::from_items(Arc::unwrap_or_clone(items)))
            }
            _ => Self::SetScalar(value),
        }
    }
}

impl Root {
    /// Read the root node.
    #[must_use]
    pub fn as_node(&self) -> &Node<FlowString, WriteNode> {
        &self.node
    }

    /// Whether the tree is empty (excluding the root).
    #[must_use]
    pub fn is_empty(&self) -> bool {
        self.node.is_empty()
    }

    fn get_child(&self, key: &Key) -> Option<&WriteNode> {
        match key {
            Key::ObjectKey(key) => self.node.get_child(key),
            Key::ListIndex(_) => None,
        }
    }

    /// The `WriteNode` at `path`, if there is one.
    #[must_use]
    pub fn get(&self, path: &[Key]) -> Option<&WriteNode> {
        let (first, rest) = path.split_first()?;
        let mut node = self.get_child(first)?;
        for key in rest {
            node = node.get_child(key)?;
        }
        Some(node)
    }

    /// Return the value
    /// obtained by walking
    /// along `path` in `object`,
    /// but replacing each value
    /// obtained from `object`
    /// while walking the `path` with
    /// the corresponding node's
    /// value in this `Root`s subtree,
    /// when there is such a node.
    #[must_use]
    pub fn construct(&self, object: &FlowObject, path: &[Key]) -> Option<FlowValue> {
        let (first, rest) = path.split_first()?;
        let mut node = self.get_child(first);
        let mut value = if node.is_none_or(WriteNode::is_walk) {
            object.lookup(first)
        } else {
            None
        };

        for key in rest {
            node = node.and_then(|parent| parent.get_child(key));
            value = if node.is_none_or(WriteNode::is_walk) {
                value?.lookup(key)
            } else {
                None
            };
        }
        match node {
            None => value.cloned(),
            Some(edit) => edit.read(value),
        }
    }

    /// Set the value at `path` to `value`.
    /// Return its previous value.
    ///
    /// # Errors
    ///
    /// [`PathError`] if a parent is missing
    /// or the path cannot be written.
    pub fn set(
        &mut self,
        base: &FlowObject,
        path: &[Key],
        value: FlowValue,
    ) -> Result<Option<FlowValue>, PathError> {
        let mut root = WriteNode::WalkObject(std::mem::take(&mut self.node));
        let result = super::write::write(path, value, &mut root, &FlowValue::Object(base.clone()));
        // Even a one-key path replaces a child. An empty path is rejected.
        let WriteNode::WalkObject(node) = root else {
            unreachable!("set: write replaced the root object instead of a child")
        };
        self.node = node;
        result
    }

    /// Delete a field.
    /// Return its value if it existed.
    /// For a list item, keep its index reserved until the edits are applied.
    ///
    /// # Errors
    ///
    /// [`PathError`] if a parent is missing
    /// or the path cannot be followed.
    pub fn delete(
        &mut self,
        base: &FlowObject,
        path: &[Key],
    ) -> Result<Option<FlowValue>, PathError> {
        let (first, rest) = path.split_first().ok_or(PathError::Empty)?;
        let Key::ObjectKey(first) = first else {
            return Err(PathError::ExpectedList(0));
        };

        // Validate before inserting walks. A missing leaf is a no-op.
        let mut node = self.node.get_child(first);
        let mut value = if rest.is_empty() || node.is_none_or(WriteNode::is_walk) {
            base.get(first)
        } else {
            None
        };
        let mut first_inherited_parent = None;
        for (parent_index, key) in rest.iter().enumerate() {
            let key_index = parent_index + 1;
            let accepts_key = if let Some(parent) = node {
                match parent {
                    WriteNode::Delete => return Err(PathError::Deleted(parent_index)),
                    WriteNode::WalkObject(_) | WriteNode::SetObject(_) => {
                        matches!(key, Key::ObjectKey(_))
                    }
                    WriteNode::WalkList(list) | WriteNode::SetList(list) => {
                        let Key::ListIndex(index) = key else {
                            return Err(PathError::ExpectedObject(key_index));
                        };
                        if !list.contains_index(*index) {
                            return if key_index == rest.len() {
                                Ok(None)
                            } else {
                                Err(PathError::MissingItem(key_index))
                            };
                        }
                        true
                    }
                    WriteNode::SetScalar(_) => false,
                }
            } else {
                let Some(parent) = value else {
                    return Err(match path[parent_index] {
                        Key::ObjectKey(_) => PathError::MissingKey(parent_index),
                        Key::ListIndex(_) => PathError::MissingItem(parent_index),
                    });
                };
                // From here on, we only have base values. Remember where to
                // start building walks if the target exists.
                if first_inherited_parent.is_none() {
                    first_inherited_parent = Some(parent);
                }
                match key {
                    Key::ObjectKey(_) => parent.is_object(),
                    Key::ListIndex(_) => parent.is_array(),
                }
            };
            if !accepts_key {
                return Err(match key {
                    Key::ObjectKey(_) => PathError::ExpectedObject(key_index),
                    Key::ListIndex(_) => PathError::ExpectedList(key_index),
                });
            }

            node = node.and_then(|parent| parent.get_child(key));
            // A replacement hides its base. At the final object key we still
            // need to know whether removing it would reveal an original field.
            let final_field = key_index == rest.len() && matches!(key, Key::ObjectKey(_));
            value = if final_field || node.is_none_or(WriteNode::is_walk) {
                value.and_then(|parent| parent.lookup(key))
            } else {
                None
            };
        }
        if matches!(node, Some(WriteNode::Delete)) || (node.is_none() && value.is_none()) {
            return Ok(None);
        }
        let removed = self.record_delete(path, value.is_some(), first_inherited_parent);
        Ok(previous_value(removed, || value))
    }

    // Only called for a validated path with a visible value.
    fn record_delete(
        &mut self,
        path: &[Key],
        in_base: bool,
        mut inherited: Option<&FlowValue>,
    ) -> Option<WriteNode> {
        let (target_key, parents) = path
            .split_last()
            .expect("record_delete: delete already rejected an empty path");
        let mut root = WriteNode::WalkObject(std::mem::take(&mut self.node));
        let mut parent = &mut root;
        for (index, key) in parents.iter().enumerate() {
            // Check before borrowing the child mutably so a miss leaves
            // the parent free for insertion below.
            if parent.get_child(key).is_some() {
                parent = parent
                    .get_child_mut(key)
                    .expect("record_delete: mutable lookup failed for a child found by get_child");
                continue;
            }

            // We reached the target during validation. With no pending edit
            // here, the base must contain the object or list we went through.
            let walk = match inherited {
                Some(FlowValue::Object(_)) => WriteNode::new_walk_object(),
                Some(FlowValue::Array(items)) => WriteNode::new_walk_list(items.len()),
                _ => unreachable!(
                    "record_delete: path[{index}] has children but the base value is missing or scalar"
                ),
            };
            // Only intermediate keys need walk nodes. We already know the leaf.
            if let Some(next_key) = parents.get(index + 1) {
                inherited = inherited.and_then(|value| value.lookup(next_key));
            }
            // SetObject and SetList already store every child. Only WalkObject
            // and WalkList can have a child that exists solely in the base.
            parent = match (parent, key) {
                (WriteNode::WalkObject(fields), Key::ObjectKey(key)) => {
                    fields.insert_child_and_get_mut(key.clone(), walk)
                }
                (WriteNode::WalkList(list), Key::ListIndex(pos)) => list
                    .insert_existing(*pos, walk)
                    .expect("delete already validated the parent index"),
                _ => unreachable!(
                    "record_delete: expected a WalkObject for a field or a WalkList for an index at path[{index}]"
                ),
            };
        }
        let removed = match (parent, target_key) {
            (WriteNode::WalkObject(fields), Key::ObjectKey(key)) if in_base => {
                // A new field can disappear entirely. An inherited field needs
                // a deletion marker so it won't reappear on the next read.
                fields.insert_child(key.clone(), WriteNode::Delete)
            }
            (WriteNode::WalkObject(fields) | WriteNode::SetObject(fields), Key::ObjectKey(key)) => {
                fields.remove_child(key)
            }
            (WriteNode::WalkList(list) | WriteNode::SetList(list), Key::ListIndex(index)) => {
                // Keep indexes stable until the batch is applied.
                list.delete(*index)
            }
            // delete checked the key type before this pass. Creating the
            // missing walk nodes above preserves each container's type.
            _ => {
                unreachable!("record_delete: the final key no longer matches its parent container")
            }
        };
        let WriteNode::WalkObject(node) = root else {
            unreachable!("record_delete replaced the root object instead of deleting a child")
        };
        self.node = node;
        removed
    }

    /// Fold the writes into the same
    /// base used to build this tree.
    /// List deletions preserve the
    /// order of the remaining items.
    pub fn apply(self, base: &mut FlowObject) {
        apply_object(self.node, base);
    }
}

impl FlowObject {
    fn lookup(&self, key: &Key) -> Option<&FlowValue> {
        self.get(key.as_object_key()?)
    }
}

impl FlowValue {
    pub(super) fn lookup(&self, key: &Key) -> Option<&FlowValue> {
        match (self, key) {
            (Self::Object(object), _) => object.lookup(key),
            (Self::Array(items), Key::ListIndex(index)) => items.get(*index),
            _ => None,
        }
    }
}

/// Return the value displaced by a write or deletion. Look up the base only
/// when the field was untouched or has pending edits to its children.
pub(super) fn previous_value<'a>(
    old: Option<WriteNode>,
    base: impl FnOnce() -> Option<&'a FlowValue>,
) -> Option<FlowValue> {
    match old {
        None => base().cloned(),
        Some(node) if node.is_walk() => node.read(base()),
        Some(node) => node.into_replacement(),
    }
}

impl WriteNode {
    /// A deletion returns no value. A replacement can hold an explicit JSON null.
    pub(super) fn into_replacement(self) -> Option<FlowValue> {
        match self {
            Self::Delete => None,
            _ => Some(self.into()),
        }
    }

    /// Build the visible value one level at a time, leaving the pending tree intact.
    fn read(&self, base: Option<&FlowValue>) -> Option<FlowValue> {
        let mut result = match self {
            Self::Delete => return None,
            Self::SetScalar(value) => return Some(value.clone()),
            Self::SetObject(_) | Self::SetList(_) => FlowValue::Null,
            Self::WalkObject(_) | Self::WalkList(_) => base?.clone(),
        };
        let mut pending = VecDeque::from([(self, &mut result)]);
        while let Some((node, target)) = pending.pop_front() {
            match node {
                WriteNode::SetScalar(value) => *target = value.clone(),
                // Object fields are removed and list items skipped before
                // queuing the next level.
                WriteNode::Delete => {
                    unreachable!("read: a deleted child was queued after its parent removed it")
                }
                Self::SetObject(fields) => {
                    let entries = fields
                        .iter_children()
                        .map(|(key, child)| (key.clone(), child));
                    build_object(target, entries, &mut pending);
                }
                Self::SetList(list) => {
                    let items = list.as_node().iter_children().map(|(_, child)| child);
                    build_list(target, items, &mut pending);
                }
                Self::WalkObject(fields) => {
                    let object = target.as_object_mut()?;
                    // Finish adding and removing fields before borrowing their values.
                    for (key, child) in fields.iter_children() {
                        if matches!(child, WriteNode::Delete) {
                            object.remove(key);
                        } else if !object.contains_key(key) {
                            object.insert(key.clone(), FlowValue::Null);
                        }
                    }
                    object.for_each_mut(|key, field| {
                        if let Some(child) = fields.get_child(key) {
                            pending.push_back((child, field));
                        }
                    });
                }
                Self::WalkList(list) => {
                    let original = target.as_array()?;
                    // Process original indexes in order. When a deletion closes
                    // a gap, its later siblings move with their pending edits.
                    let mut items = Vec::with_capacity(list.len());
                    let mut edits = Vec::with_capacity(list.len());
                    for index in 0..list.len() {
                        let edit = list.as_node().get_child(&index);
                        if matches!(edit, Some(WriteNode::Delete)) {
                            continue;
                        }
                        // Only untouched items and walks need the original value.
                        let item = if edit.is_none_or(WriteNode::is_walk) {
                            original.get(index)?.clone()
                        } else {
                            FlowValue::Null
                        };
                        edits.push(edit);
                        items.push(item);
                    }
                    *target = FlowValue::Array(Arc::new(items));
                    for (edit, item) in edits.into_iter().zip(target.as_array_mut()?) {
                        if let Some(child) = edit {
                            pending.push_back((child, item));
                        }
                    }
                }
            }
        }
        Some(result)
    }

    pub(super) fn is_walk(&self) -> bool {
        matches!(self, Self::WalkObject(_) | Self::WalkList(_))
    }

    fn get_child(&self, key: &Key) -> Option<&Self> {
        match (self, key) {
            (Self::WalkObject(node) | Self::SetObject(node), Key::ObjectKey(key)) => {
                node.get_child(key)
            }
            (Self::WalkList(list) | Self::SetList(list), Key::ListIndex(index)) => {
                list.as_node().get_child(index)
            }
            _ => None,
        }
    }

    pub(super) fn get_child_mut(&mut self, key: &Key) -> Option<&mut Self> {
        match (self, key) {
            (Self::WalkObject(node) | Self::SetObject(node), Key::ObjectKey(key)) => {
                node.get_child_mut(key)
            }
            (Self::WalkList(list) | Self::SetList(list), Key::ListIndex(index)) => {
                list.get_child_mut(*index)
            }
            _ => None,
        }
    }

    pub(super) fn insert_child_to_object_node(
        &mut self,
        key: &FlowString,
        child: WriteNode,
    ) -> Option<Self> {
        match self {
            Self::WalkObject(node) | Self::SetObject(node) => node.insert_child(key.clone(), child),
            _ => None,
        }
    }

    /// Apply the writes held under this node to `base`.
    /// Only a walk needs to take the old value out of its parent.
    fn apply(self, base: impl FnOnce() -> Option<FlowValue>) -> Option<FlowValue> {
        match self {
            Self::WalkObject(fields) => {
                let FlowValue::Object(mut object) = base()? else {
                    return None;
                };
                apply_object(fields, &mut object);
                Some(FlowValue::Object(object))
            }
            Self::WalkList(list) => {
                let FlowValue::Array(mut array) = base()? else {
                    return None;
                };
                apply_list(list, Arc::make_mut(&mut array));
                Some(FlowValue::Array(array))
            }
            _ => self.into_replacement(),
        }
    }
}

fn apply_object(fields: Node<FlowString, WriteNode>, object: &mut FlowObject) {
    for (key, child) in fields.into_children() {
        let value = child.apply(|| object.get_mut(&key).map(std::mem::take));
        if let Some(value) = value {
            object.insert(key, value);
        } else {
            object.remove(&key);
        }
    }
}

fn apply_list(list: ListNode, items: &mut Vec<FlowValue>) {
    // Keep the original indexes until
    // every write to this list is done.
    let mut deleted = HashSet::default();
    for (index, child) in list.into_node().into_children() {
        let value = child.apply(|| items.get_mut(index).map(std::mem::take));
        match value {
            Some(value) if index < items.len() => items[index] = value,
            // Items at or beyond the current length
            // are appended in iteration order.
            Some(value) => items.push(value),
            None if index < items.len() => {
                deleted.insert(index);
            }
            None => {}
        }
    }

    remove_deleted_items(items, &deleted);
}

fn remove_deleted_items(items: &mut Vec<FlowValue>, deleted: &HashSet<usize>) {
    if deleted.is_empty() {
        return;
    }
    let mut index = 0;
    items.retain(|_| {
        let keep = !deleted.contains(&index);
        index += 1;
        keep
    });
}

#[cfg(test)]
mod tests {
    use super::*;
    use Tree::{Delete, SetList, SetObject, SetScalar, WalkList, WalkObject};

    // Compare every pending node in insertion order, including empty walks and
    // deleted items that would disappear when constructing the final value.
    #[derive(Debug, PartialEq)]
    enum Tree<'a> {
        WalkObject(Vec<(&'a str, Self)>),
        WalkList(Vec<(usize, Self)>),
        SetObject(Vec<(&'a str, Self)>),
        SetList(Vec<(usize, Self)>),
        SetScalar(FlowValue),
        Delete,
    }

    fn fields(node: &Node<FlowString, WriteNode>) -> Vec<(&str, Tree<'_>)> {
        node.iter_children()
            .map(|(key, child)| (key.as_str(), snapshot(child)))
            .collect()
    }

    fn items(node: &Node<usize, WriteNode>) -> Vec<(usize, Tree<'_>)> {
        node.iter_children()
            .map(|(&index, child)| (index, snapshot(child)))
            .collect()
    }

    fn snapshot(node: &WriteNode) -> Tree<'_> {
        match node {
            WriteNode::WalkObject(node) => WalkObject(fields(node)),
            WriteNode::WalkList(node) => WalkList(items(node.as_node())),
            WriteNode::SetObject(node) => SetObject(fields(node)),
            WriteNode::SetList(node) => SetList(items(node.as_node())),
            WriteNode::SetScalar(value) => SetScalar(value.clone()),
            WriteNode::Delete => Delete,
        }
    }

    fn tree(root: &Root) -> Vec<(&str, Tree<'_>)> {
        fields(root.as_node())
    }

    fn key(name: &str) -> Key {
        Key::ObjectKey(name.into())
    }

    fn object<const N: usize>(entries: [(&str, FlowValue); N]) -> FlowObject {
        entries.into_iter().map(|(k, v)| (k.into(), v)).collect()
    }

    #[test]
    fn replacements_and_deletions_skip_the_base_lookup() {
        let mut lookups = 0;
        let mut lookup = || {
            lookups += 1;
            None
        };
        let replacements = [
            FlowValue::Null,
            FlowValue::from(vec![true, false]),
            FlowValue::from(object([("name", "new".into())])),
        ];
        for value in replacements {
            let child = WriteNode::from(value.clone());
            assert_eq!(previous_value(Some(child), &mut lookup), Some(value));
        }
        assert_eq!(previous_value(Some(WriteNode::Delete), &mut lookup), None);
        assert_eq!(lookups, 0);
    }

    #[test]
    fn deleting_a_replacement_keeps_the_original_field_hidden() {
        let mut base = object([("record", object([("rows", vec![false].into())]).into())]);
        let mut root = Root::default();
        let rows = [key("record"), key("rows")];
        let item = [key("record"), key("rows"), Key::ListIndex(0)];
        root.set(&base, &rows, vec![true, false].into()).unwrap();
        assert_eq!(root.delete(&base, &item), Ok(Some(true.into())));
        assert_eq!(root.construct(&base, &rows), Some(vec![false].into()));
        assert_eq!(root.delete(&base, &rows), Ok(Some(vec![false].into())));
        assert_eq!(root.construct(&base, &rows), None);
        assert_eq!(root.delete(&base, &rows), Ok(None));
        root.apply(&mut base);
        assert!(base["record"].as_object().unwrap().is_empty());
    }

    #[test]
    fn deleting_an_inherited_field_builds_only_the_missing_walks() {
        let details = object([("name", "old".into()), ("other", true.into())]);
        let row = object([("details", details.into())]);
        let mut base = object([("rows", vec![row].into())]);
        let mut root = Root::default();
        let name = [key("rows"), Key::ListIndex(0), key("details"), key("name")];
        root.set(&base, &[key("rows"), Key::ListIndex(1)], false.into())
            .unwrap();
        assert_eq!(root.delete(&base, &name), Ok(Some("old".into())));
        let expected = object([("other", true.into())]);
        assert_eq!(
            root.construct(&base, &name[..3]),
            Some(expected.clone().into())
        );
        root.apply(&mut base);
        assert_eq!(
            Root::default().construct(&base, &name[..3]),
            Some(expected.into())
        );
    }

    #[test]
    fn a_standalone_replacement_round_trips_nested_values() {
        let row = object([("name", "example".into()), ("active", true.into())]);
        let value = FlowValue::from(object([
            ("rows", vec![row].into()),
            ("empty", FlowObject::new().into()),
            ("other", FlowValue::Null),
        ]));
        let node = WriteNode::from(value.clone());
        assert_eq!(node.read(None).as_ref(), Some(&value));
        assert_eq!(FlowValue::from(node), value);
        assert_eq!(WriteNode::Delete.read(None), None);
        assert_eq!(FlowValue::from(WriteNode::Delete), FlowValue::Null);
    }

    #[test]
    fn overwriting_a_replacement_returns_only_its_own_fields() {
        let original = object([("hidden", true.into())]);
        let base = object([("record", original.into())]);
        let mut root = Root::default();
        let record = [key("record")];
        let rows = [key("record"), key("rows")];
        let first = [key("record"), key("rows"), Key::ListIndex(0)];
        let replacement = object([("rows", vec![FlowValue::Null, true.into()].into())]);
        root.set(&base, &record, replacement.into()).unwrap();

        assert_eq!(
            root.set(&base, &first, false.into()),
            Ok(Some(FlowValue::Null))
        );
        assert_eq!(root.delete(&base, &first), Ok(Some(false.into())));
        assert_eq!(root.set(&base, &first, true.into()), Ok(None));
        root.delete(&base, &first).unwrap();
        assert_eq!(
            root.set(&base, &rows, "done".into()),
            Ok(Some(vec![true].into()))
        );
        let expected = object([("rows", "done".into())]);
        assert_eq!(
            root.set(&base, &record, FlowValue::Null),
            Ok(Some(expected.into()))
        );
    }

    #[test]
    fn a_list_walk_needs_the_base_to_return_untouched_items() {
        let base = object([("rows", vec!["a", "b", "c"].into())]);
        let mut root = Root::default();
        let rows = [key("rows")];
        let at = |index| [key("rows"), Key::ListIndex(index)];
        root.set(&base, &at(2), "C".into()).unwrap();
        root.delete(&base, &at(0)).unwrap();

        let standalone = FlowValue::from(root.get(&rows).unwrap().clone());
        assert_eq!(
            standalone,
            FlowValue::from(vec![FlowValue::Null, "C".into()])
        );
        assert_eq!(
            root.set(&base, &rows, FlowValue::Null),
            Ok(Some(vec!["b", "C"].into()))
        );
    }

    #[test]
    fn replacing_and_deleting_a_parent_return_its_edited_value() {
        let original = object([("x", 1_i64.into()), ("y", 2_i64.into())]);
        let base = object([("position", original.into())]);
        let mut root = Root::default();
        let position = [key("position")];
        let x = [key("position"), key("x")];
        let edited = object([("x", 3_i64.into()), ("y", 2_i64.into())]);

        root.set(&base, &x, 3_i64.into()).unwrap();
        assert_eq!(
            root.set(&base, &position, false.into()),
            Ok(Some(edited.clone().into()))
        );

        let mut root = Root::default();
        root.set(&base, &x, 3_i64.into()).unwrap();
        assert_eq!(root.delete(&base, &position), Ok(Some(edited.into())));
        assert_eq!(root.delete(&base, &position), Ok(None));
        assert_eq!(root.set(&base, &position, true.into()), Ok(None));
    }

    #[test]
    fn deleting_a_missing_item_does_not_grow_the_list() {
        let base = object([("rows", vec!["first"].into())]);
        let mut root = Root::default();
        let next = [key("rows"), Key::ListIndex(1)];
        assert_eq!(root.delete(&base, &next), Ok(None));
        assert!(root.is_empty());
        assert_eq!(root.set(&base, &next, "second".into()), Ok(None));
        assert_eq!(root.delete(&base, &next), Ok(Some("second".into())));
        assert_eq!(root.set(&base, &next, "restored".into()), Ok(None));
    }

    #[test]
    fn reading_edits_preserves_siblings_in_a_large_object() {
        let mut fields = FlowObject::new();
        for index in 0..40 {
            fields.insert(format!("field{index}").into(), FlowValue::Null);
        }
        let mut base = object([("record", fields.into())]);
        let mut root = Root::default();
        let record = [key("record")];
        root.set(&base, &[key("record"), key("field0")], vec![true].into())
            .unwrap();
        root.set(&base, &[key("record"), key("field39")], vec![false].into())
            .unwrap();
        root.delete(&base, &[key("record"), key("field5")]).unwrap();

        let visible = root.construct(&base, &record).unwrap();
        assert_eq!(base["record"].as_object().unwrap().len(), 40);
        root.apply(&mut base);
        assert_eq!(visible, base["record"]);
    }

    #[test]
    fn a_missing_subtree_attaches_to_the_existing_parent() {
        let row = object([("details", FlowObject::new().into())]);
        let base = object([("rows", vec![row].into())]);
        let mut root = Root::default();
        let name = [key("rows"), Key::ListIndex(0), key("name")];
        let value = [key("rows"), Key::ListIndex(0), key("details"), key("value")];
        root.set(&base, &name, "a".into()).unwrap();
        root.set(&base, &value, true.into()).unwrap();

        let details = WalkObject(vec![("value", SetScalar(true.into()))]);
        let row = WalkObject(vec![("name", SetScalar("a".into())), ("details", details)]);
        assert_eq!(tree(&root), vec![("rows", WalkList(vec![(0, row)]))]);
    }

    #[test]
    fn a_missing_parent_reports_its_full_path_index_and_preserves_prior_edits() {
        let details = object([("name", "old".into())]);
        let record = object([("details", details.into())]);
        let base = object([("record", record.into())]);
        let mut root = Root::default();
        root.set(&base, &[key("record"), key("active")], true.into())
            .unwrap();

        let path = [key("record"), key("details"), key("missing"), key("name")];
        assert_eq!(
            root.set(&base, &path, "new".into()),
            Err(PathError::MissingKey(2))
        );
        assert_eq!(
            tree(&root),
            vec![(
                "record",
                WalkObject(vec![("active", SetScalar(true.into()))])
            )]
        );

        let path = [key("record"), key("details"), key("name")];
        assert_eq!(root.set(&base, &path, "new".into()), Ok(Some("old".into())));
    }

    #[test]
    fn a_missing_intermediate_item_cannot_append_or_inherit_from_a_replaced_list() {
        let base = object([("rows", vec![FlowObject::new()].into())]);
        let mut root = Root::default();
        let path = [key("rows"), Key::ListIndex(1), key("name")];
        assert_eq!(
            root.set(&base, &path, "new".into()),
            Err(PathError::MissingItem(1))
        );
        assert!(root.is_empty());

        root.set(&base, &[key("rows")], Vec::<FlowValue>::new().into())
            .unwrap();
        let path = [key("rows"), Key::ListIndex(0), key("name")];
        assert_eq!(
            root.set(&base, &path, "new".into()),
            Err(PathError::MissingItem(1))
        );
        assert_eq!(tree(&root), vec![("rows", SetList(vec![]))]);
    }

    #[test]
    fn only_appending_a_set_grows_the_list() {
        let replacement = WriteNode::from(FlowValue::from(vec![true, false]));
        for list in [WriteNode::new_walk_list(2), replacement] {
            let (WriteNode::WalkList(mut node) | WriteNode::SetList(mut node)) = list else {
                panic!("expected a list node from new_walk_list or the array conversion")
            };
            assert_eq!(node.len(), 2);
            node.set(0, false.into()).unwrap();
            node.delete(1);
            assert_eq!(node.len(), 2);

            node.set(2, true.into()).unwrap();
            let previous = node.delete(2);
            assert!(matches!(previous, Some(WriteNode::SetScalar(_))));
            assert_eq!(node.len(), 3);
            node.set(3, FlowObject::new().into()).unwrap();
            let empty_list = FlowValue::from(Vec::<FlowValue>::new());
            node.set(4, empty_list).unwrap();
            assert_eq!(node.len(), 5);
        }
    }

    #[test]
    fn appends_use_the_length_of_the_walk_or_replacement() {
        let base = object([("rows", vec!["a", "b", "c"].into())]);
        let at = |i| [key("rows"), Key::ListIndex(i)];
        let mut root = Root::default();
        assert_eq!(
            root.set(&base, &at(4), "gap".into()),
            Err(PathError::InvalidIndex(1))
        );
        assert!(root.is_empty());
        root.set(&base, &at(3), "d".into()).unwrap();
        assert_eq!(
            root.set(&base, &at(5), "gap".into()),
            Err(PathError::InvalidIndex(1))
        );
        root.set(&base, &at(4), "e".into()).unwrap();
        let rows = WalkList(vec![(3, SetScalar("d".into())), (4, SetScalar("e".into()))]);
        assert_eq!(tree(&root), vec![("rows", rows)]);

        let mut root = Root::default();
        root.set(&base, &[key("rows")], vec!["x"].into()).unwrap();
        assert_eq!(
            root.set(&base, &at(2), "gap".into()),
            Err(PathError::InvalidIndex(1))
        );
        root.set(&base, &at(1), "y".into()).unwrap();
        let rows = SetList(vec![(0, SetScalar("x".into())), (1, SetScalar("y".into()))]);
        assert_eq!(tree(&root), vec![("rows", rows)]);
    }

    #[test]
    fn a_replacement_is_stored_entirely_in_its_children() {
        let mut base = object([("a", object([("old", true.into())]).into())]);
        let mut root = Root::default();
        let a = [key("a")];
        let cell = [key("a"), key("rows"), Key::ListIndex(0), key("v")];
        let row = object([("v", 1_i64.into())]);
        let replacement = object([("rows", vec![row].into())]);
        let expected = |v: i64| {
            let row = SetObject(vec![("v", SetScalar(v.into()))]);
            let rows = SetList(vec![(0, row)]);
            vec![("a", SetObject(vec![("rows", rows)]))]
        };
        root.set(&base, &a, replacement.into()).unwrap();
        assert_eq!(tree(&root), expected(1));
        root.set(&base, &cell, 2_i64.into()).unwrap();
        assert_eq!(tree(&root), expected(2));
        assert!(root.construct(&base, &[key("a"), key("old")]).is_none());
        assert_eq!(
            root.construct(&base, &a).unwrap(),
            FlowValue::from(object([(
                "rows",
                vec![object([("v", 2_i64.into())])].into()
            )]))
        );
        root.delete(&base, &a).unwrap();
        assert_eq!(tree(&root), vec![("a", Delete)]);
        assert!(root.get(&cell).is_none());
        root.apply(&mut base);
        assert!(base.is_empty());
    }

    #[test]
    fn empty_objects_and_lists_stay_distinct() {
        let mut base = FlowObject::new();
        let mut root = Root::default();
        let a = [key("a")];
        let b = [key("b")];
        root.set(&base, &a, FlowObject::new().into()).unwrap();
        root.set(&base, &b, Vec::<FlowValue>::new().into()).unwrap();
        let expected = vec![("a", SetObject(vec![])), ("b", SetList(vec![]))];
        assert_eq!(tree(&root), expected);
        assert_eq!(
            root.set(&base, &[key("a"), Key::ListIndex(0)], true.into()),
            Err(PathError::ExpectedList(1))
        );
        assert_eq!(tree(&root), expected);
        assert_eq!(
            root.set(&base, &[key("b"), key("x")], true.into()),
            Err(PathError::ExpectedObject(1))
        );
        assert_eq!(tree(&root), expected);
        root.apply(&mut base);
        assert!(base["a"].as_object().unwrap().is_empty());
        assert_eq!(base["b"], FlowValue::from(Vec::<FlowValue>::new()));
    }

    #[test]
    fn a_walk_uses_the_keys_of_each_container() {
        let row = object([("name", "a".into())]);
        let mut base = object([("rows", vec![row].into())]);
        let mut root = Root::default();
        let name = [key("rows"), Key::ListIndex(0), key("name")];
        root.set(&base, &name, "b".into()).unwrap();

        let row = WalkObject(vec![("name", SetScalar("b".into()))]);
        let expected = vec![("rows", WalkList(vec![(0, row)]))];
        assert_eq!(tree(&root), expected);

        let wrong_index = [key("rows"), key("0")];
        let wrong_key = [key("rows"), Key::ListIndex(0), Key::ListIndex(0)];
        assert_eq!(
            root.delete(&base, &wrong_index),
            Err(PathError::ExpectedObject(1))
        );
        assert_eq!(tree(&root), expected);
        assert_eq!(
            root.delete(&base, &wrong_key),
            Err(PathError::ExpectedList(2))
        );
        assert_eq!(tree(&root), expected);
        assert!(root.get(&wrong_index).is_none());
        assert!(root.get(&wrong_key).is_none());
        assert_eq!(root.construct(&base, &name), Some("b".into()));
        root.apply(&mut base);
        assert_eq!(
            base["rows"],
            FlowValue::from(vec![object([("name", "b".into())])])
        );
    }

    #[test]
    fn a_parent_write_replaces_the_patched_object() {
        let position = object([("x", 1_i64.into()), ("y", 2_i64.into())]);
        let mut base = object([("position", position.clone().into())]);
        let mut root = Root::default();
        let x = [key("position"), key("x")];
        let y = [key("position"), key("y")];
        root.set(&base, &x, 3_i64.into()).unwrap();
        assert_eq!(
            tree(&root),
            vec![("position", WalkObject(vec![("x", SetScalar(3_i64.into()))]))]
        );
        assert_eq!(root.construct(&base, &y).as_ref(), Some(&2_i64.into()));
        let patched = object([("x", 3_i64.into()), ("y", 2_i64.into())]);
        assert_eq!(root.construct(&base, &x[..1]), Some(patched.into()));
        let replacement = object([("x", FlowValue::Null)]);
        root.set(&base, &x[..1], replacement.into()).unwrap();
        assert_eq!(
            tree(&root),
            vec![(
                "position",
                SetObject(vec![("x", SetScalar(FlowValue::Null))])
            )]
        );
        assert!(root.construct(&base, &y).is_none());
        root.delete(&base, &x).unwrap();
        assert_eq!(tree(&root), vec![("position", SetObject(vec![]))]);
        root.delete(&base, &x).unwrap();
        assert_eq!(tree(&root), vec![("position", SetObject(vec![]))]);
        assert_eq!(base["position"], FlowValue::from(position));
        root.apply(&mut base);
        assert_eq!(base["position"], FlowValue::from(FlowObject::new()));
    }

    #[test]
    fn a_set_replaces_only_its_immediate_scalar_parent() {
        let mut base = object([("a", false.into())]);
        let mut root = Root::default();
        let path = [key("a"), key("b"), key("c")];
        assert_eq!(
            root.set(&base, &path, FlowValue::Null),
            Err(PathError::ExpectedObject(1))
        );
        assert!(root.is_empty());
        assert_eq!(
            root.delete(&base, &path[..2]),
            Err(PathError::ExpectedObject(1))
        );
        assert!(root.is_empty());
        root.set(&base, &path[..2], FlowValue::Null).unwrap();
        assert_eq!(
            tree(&root),
            vec![("a", SetObject(vec![("b", SetScalar(FlowValue::Null))]))]
        );
        root.set(&base, &path, true.into()).unwrap();
        let b = SetObject(vec![("c", SetScalar(true.into()))]);
        assert_eq!(tree(&root), vec![("a", SetObject(vec![("b", b)]))]);
        let expected = object([("b", object([("c", true.into())]).into())]);
        assert_eq!(
            root.construct(&base, &path[..1]).as_ref(),
            Some(&expected.clone().into())
        );
        root.apply(&mut base);
        assert_eq!(base["a"], FlowValue::from(expected));
    }

    #[test]
    fn invalid_paths_leave_no_partial_walks() {
        let base = object([("a", FlowObject::new().into())]);
        let mut root = Root::default();
        let path = [key("a"), key("b"), key("c")];
        assert!(root.get(&[Key::ListIndex(0)]).is_none());
        assert!(root.construct(&base, &[Key::ListIndex(0)]).is_none());
        assert_eq!(root.delete(&base, &[]), Err(PathError::Empty));
        assert!(root.is_empty());
        root.delete(&base, &path[..2]).unwrap();
        assert!(root.is_empty());
        assert_eq!(
            root.set(&base, &path, true.into()),
            Err(PathError::MissingKey(1))
        );
        assert!(root.is_empty());
        root.set(&base, &path[..2], FlowObject::new().into())
            .unwrap();
        assert_eq!(
            tree(&root),
            vec![("a", WalkObject(vec![("b", SetObject(vec![]))]))]
        );
        root.delete(&base, &path[..1]).unwrap();
        assert_eq!(tree(&root), vec![("a", Delete)]);
        assert_eq!(
            root.set(&base, &path, true.into()),
            Err(PathError::Deleted(0))
        );
        assert_eq!(tree(&root), vec![("a", Delete)]);
        assert!(root.construct(&base, &path[..1]).is_none());
    }

    #[test]
    fn a_removed_index_stays_vacant_until_commit() {
        let mut base = object([("rows", vec!["a", "b", "c", "d"].into())]);
        let mut root = Root::default();
        let at = |i| [key("rows"), Key::ListIndex(i)];
        root.delete(&base, &at(0)).unwrap();
        assert_eq!(tree(&root), vec![("rows", WalkList(vec![(0, Delete)]))]);
        assert_eq!(
            root.set(&base, &at(5), "gap".into()),
            Err(PathError::InvalidIndex(1))
        );
        assert_eq!(tree(&root), vec![("rows", WalkList(vec![(0, Delete)]))]);
        root.set(&base, &at(4), "e".into()).unwrap();
        root.delete(&base, &at(1)).unwrap();
        assert!(root.construct(&base, &at(0)).is_none());
        root.set(&base, &at(3), "D".into()).unwrap();
        let rows = WalkList(vec![
            (0, Delete),
            (4, SetScalar("e".into())),
            (1, Delete),
            (3, SetScalar("D".into())),
        ]);
        assert_eq!(tree(&root), vec![("rows", rows)]);
        let expected = FlowValue::from(vec!["c", "D", "e"]);
        assert_eq!(
            root.construct(&base, &[key("rows")]).as_ref(),
            Some(&expected)
        );
        root.apply(&mut base);
        assert_eq!(base["rows"], expected);
    }

    #[test]
    fn deletions_preserve_order_in_base_and_replacement_lists() {
        let rows = [key("rows")];
        let at = |i| [key("rows"), Key::ListIndex(i)];
        let original = FlowValue::from(vec!["a", "b", "c", "d", "e"]);
        let expected = FlowValue::from(vec!["a", "C", "e", "g"]);
        for replace in [false, true] {
            let mut base = object([("rows", original.clone())]);
            let mut root = Root::default();
            if replace {
                root.set(&base, &rows, original.clone()).unwrap();
            }
            root.delete(&base, &at(3)).unwrap();
            root.set(&base, &at(5), "f".into()).unwrap();
            root.delete(&base, &at(1)).unwrap();
            root.delete(&base, &at(1)).unwrap();
            root.delete(&base, &at(5)).unwrap();
            root.set(&base, &at(6), "g".into()).unwrap();
            root.set(&base, &at(2), "C".into()).unwrap();

            let pending = if replace {
                SetList(vec![
                    (0, SetScalar("a".into())),
                    (1, Delete),
                    (2, SetScalar("C".into())),
                    (3, Delete),
                    (4, SetScalar("e".into())),
                    (5, Delete),
                    (6, SetScalar("g".into())),
                ])
            } else {
                WalkList(vec![
                    (3, Delete),
                    (5, Delete),
                    (1, Delete),
                    (6, SetScalar("g".into())),
                    (2, SetScalar("C".into())),
                ])
            };
            assert_eq!(tree(&root), vec![("rows", pending)]);

            assert_eq!(root.construct(&base, &at(6)), Some("g".into()));
            assert_eq!(root.construct(&base, &rows).as_ref(), Some(&expected));
            assert_eq!(base["rows"], original);
            root.apply(&mut base);
            assert_eq!(base["rows"], expected);
        }
    }

    #[test]
    fn replacing_an_edited_list_discards_its_pending_children() {
        let rows = [key("rows")];
        let row = |name: &str| object([("name", name.into())]);
        let base = object([("rows", vec![row("a"), row("b"), row("c")].into())]);
        let mut root = Root::default();
        root.delete(&base, &[key("rows"), Key::ListIndex(0)])
            .unwrap();
        let name = [key("rows"), Key::ListIndex(2), key("name")];
        root.set(&base, &name, "C".into()).unwrap();
        let edited = WalkObject(vec![("name", SetScalar("C".into()))]);
        assert_eq!(
            tree(&root),
            vec![("rows", WalkList(vec![(0, Delete), (2, edited)]))]
        );
        let expected = FlowValue::from(vec![row("b"), row("C")]);
        assert_eq!(root.construct(&base, &rows).as_ref(), Some(&expected));
        root.set(&base, &rows, FlowValue::Null).unwrap();
        assert_eq!(tree(&root), vec![("rows", SetScalar(FlowValue::Null))]);
        assert_eq!(root.construct(&base, &rows), Some(FlowValue::Null));
    }

    #[test]
    fn items_in_a_replacement_are_nodes_too() {
        let mut base = FlowObject::new();
        let mut root = Root::default();
        let rows = [key("rows")];
        let cell = [key("rows"), Key::ListIndex(1), key("cell")];
        root.set(
            &base,
            &rows,
            vec![FlowValue::Null, FlowObject::new().into()].into(),
        )
        .unwrap();
        root.delete(&base, &[key("rows"), Key::ListIndex(0)])
            .unwrap();
        let empty_row = vec![("rows", SetList(vec![(0, Delete), (1, SetObject(vec![]))]))];
        assert_eq!(tree(&root), empty_row);
        root.set(&base, &cell, "x".into()).unwrap();
        let row = SetObject(vec![("cell", SetScalar("x".into()))]);
        assert_eq!(
            tree(&root),
            vec![("rows", SetList(vec![(0, Delete), (1, row)]))]
        );
        root.delete(&base, &cell).unwrap();
        assert_eq!(tree(&root), empty_row);
        assert_eq!(
            root.delete(&base, &[key("rows"), Key::ListIndex(0), key("cell")]),
            Err(PathError::Deleted(1))
        );
        assert_eq!(tree(&root), empty_row);
        root.apply(&mut base);
        assert_eq!(base["rows"], FlowValue::from(vec![FlowObject::new()]));
    }
}
