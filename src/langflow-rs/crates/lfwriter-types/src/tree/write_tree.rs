//! A convenient interface
//! for representing edits
//! within JSON objects.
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

use std::sync::Arc;

pub use super::error::{ApplyError, PathError};
use super::write::{Write, write};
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

impl Default for WriteNode {
    fn default() -> Self {
        Self::new_walk_object()
    }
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

impl From<WriteNode> for FlowValue {
    /// Create a [`FlowValue`] from a [`WriteNode`].
    fn from(value: WriteNode) -> Self {
        value.into_replacement().unwrap_or(Self::Null)
    }
}

impl From<FlowValue> for WriteNode {
    /// Create a [`WriteNode`] from a [`FlowValue`].
    fn from(value: FlowValue) -> Self {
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

impl WriteNode {
    /// Read the children of an object node.
    #[must_use]
    pub fn as_node(&self) -> Option<&Node<FlowString, Self>> {
        match self {
            Self::WalkObject(node) | Self::SetObject(node) => Some(node),
            _ => None,
        }
    }

    /// Whether there are no pending edits.
    #[must_use]
    pub fn is_empty(&self) -> bool {
        match self {
            Self::WalkObject(node) => node.is_empty(),
            Self::WalkList(list) => list.as_node().is_empty(),
            _ => false,
        }
    }

    /// The `WriteNode` at `path`, if there is one.
    #[must_use]
    pub fn get(&self, path: &[Key]) -> Option<&WriteNode> {
        if path.is_empty() {
            return None;
        }
        let mut node = self;
        for key in path {
            node = node.get_child(key)?;
        }
        Some(node)
    }

    /// Return the value
    /// obtained by walking
    /// along `path` in `object`,
    /// but replacing each value
    /// obtained from `object`
    /// with the corresponding node's
    /// value in this node's subtree,
    /// when there is such a node.
    ///
    /// # Errors
    ///
    /// [`ApplyError`] if pending edits cannot be applied at `path`.
    pub fn construct(
        &self,
        object: &FlowObject,
        path: &[Key],
    ) -> Result<Option<FlowValue>, ApplyError> {
        if !matches!(self, Self::WalkObject(_)) {
            return Err(ApplyError::ExpectedObject);
        }
        self.construct_value(&FlowValue::Object(object.clone()), path)
    }

    fn construct_value(
        &self,
        object: &FlowValue,
        path: &[Key],
    ) -> Result<Option<FlowValue>, ApplyError> {
        if path.is_empty() {
            return Ok(None);
        }
        let mut node = Some(self);
        let mut value = Some(object);
        for key in path {
            node = node.and_then(|parent| parent.get_child(key));
            value = if node.is_none_or(WriteNode::is_walk) {
                value.and_then(|parent| parent.lookup(key))
            } else {
                None
            };
        }
        previous_value(node, value)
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
        write(path, Write::Value(value), self, base)
    }

    /// Mark the field at `path`
    /// (found by traversing `base`
    /// and this tree) for deletion,
    /// and return the previous value
    /// stored there, if any.
    ///
    /// Note: deletion
    /// of `path` does not undo
    /// earlier edits to `path`.
    /// For every field that exists
    /// in `base` and is marked for deletion
    /// by this function, subsequently
    /// calling [`Self::apply`] will
    /// remove it from `base`
    /// even if an earlier edit was
    /// made at that field.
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
        write(path, Write::Delete, self, base)
    }

    /// Overwrite every part
    /// of the `base` object
    /// that is defined by this
    /// tree's branches.
    ///
    /// # Errors
    ///
    /// [`ApplyError`] if a required object or list is missing or has the wrong type.
    pub fn apply(self, base: &mut FlowObject) -> Result<(), ApplyError> {
        *base = self.apply_owned(base.clone())?;
        Ok(())
    }

    /// Reuse the original object when the caller no longer needs it for rollback.
    ///
    /// # Errors
    ///
    /// Returns the same errors as [`Self::apply`].
    pub fn apply_owned(&self, base: FlowObject) -> Result<FlowObject, ApplyError> {
        if !matches!(self, Self::WalkObject(_)) {
            return Err(ApplyError::ExpectedObject);
        }
        let ApplyResult::Value(FlowValue::Object(updated)) =
            self.apply_to_value(Some(FlowValue::Object(base)))?
        else {
            unreachable!("a successful WalkObject edit always returns an object")
        };
        Ok(updated)
    }
}

impl FlowValue {
    pub(super) fn lookup(&self, key: &Key) -> Option<&FlowValue> {
        match (self, key) {
            (Self::Object(object), Key::ObjectKey(key)) => object.get(key),
            (Self::Array(items), Key::ListIndex(index)) => items.get(*index),
            _ => None,
        }
    }
}

/// Return the value displaced by a write or deletion.
/// Only use this when node and base represent
/// the same part along a path
pub(super) fn previous_value(
    node: Option<&WriteNode>,
    base: Option<&FlowValue>,
) -> Result<Option<FlowValue>, ApplyError> {
    match node {
        None => Ok(base.cloned()),
        Some(node) => match node.apply_to_value(base.cloned())? {
            ApplyResult::Value(value) => Ok(Some(value)),
            ApplyResult::Delete => Ok(None),
        },
    }
}

#[derive(Debug, PartialEq, Eq)]
enum ApplyResult {
    Value(FlowValue),
    Delete,
}

impl ApplyResult {
    fn expect_value(self) -> FlowValue {
        match self {
            Self::Value(value) => value,
            Self::Delete => unreachable!("deletions were handled before applying this edit"),
        }
    }
}

impl WriteNode {
    /// Consume a standalone edit, moving its keys and values into the result.
    pub(super) fn into_replacement(self) -> Option<FlowValue> {
        match self {
            Self::Delete => None,
            Self::SetScalar(value) => Some(value),
            Self::SetObject(fields) | Self::WalkObject(fields) => {
                let mut object = FlowObject::new();
                for (key, child) in fields.into_children() {
                    if let Some(value) = child.into_replacement() {
                        object.insert(key, value);
                    }
                }
                Some(FlowValue::Object(object))
            }
            Self::SetList(list) => {
                let items = list
                    .into_node()
                    .into_children()
                    .filter_map(|(_, child)| child.into_replacement());
                Some(items.collect())
            }
            Self::WalkList(list) => {
                let len = list.len();
                let mut edits = list.into_node();
                let items =
                    (0..len).filter_map(|index| edits.remove_child(&index)?.into_replacement());
                Some(items.collect())
            }
        }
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

    /// Overwrite every part
    /// of the `base` value
    /// that is defined by this
    /// tree's branches.
    fn apply_to_value(&self, base: Option<FlowValue>) -> Result<ApplyResult, ApplyError> {
        match (self, base) {
            // A deletion (of some item in an object or list)
            (Self::Delete, _) => Ok(ApplyResult::Delete),
            // A scalar.
            (Self::SetScalar(value), _) => Ok(ApplyResult::Value(value.clone())),
            // A new object.
            (Self::SetObject(fields), _) => {
                let mut object = FlowObject::new();
                for (key, child) in fields.iter_children() {
                    if let ApplyResult::Value(value) = child.apply_to_value(None)? {
                        object.insert(key.clone(), value);
                    }
                }
                Ok(ApplyResult::Value(FlowValue::Object(object)))
            }
            // Edits to an existing object.
            (Self::WalkObject(node), Some(FlowValue::Object(mut object))) => {
                for (key, child) in node.iter_children() {
                    if matches!(child, Self::Delete) {
                        object.remove(key);
                        continue;
                    }
                    if let Some(child_value) = object.get_mut(key) {
                        *child_value = child
                            .apply_to_value(Some(std::mem::take(child_value)))?
                            .expect_value();
                    } else {
                        let value = child.apply_to_value(None)?.expect_value();
                        object.insert(key.clone(), value);
                    }
                }
                Ok(ApplyResult::Value(FlowValue::Object(object)))
            }
            // Object edits at a missing path.
            (Self::WalkObject(_), None) => Err(ApplyError::MissingObject),
            // Object edits at a path that holds a list or scalar value.
            (Self::WalkObject(_), Some(_)) => Err(ApplyError::ExpectedObject),
            // A new list.
            (Self::SetList(list), _) => {
                let mut items = Vec::with_capacity(list.len());
                for (_, child) in list.as_node().iter_children() {
                    if let ApplyResult::Value(value) = child.apply_to_value(None)? {
                        items.push(value);
                    }
                }
                Ok(ApplyResult::Value(FlowValue::Array(Arc::new(items))))
            }
            // Edits to an existing list.
            (Self::WalkList(list_node), Some(FlowValue::Array(mut array))) => {
                let list = Arc::make_mut(&mut array);
                let node = list_node.as_node();
                list.resize(list_node.len(), FlowValue::Null);

                // Keep original indexes until every edit has been applied.
                let mut deleted = HashSet::default();
                for (&index, child) in node.iter_children() {
                    if matches!(child, Self::Delete) {
                        deleted.insert(index);
                        continue;
                    }
                    let slot = &mut list[index];
                    *slot = child
                        .apply_to_value(Some(std::mem::take(slot)))?
                        .expect_value();
                }
                if !deleted.is_empty() {
                    let mut index = 0;
                    list.retain(|_| {
                        let keep = !deleted.contains(&index);
                        index += 1;
                        keep
                    });
                }
                Ok(ApplyResult::Value(FlowValue::Array(array)))
            }
            // List edits at a missing path.
            (Self::WalkList(_), None) => Err(ApplyError::MissingList),
            // List edits at a path that holds an object or scalar value.
            (Self::WalkList(_), Some(_)) => Err(ApplyError::ExpectedList),
        }
    }
}

#[cfg(test)]
mod tests {
    use crate::tree::Key::ListIndex;
    use crate::tree::{ApplyError, Key, PathError, WriteNode};
    use crate::types::{FlowObject, FlowValue};

    // Check both the pending read and the committed field against the same expected value.
    #[track_caller]
    fn assert_field(root: &WriteNode, base: &FlowObject, name: &str, expected: FlowValue) {
        assert_eq!(
            root.construct(base, &[key(name)]).unwrap().as_ref(),
            Some(&expected)
        );
        let mut expected_base = base.clone();
        expected_base.insert(name.into(), expected);
        let mut applied = base.clone();
        root.clone().apply(&mut applied).unwrap();
        assert_eq!(applied, expected_base);
    }

    fn key(name: &str) -> Key {
        Key::ObjectKey(name.into())
    }

    fn object<const N: usize>(entries: [(&str, FlowValue); N]) -> FlowObject {
        entries.into_iter().map(|(k, v)| (k.into(), v)).collect()
    }

    #[test]
    fn walking_a_container_distinguishes_missing_values_from_wrong_types() {
        let object = WriteNode::new_walk_object();
        let list = WriteNode::new_walk_list(0);
        assert_eq!(object.apply_to_value(None), Err(ApplyError::MissingObject));
        assert_eq!(list.apply_to_value(None), Err(ApplyError::MissingList));
        assert_eq!(
            object.apply_to_value(Some(FlowValue::Null)),
            Err(ApplyError::ExpectedObject)
        );
        assert_eq!(
            list.apply_to_value(Some(FlowValue::Null)),
            Err(ApplyError::ExpectedList)
        );
    }

    #[test]
    fn deleting_a_replacement_also_removes_the_original() {
        let path = [key("value")];
        for value in [
            FlowValue::Null,
            vec![true].into(),
            object([("x", false.into())]).into(),
        ] {
            let mut base = object([("value", true.into())]);
            let mut root = WriteNode::new_walk_object();
            assert_eq!(root.set(&base, &path, value.clone()), Ok(Some(true.into())));
            assert_field(&root, &base, "value", value.clone());
            assert_eq!(root.delete(&base, &path), Ok(Some(value)));
            assert_eq!(root.construct(&base, &path), Ok(None));
            assert_eq!(root.delete(&base, &path), Ok(None));
            root.apply(&mut base).unwrap();
            assert!(base.is_empty());
        }
    }

    #[test]
    fn deleting_a_nested_replacement_keeps_the_original_hidden() {
        let record = object([("rows", vec!["original"].into())]);
        let base = object([("record", record.into())]);
        let mut root = WriteNode::new_walk_object();
        let rows = [key("record"), key("rows")];
        root.set(&base, &rows, vec![true, false].into()).unwrap();
        root.delete(&base, &[key("record"), key("rows"), ListIndex(0)])
            .unwrap();
        assert_eq!(root.delete(&base, &rows), Ok(Some(vec![false].into())));
        assert_eq!(root.construct(&base, &rows), Ok(None));
        assert_field(&root, &base, "record", FlowObject::new().into());
    }

    #[test]
    fn deleting_a_new_field_cancels_its_pending_write() {
        let base = FlowObject::new();
        let mut root = WriteNode::new_walk_object();
        let path = [key("new")];
        root.set(&base, &path, true.into()).unwrap();
        assert_eq!(root.delete(&base, &path), Ok(Some(true.into())));
        assert!(root.is_empty());
    }

    #[test]
    fn nested_replacements_preserve_siblings_and_empty_containers() {
        let row = object([
            ("left", true.into()),
            ("empty", FlowObject::new().into()),
            ("right", false.into()),
        ]);
        let items = vec![FlowValue::Null, row.into(), Vec::<FlowValue>::new().into()];
        let value = FlowValue::from(object([("rows", items.into()), ("other", "keep".into())]));
        assert_eq!(FlowValue::from(WriteNode::from(value.clone())), value);
        assert_eq!(FlowValue::from(WriteNode::Delete), FlowValue::Null);

        let base = object([("record", "old".into()), ("sibling", true.into())]);
        let mut root = WriteNode::new_walk_object();
        root.set(&base, &[key("record")], value.clone()).unwrap();
        assert_field(&root, &base, "record", value);
    }

    #[test]
    fn replacing_an_ancestor_returns_the_edited_subtree() {
        let base = object([("record", object([("old", true.into())]).into())]);
        let mut root = WriteNode::new_walk_object();
        let cell = [key("record"), key("rows"), ListIndex(0), key("v")];
        let row = |v: i64| object([("v", v.into())]);
        let record = object([("rows", vec![row(1)].into())]);
        root.set(&base, &cell[..1], record.into()).unwrap();
        assert_eq!(root.set(&base, &cell, 2_i64.into()), Ok(Some(1_i64.into())));
        let pending = root.get(&cell).unwrap().clone();
        assert_eq!(FlowValue::from(pending), FlowValue::from(2_i64));
        assert_eq!(
            root.construct(&base, &[key("record"), key("old")]),
            Ok(None)
        );

        let edited = vec![row(2)];
        assert_eq!(
            root.set(&base, &cell[..2], "done".into()),
            Ok(Some(edited.into()))
        );
        assert_eq!(root.construct(&base, &cell), Ok(None));
        assert!(root.get(&cell).is_none());
        let expected = object([("rows", "done".into())]);
        assert_eq!(
            root.set(&base, &cell[..1], FlowValue::Null),
            Ok(Some(expected.into()))
        );
    }

    #[test]
    fn replacing_an_edited_parent_hides_its_old_fields() {
        let position = object([("x", 1_i64.into()), ("y", 2_i64.into())]);
        let base = object([("position", position.into())]);
        let mut root = WriteNode::new_walk_object();
        let x = [key("position"), key("x")];
        let y = [key("position"), key("y")];
        root.set(&base, &x, 3_i64.into()).unwrap();
        assert_eq!(root.construct(&base, &x), Ok(Some(3_i64.into())));
        assert_eq!(root.construct(&base, &y), Ok(Some(2_i64.into())));
        let patched = object([("x", 3_i64.into()), ("y", 2_i64.into())]);
        let replacement = object([("x", FlowValue::Null)]);
        assert_eq!(
            root.set(&base, &x[..1], replacement.into()),
            Ok(Some(patched.into()))
        );
        assert_eq!(root.construct(&base, &y), Ok(None));
        assert_eq!(root.delete(&base, &y), Ok(None));
        let hidden = [key("position"), key("y"), key("z")];
        assert_eq!(root.delete(&base, &hidden), Err(PathError::MissingKey(1)));
        assert_eq!(root.delete(&base, &x), Ok(Some(FlowValue::Null)));
        assert_eq!(root.delete(&base, &x), Ok(None));
        assert_field(&root, &base, "position", FlowObject::new().into());
    }

    #[test]
    fn replacing_an_edited_list_discards_its_pending_children() {
        let rows = [key("rows")];
        let row = |name: &str| object([("name", name.into())]);
        let base = object([("rows", vec![row("a"), row("b"), row("c")].into())]);
        let mut root = WriteNode::new_walk_object();
        root.delete(&base, &[key("rows"), ListIndex(0)]).unwrap();
        let name = [key("rows"), ListIndex(2), key("name")];
        root.set(&base, &name, "C".into()).unwrap();
        let expected = FlowValue::from(vec![row("b"), row("C")]);
        assert_eq!(
            root.construct(&base, &rows).unwrap().as_ref(),
            Some(&expected)
        );
        assert_eq!(root.set(&base, &rows, FlowValue::Null), Ok(Some(expected)));
        assert_eq!(root.construct(&base, &name), Ok(None));
        assert_eq!(root.construct(&base, &rows), Ok(Some(FlowValue::Null)));
    }

    #[test]
    fn sparse_edits_preserve_untouched_values_only_with_a_base() {
        let row = object([("id", 7_i64.into()), ("name", "old".into())]);
        let rows = vec![true.into(), false.into(), FlowValue::from(row)];
        let record = object([
            ("keep", true.into()),
            ("rows", rows.into()),
            ("remove", false.into()),
        ]);
        let base = object([("record", record.clone().into())]);
        let mut root = WriteNode::new_walk_object();
        let path = [key("record"), key("rows"), ListIndex(2), key("name")];
        root.set(&base, &path, "new".into()).unwrap();
        root.delete(&base, &[key("record"), key("rows"), ListIndex(0)])
            .unwrap();
        root.delete(&base, &[key("record"), key("remove")]).unwrap();
        root.set(&base, &[key("record"), key("added")], FlowValue::Null)
            .unwrap();

        let edited = object([("name", "new".into())]);
        let sparse = vec![edited];
        let standalone = object([("rows", sparse.into()), ("added", FlowValue::Null)]);
        let node = root.get(&path[..1]).unwrap().clone();
        assert_eq!(FlowValue::from(node), FlowValue::from(standalone));

        let full = object([("id", 7_i64.into()), ("name", "new".into())]);
        let visible = vec![FlowValue::Bool(false), full.into()];
        let expected = object([
            ("keep", true.into()),
            ("rows", visible.into()),
            ("added", FlowValue::Null),
        ]);
        assert_field(&root, &base, "record", expected.clone().into());
        assert_eq!(root.delete(&base, &path[..1]), Ok(Some(expected.into())));
        assert_eq!(base["record"], FlowValue::from(record));
    }

    #[test]
    fn editing_a_large_object_preserves_untouched_fields() {
        let mut fields: FlowObject = (0..40)
            .map(|i: usize| (format!("field{i}").into(), i.into()))
            .collect();
        let base = object([("record", fields.clone().into())]);
        let mut root = WriteNode::new_walk_object();
        root.set(&base, &[key("record"), key("field0")], vec![true].into())
            .unwrap();
        root.delete(&base, &[key("record"), key("field5")]).unwrap();
        fields.insert("field0".into(), vec![true].into());
        fields.remove("field5");
        assert_field(&root, &base, "record", fields.into());
    }

    #[test]
    fn editing_one_row_preserves_siblings_and_appended_rows() {
        let row = object([("old", true.into()), ("details", FlowObject::new().into())]);
        let base = object([("rows", vec![row].into())]);
        let mut root = WriteNode::new_walk_object();
        let field = |name: &str| [key("rows"), ListIndex(0), key(name)];
        root.set(&base, &[key("rows"), ListIndex(1)], false.into())
            .unwrap();
        assert_eq!(root.delete(&base, &field("old")), Ok(Some(true.into())));
        root.set(&base, &field("name"), "a".into()).unwrap();
        let value = [key("rows"), ListIndex(0), key("details"), key("value")];
        root.set(&base, &value, true.into()).unwrap();
        let details = object([("value", true.into())]);
        let row = object([("details", details.into()), ("name", "a".into())]);
        let rows = vec![FlowValue::from(row), false.into()];
        assert_field(&root, &base, "rows", rows.into());
    }

    #[test]
    fn deleting_replaced_and_appended_items_leaves_an_empty_list() {
        let base = object([("rows", vec!["original"].into())]);
        let mut root = WriteNode::new_walk_object();
        let item = FlowValue::from(object([("a", true.into())]));
        for index in [0, 1] {
            let path = [key("rows"), ListIndex(index)];
            root.set(&base, &path, item.clone()).unwrap();
            assert_eq!(root.delete(&base, &path), Ok(Some(item.clone())));
            assert_eq!(root.construct(&base, &path), Ok(None));
        }
        assert_field(&root, &base, "rows", Vec::<FlowValue>::new().into());
    }

    #[test]
    fn appends_use_the_current_list_length_and_reject_gaps() {
        let base = object([("rows", vec!["a", "b"].into())]);
        let mut root = WriteNode::new_walk_object();
        let at = |i| [key("rows"), ListIndex(i)];
        assert_eq!(root.delete(&base, &at(2)), Ok(None));
        assert_eq!(
            root.set(&base, &at(3), "gap".into()),
            Err(PathError::InvalidIndex(1))
        );
        assert!(root.is_empty());
        assert_eq!(root.set(&base, &at(2), "c".into()), Ok(None));
        assert_eq!(root.delete(&base, &at(2)), Ok(Some("c".into())));
        assert_eq!(root.set(&base, &at(2), "restored".into()), Ok(None));
        assert_field(&root, &base, "rows", vec!["a", "b", "restored"].into());

        root.set(&base, &[key("rows")], vec!["x"].into()).unwrap();
        assert_eq!(
            root.set(&base, &at(2), "gap".into()),
            Err(PathError::InvalidIndex(1))
        );
        root.set(&base, &at(1), "y".into()).unwrap();
        assert_field(&root, &base, "rows", vec!["x", "y"].into());
    }

    #[test]
    fn deletions_preserve_original_indexes_and_survivor_order() {
        let rows = [key("rows")];
        let at = |i| [key("rows"), ListIndex(i)];
        let base = object([("rows", vec!["a", "b", "c", "d", "e"].into())]);
        for replace in [false, true] {
            let mut root = WriteNode::new_walk_object();
            if replace {
                root.set(&base, &rows, base["rows"].clone()).unwrap();
            }
            assert_eq!(root.delete(&base, &at(3)), Ok(Some("d".into())));
            assert_eq!(
                root.set(&base, &at(6), "gap".into()),
                Err(PathError::InvalidIndex(1))
            );
            root.set(&base, &at(5), "f".into()).unwrap();
            root.delete(&base, &at(1)).unwrap();
            assert_eq!(root.delete(&base, &at(1)), Ok(None));
            assert_eq!(root.delete(&base, &at(5)), Ok(Some("f".into())));
            root.set(&base, &at(6), "g".into()).unwrap();
            root.set(&base, &at(2), "C".into()).unwrap();

            for index in [1, 3, 5] {
                assert_eq!(root.construct(&base, &at(index)), Ok(None));
            }
            assert_eq!(root.construct(&base, &at(2)), Ok(Some("C".into())));
            assert_eq!(root.construct(&base, &at(6)), Ok(Some("g".into())));
            if !replace {
                let sparse = vec!["C", "g"];
                let pending = root.get(&rows).unwrap().clone();
                assert_eq!(FlowValue::from(pending), FlowValue::from(sparse));
            }
            assert_field(&root, &base, "rows", vec!["a", "C", "e", "g"].into());
        }
    }

    #[test]
    fn surviving_replacement_items_keep_their_original_indexes() {
        let base = FlowObject::new();
        let mut root = WriteNode::new_walk_object();
        let cell = |i| [key("rows"), ListIndex(i), key("cell")];
        let rows = vec![FlowValue::Null, FlowObject::new().into()];
        root.set(&base, &[key("rows")], rows.into()).unwrap();
        let first = [key("rows"), ListIndex(0)];
        assert_eq!(
            root.set(&base, &first, true.into()),
            Ok(Some(FlowValue::Null))
        );
        assert_eq!(root.delete(&base, &first), Ok(Some(true.into())));
        assert_eq!(root.set(&base, &first, false.into()), Ok(None));
        root.delete(&base, &first).unwrap();
        root.set(&base, &cell(1), "x".into()).unwrap();
        let row = object([("cell", "x".into())]);
        assert_field(&root, &base, "rows", vec![row].into());
        assert_eq!(root.delete(&base, &cell(1)), Ok(Some("x".into())));
        assert_eq!(root.delete(&base, &cell(0)), Err(PathError::Deleted(1)));
        assert_field(&root, &base, "rows", vec![FlowObject::new()].into());
    }

    #[test]
    fn failed_edits_report_full_path_indexes_and_preserve_prior_edits() {
        let row = object([("name", FlowValue::Null)]);
        let mut record = object([("rows", vec![row].into())]);
        let base = object([("record", record.clone().into())]);
        let mut root = WriteNode::new_walk_object();
        root.set(&base, &[key("record"), key("active")], true.into())
            .unwrap();

        let path = |i, field: &str| {
            [
                key("record"),
                key("rows"),
                ListIndex(i),
                key(field),
                key("x"),
            ]
        };
        let missing = path(0, "missing");
        let name = path(0, "name");
        assert_eq!(
            root.set(&base, &missing, true.into()),
            Err(PathError::MissingKey(3))
        );
        assert_eq!(root.delete(&base, &missing[..4]), Ok(None));
        assert_eq!(root.delete(&base, &missing), Err(PathError::MissingKey(3)));
        assert_eq!(root.delete(&base, &name), Err(PathError::ExpectedObject(4)));
        assert_eq!(
            root.delete(&base, &path(1, "name")),
            Err(PathError::MissingItem(2))
        );
        record.insert("active".into(), true.into());
        assert_field(&root, &base, "record", record.into());
        assert_eq!(
            root.set(&base, &name[..4], "new".into()),
            Ok(Some(FlowValue::Null))
        );
        assert_eq!(root.delete(&base, &name[..4]), Ok(Some("new".into())));
    }

    #[test]
    fn a_missing_intermediate_item_cannot_be_appended_or_inherited() {
        let base = object([("rows", vec![FlowObject::new()].into())]);
        let mut root = WriteNode::new_walk_object();
        let name = |i| [key("rows"), ListIndex(i), key("name")];
        let missing = Err(PathError::MissingItem(1));
        assert_eq!(root.set(&base, &name(1), true.into()), missing);
        assert!(root.is_empty());

        let empty = FlowValue::from(Vec::<FlowValue>::new());
        root.set(&base, &[key("rows")], empty.clone()).unwrap();
        assert_eq!(root.set(&base, &name(0), true.into()), missing);
        assert_field(&root, &base, "rows", empty);
    }

    #[test]
    fn container_keys_and_indexes_are_not_interchangeable() {
        let base = object([("rows", vec![FlowObject::new()].into())]);
        let name = [key("rows"), ListIndex(0), key("name")];
        let wrong_key = [key("rows"), key("0")];
        let wrong_index = [key("rows"), ListIndex(0), ListIndex(0)];
        for replace in [false, true] {
            let mut root = WriteNode::new_walk_object();
            if replace {
                root.set(&base, &name[..1], base["rows"].clone()).unwrap();
            }
            root.set(&base, &name, "b".into()).unwrap();
            for (path, error) in [
                (wrong_key.as_slice(), PathError::ExpectedObject(1)),
                (wrong_index.as_slice(), PathError::ExpectedList(2)),
            ] {
                assert_eq!(root.set(&base, path, true.into()), Err(error));
                assert_eq!(root.delete(&base, path), Err(error));
                assert!(root.get(path).is_none());
            }
            let row = object([("name", "b".into())]);
            assert_field(&root, &base, "rows", vec![row].into());
        }
    }

    #[test]
    fn a_set_replaces_only_its_immediate_scalar_parent() {
        let base = object([("a", false.into())]);
        let mut root = WriteNode::new_walk_object();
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
        assert_eq!(root.delete(&base, &path), Err(PathError::ExpectedObject(2)));
        assert_eq!(root.construct(&base, &path[..2]), Ok(Some(FlowValue::Null)));
        root.set(&base, &path, true.into()).unwrap();
        let expected = object([("b", object([("c", true.into())]).into())]);
        assert_field(&root, &base, "a", expected.into());
    }

    #[test]
    fn invalid_paths_leave_existing_values_unchanged() {
        let base = object([("a", FlowObject::new().into())]);
        let mut root = WriteNode::new_walk_object();
        let path = [key("a"), key("b"), key("c")];
        assert!(root.get(&[ListIndex(0)]).is_none());
        assert_eq!(root.construct(&base, &[ListIndex(0)]), Ok(None));
        assert_eq!(root.delete(&base, &[]), Err(PathError::Empty));
        assert_eq!(root.set(&base, &[], true.into()), Err(PathError::Empty));
        assert_eq!(root.delete(&base, &path[..2]), Ok(None));
        assert!(root.is_empty());
        assert_eq!(
            root.set(&base, &path, true.into()),
            Err(PathError::MissingKey(1))
        );
        assert!(root.is_empty());
        root.set(&base, &path[..2], FlowObject::new().into())
            .unwrap();
        let expected = object([("b", FlowObject::new().into())]);
        assert_eq!(root.delete(&base, &path[..1]), Ok(Some(expected.into())));
        assert_eq!(
            root.set(&base, &path, true.into()),
            Err(PathError::Deleted(0))
        );
        assert_eq!(root.construct(&base, &path[..2]), Ok(None));
        assert_eq!(root.set(&base, &path[..1], true.into()), Ok(None));
    }
}
