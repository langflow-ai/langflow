//! A convenient interface
//! for representing edits
//! to JSON objects.
//!
//! Uses [`super::path_tree::Node`]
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

use std::hash::Hash;
use std::sync::Arc;

use super::path_tree::Node;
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
    node: Node<FlowString, PathNode>,
}

/// Inserting at index `len` increments `len`.
/// Deletions mark items without changing `len`.
#[derive(Debug, Clone)]
pub struct ListNode {
    node: Node<usize, PathNode>,
    len: usize,
}

impl ListNode {
    /// The current list length.
    #[must_use]
    pub fn len(&self) -> usize {
        self.len
    }

    /// Whether the current list length is zero.
    #[must_use]
    pub fn is_empty(&self) -> bool {
        self.len == 0
    }

    /// The pending edits, in insertion order.
    #[must_use]
    pub fn as_node(&self) -> &Node<usize, PathNode> {
        &self.node
    }

    pub(super) fn insert_child(&mut self, index: usize, child: PathNode) -> Option<PathNode> {
        if index == self.len {
            self.len += 1;
        }
        self.node.insert_child(index, child)
    }

    // An intermediate step has already resolved to an item in the base list.
    pub(super) fn insert_child_and_get_mut(
        &mut self,
        index: usize,
        child: PathNode,
    ) -> &mut PathNode {
        self.node.insert_child_and_get_mut(index, child)
    }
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
pub enum PathNode {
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

impl PathNode {
    /// Track edits to an existing object.
    #[must_use]
    pub fn new_walk_object() -> Self {
        Self::WalkObject(Node::default())
    }
    /// Track edits to an existing list of length `len`.
    #[must_use]
    pub fn new_walk_list(len: usize) -> Self {
        Self::WalkList(ListNode {
            node: Node::default(),
            len,
        })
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

impl From<PathNode> for FlowValue {
    /// Materialize a node without a base. Only edited fields are available.
    /// Unspecified list slots and a standalone deletion become JSON null.
    fn from(value: PathNode) -> Self {
        read(None, Some(&value)).unwrap_or_default()
    }
}

impl From<FlowValue> for PathNode {
    /// Create a [`PathNode`] from a [`FlowValue`].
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
                let len = items.len();
                let mut node = Node::default();
                for (index, item) in Arc::unwrap_or_clone(items).into_iter().enumerate() {
                    node.insert_child(index, Self::from(item));
                }
                Self::SetList(ListNode { node, len })
            }
            _ => Self::SetScalar(value),
        }
    }
}

impl Root {
    /// Read the root node.
    #[must_use]
    pub fn as_node(&self) -> &Node<FlowString, PathNode> {
        &self.node
    }

    /// Whether the tree is empty (excluding the root).
    #[must_use]
    pub fn is_empty(&self) -> bool {
        self.node.is_empty()
    }

    fn get_child(&self, key: &Key) -> Option<&PathNode> {
        match key {
            Key::ObjectKey(key) => self.node.get_child(key),
            Key::ListIndex(_) => None,
        }
    }

    /// The `PathNode` at `path`, if there is one.
    #[must_use]
    pub fn get(&self, path: &[Key]) -> Option<&PathNode> {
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

        let mut value = object.lookup(first);
        let mut node = self.get_child(first);

        for key in rest {
            value = if node.is_none_or(PathNode::is_walk) {
                value?.lookup(key)
            } else {
                None
            };
            node = node.and_then(|node| node.get_child(key));
        }
        read(value, node)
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
        let mut root = PathNode::WalkObject(std::mem::take(&mut self.node));
        let result = super::write::write(path, value, &mut root, &FlowValue::Object(base.clone()));
        // Even a one-key path replaces a child. An empty path is rejected.
        let PathNode::WalkObject(node) = root else {
            unreachable!("set: write replaced the root object instead of a child")
        };
        self.node = node;
        result
    }

    /// Delete a field or list item and return its value if it existed.
    ///
    /// # Errors
    ///
    /// [`PathError`] if a parent is missing or the path cannot be followed.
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
        let mut value = base.get(first);
        let mut node = self.node.get_child(first);
        for (parent_index, key) in rest.iter().enumerate() {
            let key_index = parent_index + 1;
            let accepts_key = if let Some(parent) = node {
                match parent {
                    PathNode::Delete => return Err(PathError::Deleted(parent_index)),
                    PathNode::WalkObject(_) | PathNode::SetObject(_) => {
                        matches!(key, Key::ObjectKey(_))
                    }
                    PathNode::WalkList(_) | PathNode::SetList(_) => {
                        matches!(key, Key::ListIndex(_))
                    }
                    PathNode::SetScalar(_) => false,
                }
            } else {
                let Some(parent) = value else {
                    return Err(match path[parent_index] {
                        Key::ObjectKey(_) => PathError::MissingKey(parent_index),
                        Key::ListIndex(_) => PathError::MissingItem(parent_index),
                    });
                };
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

            // A replacement hides the entire original subtree.
            if node.is_some_and(|parent| !parent.is_walk()) {
                value = None;
            } else {
                value = value.and_then(|parent| parent.lookup(key));
            }
            node = node.and_then(|parent| parent.get_child(key));
        }
        let previous = read(value, node);
        if previous.is_some() {
            self.record_delete(base, path, value.is_some());
        }
        Ok(previous)
    }

    // Only called for a validated path with a visible value.
    fn record_delete(&mut self, base: &FlowObject, path: &[Key], in_base: bool) {
        let (target_key, parents) = path
            .split_last()
            .expect("record_delete: delete already rejected an empty path");
        let mut root = PathNode::WalkObject(std::mem::take(&mut self.node));
        let mut parent = &mut root;
        let object = FlowValue::Object(base.clone());
        let mut current = Some(&object);
        for (index, key) in parents.iter().enumerate() {
            current = current.and_then(|parent| parent.lookup(key));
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
            let walk = match current {
                Some(FlowValue::Object(_)) => PathNode::new_walk_object(),
                Some(FlowValue::Array(items)) => PathNode::new_walk_list(items.len()),
                _ => unreachable!(
                    "record_delete: path[{index}] has children but the base value is missing or scalar"
                ),
            };
            // SetObject and SetList already store every child. Only WalkObject
            // and WalkList can have a child that exists solely in the base.
            parent = match (parent, key) {
                (PathNode::WalkObject(fields), Key::ObjectKey(key)) => {
                    fields.insert_child_and_get_mut(key.clone(), walk)
                }
                (PathNode::WalkList(list), Key::ListIndex(pos)) => {
                    list.insert_child_and_get_mut(*pos, walk)
                }
                _ => unreachable!(
                    "record_delete: expected a WalkObject for a field or a WalkList for an index at path[{index}]"
                ),
            };
        }
        match (parent, target_key) {
            (PathNode::WalkObject(fields) | PathNode::SetObject(fields), Key::ObjectKey(key)) => {
                // A new field can disappear entirely. An inherited field needs
                // a deletion marker so it won't reappear on the next read.
                if in_base {
                    fields.insert_child(key.clone(), PathNode::Delete);
                } else {
                    fields.remove_child(key);
                }
            }
            (PathNode::WalkList(list) | PathNode::SetList(list), Key::ListIndex(index)) => {
                // Keep indexes stable until the batch is applied.
                list.insert_child(*index, PathNode::Delete);
            }
            // delete checked the key type before this pass. Creating the
            // missing walk nodes above preserves each container's type.
            _ => {
                unreachable!("record_delete: the final key no longer matches its parent container")
            }
        }
        let PathNode::WalkObject(node) = root else {
            unreachable!("record_delete replaced the root object instead of deleting a child")
        };
        self.node = node;
    }

    /// Fold the writes into the same
    /// base used to build this tree.
    /// List deletions preserve the
    /// order of the remaining items.
    pub fn apply(self, base: &mut FlowObject) {
        let value = FlowValue::Object(std::mem::take(base));
        if let Some(FlowValue::Object(object)) = PathNode::WalkObject(self.node).apply(Some(value))
        {
            *base = object;
        }
    }
}

impl FlowObject {
    fn lookup(&self, key: &Key) -> Option<&FlowValue> {
        self.get(key.as_object_key()?)
    }
}

impl FlowValue {
    fn lookup(&self, key: &Key) -> Option<&FlowValue> {
        match (self, key) {
            (Self::Object(object), _) => object.lookup(key),
            (Self::Array(items), Key::ListIndex(index)) => items.get(*index),
            _ => None,
        }
    }
}

/// Build the visible value one level at a time, leaving the pending tree intact.
pub(super) fn read(base: Option<&FlowValue>, node: Option<&PathNode>) -> Option<FlowValue> {
    let Some(node) = node else {
        return base.cloned();
    };
    match node {
        PathNode::Delete => return None,
        PathNode::SetScalar(value) => return Some(value.clone()),
        _ => {}
    }
    let mut result = base.cloned().unwrap_or_default();
    // Each pair links an edit to the slot it fills in the result.
    let mut level = vec![(node, &mut result)];
    let mut next = Vec::new();
    while !level.is_empty() {
        for (node, target) in level.drain(..) {
            match node {
                PathNode::SetScalar(value) => *target = value.clone(),
                // Object fields are removed and list items skipped before
                // queuing the next level. A deletion has no output slot.
                PathNode::Delete => {
                    unreachable!("read: a deleted child was queued to fill an output slot")
                }
                PathNode::WalkObject(fields) | PathNode::SetObject(fields) => {
                    if !node.is_walk() || !target.is_object() {
                        *target = FlowObject::new().into();
                    }
                    let object = target.as_object_mut()?;
                    // Finish structural changes before borrowing child slots.
                    for (key, child) in fields.iter_children() {
                        if matches!(child, PathNode::Delete) {
                            object.remove(key);
                        } else if !object.contains_key(key) {
                            object.insert(key.clone(), FlowValue::Null);
                        }
                    }
                    object.for_each_mut(|key, slot| {
                        if let Some(child) = fields.get_child(key) {
                            next.push((child, slot));
                        }
                    });
                }
                PathNode::WalkList(list) | PathNode::SetList(list) => {
                    let original = if node.is_walk() {
                        target.as_array()
                    } else {
                        None
                    };
                    // Process original indexes in order. When a deletion closes
                    // a gap, its later siblings move with their pending edits.
                    let mut items = Vec::with_capacity(list.len());
                    let mut edits = Vec::with_capacity(list.len());
                    for index in 0..list.len() {
                        let edit = list.node.get_child(&index);
                        if matches!(edit, Some(PathNode::Delete)) {
                            continue;
                        }
                        let previous = original.and_then(|values| values.get(index));
                        edits.push(edit);
                        items.push(previous.cloned().unwrap_or_default());
                    }
                    *target = FlowValue::Array(Arc::new(items));
                    for (edit, slot) in edits.into_iter().zip(target.as_array_mut()?) {
                        if let Some(child) = edit {
                            next.push((child, slot));
                        }
                    }
                }
            }
        }
        std::mem::swap(&mut level, &mut next);
    }
    Some(result)
}

impl PathNode {
    fn is_walk(&self) -> bool {
        matches!(self, Self::WalkObject(_) | Self::WalkList(_))
    }

    fn get_child(&self, key: &Key) -> Option<&Self> {
        match (self, key) {
            (Self::WalkObject(node) | Self::SetObject(node), Key::ObjectKey(key)) => {
                node.get_child(key)
            }
            (Self::WalkList(list) | Self::SetList(list), Key::ListIndex(index)) => {
                list.node.get_child(index)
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
                list.node.get_child_mut(index)
            }
            _ => None,
        }
    }

    pub(super) fn insert_child_to_object_node(
        &mut self,
        key: &FlowString,
        child: PathNode,
    ) -> Option<Self> {
        match self {
            Self::WalkObject(node) | Self::SetObject(node) => node.insert_child(key.clone(), child),
            _ => None,
        }
    }

    /// Apply the writes held under this node to `base`.
    fn apply(self, base: Option<FlowValue>) -> Option<FlowValue> {
        match self {
            Self::Delete => None,
            Self::SetScalar(value) => Some(value),
            Self::SetObject(node) => {
                let mut object = FlowObject::new();
                for (key, child) in node.into_children() {
                    if let Some(value) = child.apply(None) {
                        object.insert(key, value);
                    }
                }
                Some(FlowValue::Object(object))
            }
            Self::SetList(ListNode { node, .. }) => {
                // New items are inserted in index order.
                let items = node
                    .into_children()
                    .filter_map(|(_, child)| child.apply(None))
                    .collect();
                Some(FlowValue::Array(Arc::new(items)))
            }
            Self::WalkObject(node) => {
                let FlowValue::Object(mut object) = base? else {
                    return None;
                };
                for (key, child) in node.into_children() {
                    let previous = object.get_mut(&key).map(std::mem::take);
                    if let Some(value) = child.apply(previous) {
                        object.insert(key, value);
                    } else {
                        object.remove(&key);
                    }
                }
                Some(FlowValue::Object(object))
            }
            Self::WalkList(ListNode { node, .. }) => {
                let FlowValue::Array(mut array) = base? else {
                    return None;
                };
                let items = Arc::make_mut(&mut array);
                // Keep the original indexes until
                // every write to this list is done.
                let mut deleted = HashSet::default();
                for (index, child) in node.into_children() {
                    let previous = items.get_mut(index).map(std::mem::take);
                    match child.apply(previous) {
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
                Some(FlowValue::Array(array))
            }
        }
    }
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

    fn fields(node: &Node<FlowString, PathNode>) -> Vec<(&str, Tree<'_>)> {
        node.iter_children()
            .map(|(key, child)| (key.as_str(), snapshot(child)))
            .collect()
    }

    fn items(node: &Node<usize, PathNode>) -> Vec<(usize, Tree<'_>)> {
        node.iter_children()
            .map(|(&index, child)| (index, snapshot(child)))
            .collect()
    }

    fn snapshot(node: &PathNode) -> Tree<'_> {
        match node {
            PathNode::WalkObject(node) => WalkObject(fields(node)),
            PathNode::WalkList(node) => WalkList(items(node.as_node())),
            PathNode::SetObject(node) => SetObject(fields(node)),
            PathNode::SetList(node) => SetList(items(node.as_node())),
            PathNode::SetScalar(value) => SetScalar(value.clone()),
            PathNode::Delete => Delete,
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
    fn a_standalone_replacement_round_trips_nested_values() {
        let row = object([("name", "example".into()), ("active", true.into())]);
        let value = FlowValue::from(object([
            ("rows", vec![row].into()),
            ("empty", FlowObject::new().into()),
            ("other", FlowValue::Null),
        ]));
        let node = PathNode::from(value.clone());
        assert_eq!(FlowValue::from(node), value);
        assert_eq!(FlowValue::from(PathNode::Delete), FlowValue::Null);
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
    fn only_appending_a_set_grows_the_list() {
        let replacement = PathNode::from(FlowValue::from(vec![true, false]));
        for list in [PathNode::new_walk_list(2), replacement] {
            let (PathNode::WalkList(mut node) | PathNode::SetList(mut node)) = list else {
                panic!("expected a list node from new_walk_list or the array conversion")
            };
            assert_eq!(node.len(), 2);
            node.insert_child(0, PathNode::SetScalar(false.into()));
            node.insert_child(1, PathNode::Delete);
            assert_eq!(node.len(), 2);

            node.insert_child(2, PathNode::SetScalar(true.into()));
            let previous = node.insert_child(2, PathNode::Delete);
            assert!(matches!(previous, Some(PathNode::SetScalar(_))));
            assert_eq!(node.len(), 3);
            node.insert_child(3, PathNode::new_set_object());
            let empty_list = PathNode::from(FlowValue::from(Vec::<FlowValue>::new()));
            node.insert_child(4, empty_list);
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
