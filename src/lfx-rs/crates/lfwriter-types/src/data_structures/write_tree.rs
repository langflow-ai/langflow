//! A convenient interface
//! for representing edits
//! to JSON objects.
//!
//! Uses [`super::path_tree::Node`]
//! to form a tree of paths.
//! Each node in a path
//! represents an object key
//! or a list index, and describes
//! how to modify its value.
//!
//! Reads and writes take the same
//! base value. Only [`RootNode::apply`]
//! changes it.

use std::borrow::Cow;

use super::hash::HashMap;
use super::path_tree::Node;
use crate::types::{FlowObject, FlowString, FlowValue};

/// One step along a path.
#[derive(Debug, Clone, PartialEq, Eq, Hash)]
pub enum Segment {
    /// A key of a JSON object.
    ObjectKey(FlowString),
    /// An index in the original list.
    /// New items take consecutive
    /// indexes after the last one.
    /// Deleting an item leaves its
    /// index vacant until commit.
    ListIndex(usize),
}

use Segment::{ListIndex, ObjectKey};

/// The writes immediately below a node.
pub type Children = Node<Segment, WriteNode>;

/// A root node wrapper
/// for convenience.
#[derive(Debug, Default, Clone)]
pub struct RootNode {
    node: Children,
}

/// The variants of a Node.
///
/// Each variant describes
/// how to write the value
/// associated with the Node's
/// key or list index.
#[derive(Debug, Clone)]
pub enum WriteNode {
    /// Edit the object or list
    /// held under this key or index.
    PatchChildren(Children),
    /// Set a new object or list.
    /// It becomes the base for
    /// subsequent writes below it.
    SetChildren(FlowValue, Children),
    /// Set a scalar value.
    SetValue(FlowValue),
    /// Remove this key or list item.
    Delete,
}

/// The first part of a path
/// that cannot be followed.
#[derive(Debug, Clone, Copy, PartialEq, Eq, thiserror::Error)]
pub enum PathError {
    /// A write needs at least one segment.
    #[error("the path is empty")]
    Empty,
    /// An object key is missing.
    #[error("no value at segment {0}")]
    MissingKey(usize),
    /// A list item is missing.
    #[error("no item at segment {0}")]
    MissingItem(usize),
    /// An object key on a list or scalar.
    #[error("expected an object at segment {0}")]
    ExpectedObject(usize),
    /// A list index on another kind of value.
    #[error("expected a list at segment {0}")]
    ExpectedList(usize),
    /// An append would leave a gap.
    #[error("invalid list index at segment {0}")]
    InvalidIndex(usize),
}

impl From<FlowValue> for WriteNode {
    fn from(value: FlowValue) -> Self {
        match value {
            FlowValue::Object(_) | FlowValue::Array(_) => {
                Self::SetChildren(value, Children::default())
            }
            _ => Self::SetValue(value),
        }
    }
}

impl RootNode {
    /// Whether the tree has no writes.
    #[must_use]
    pub fn is_empty(&self) -> bool {
        self.node.is_empty()
    }

    /// Read the value at `path`.
    /// Only copy it if it has
    /// pending writes below it.
    #[must_use]
    pub fn get<'a>(&'a self, base: &'a FlowObject, path: &[Segment]) -> Option<Cow<'a, FlowValue>> {
        let (value, children) = self.at(base, path).ok()?;
        Some(read(value, children))
    }

    /// The list whose indexes address
    /// its items throughout the batch.
    /// A replacement starts a new list.
    /// Subsequent item writes stay in
    /// the tree until commit.
    ///
    /// # Errors
    ///
    /// The path does not lead to a list.
    pub fn list<'a>(
        &'a self,
        base: &'a FlowObject,
        path: &[Segment],
    ) -> Result<&'a [FlowValue], PathError> {
        let (value, _) = self.at(base, path)?;
        value.as_array().ok_or(PathError::ExpectedList(path.len()))
    }

    fn at<'a>(
        &'a self,
        base: &'a FlowObject,
        path: &[Segment],
    ) -> Result<(&'a FlowValue, Option<&'a Children>), PathError> {
        let (first, rest) = path.split_first().ok_or(PathError::Empty)?;
        let mut current =
            resolve(first.root(base)?, self.node.child(first)).ok_or_else(|| first.missing(0))?;
        for (depth, key) in rest.iter().enumerate() {
            let (value, children) = current;
            let child = key.lookup(value, depth + 1)?;
            let write = children.and_then(|node| node.child(key));
            current = resolve(child, write).ok_or_else(|| key.missing(depth + 1))?;
        }
        Ok(current)
    }

    /// Set the value at `path`.
    /// Return the length of the path
    /// written and its previous value.
    /// Setting a key on a scalar replaces
    /// that scalar with a new object,
    /// so the path is one segment shorter.
    ///
    /// # Errors
    ///
    /// The path is empty, a parent is
    /// missing or a segment cannot
    /// address its parent.
    pub fn set(
        &mut self,
        base: &FlowObject,
        path: &[Segment],
        value: FlowValue,
    ) -> Result<(usize, Option<FlowValue>), PathError> {
        self.write(base, path, Some(value))
    }

    /// Delete the value at `path`
    /// and return it if it existed.
    ///
    /// # Errors
    ///
    /// The path is empty, a parent is
    /// missing or a segment cannot
    /// address its parent.
    pub fn delete(
        &mut self,
        base: &FlowObject,
        path: &[Segment],
    ) -> Result<Option<FlowValue>, PathError> {
        self.write(base, path, None).map(|(_, old)| old)
    }

    fn write(
        &mut self,
        base: &FlowObject,
        path: &[Segment],
        value: Option<FlowValue>,
    ) -> Result<(usize, Option<FlowValue>), PathError> {
        let (key, rest) = path.split_first().ok_or(PathError::Empty)?;
        write(&mut self.node, key.root(base)?, key, rest, 0, value)
    }

    /// Fold the writes into the same
    /// base used to build this tree.
    /// List deletions fill the gap
    /// with the last item.
    pub fn apply(self, base: &mut FlowObject) {
        apply_object(self.node, base);
    }
}

impl Segment {
    fn root<'a>(&self, base: &'a FlowObject) -> Result<Option<&'a FlowValue>, PathError> {
        match self {
            ObjectKey(key) => Ok(base.get(key)),
            ListIndex(_) => Err(PathError::ExpectedList(0)),
        }
    }

    fn missing(&self, depth: usize) -> PathError {
        match self {
            ObjectKey(_) => PathError::MissingKey(depth),
            ListIndex(_) => PathError::MissingItem(depth),
        }
    }

    fn lookup<'a>(
        &self,
        parent: &'a FlowValue,
        depth: usize,
    ) -> Result<Option<&'a FlowValue>, PathError> {
        match self {
            ObjectKey(key) => Ok(parent
                .as_object()
                .ok_or(PathError::ExpectedObject(depth))?
                .get(key)),
            ListIndex(index) => Ok(parent
                .as_array()
                .ok_or(PathError::ExpectedList(depth))?
                .get(*index)),
        }
    }
}

fn resolve<'a>(
    base: Option<&'a FlowValue>,
    write: Option<&'a WriteNode>,
) -> Option<(&'a FlowValue, Option<&'a Children>)> {
    match write {
        Some(WriteNode::SetChildren(value, children)) => Some((value, Some(children))),
        Some(WriteNode::SetValue(value)) => Some((value, None)),
        Some(WriteNode::PatchChildren(children)) => Some((base?, Some(children))),
        Some(WriteNode::Delete) => None,
        None => Some((base?, None)),
    }
}

fn read<'a>(value: &'a FlowValue, children: Option<&Children>) -> Cow<'a, FlowValue> {
    let mut result = Cow::Borrowed(value);
    if let Some(children) = children.filter(|node| !node.is_empty()) {
        apply(children.clone(), result.to_mut());
    }
    result
}

fn write(
    node: &mut Children,
    child: Option<&FlowValue>,
    key: &Segment,
    rest: &[Segment],
    depth: usize,
    value: Option<FlowValue>,
) -> Result<(usize, Option<FlowValue>), PathError> {
    let Some((next, tail)) = rest.split_first() else {
        let previous =
            resolve(child, node.child(key)).map(|(v, writes)| read(v, writes).into_owned());
        if let Some(value) = value {
            node.insert(key.clone(), value.into());
        } else if previous.is_some() {
            if child.is_none() && matches!(key, ObjectKey(_)) {
                node.remove(key);
            } else {
                node.insert(key.clone(), WriteNode::Delete);
            }
        }
        return Ok((depth + 1, previous));
    };

    // Attach a new patch only after the rest
    // of the path has been validated.
    let mut patch = Children::default();
    let (current, children) = match node.child_mut(key) {
        Some(WriteNode::SetChildren(base, children)) => (&*base, children),
        Some(WriteNode::PatchChildren(children)) => {
            (child.ok_or_else(|| key.missing(depth))?, children)
        }
        Some(WriteNode::SetValue(scalar)) => (&*scalar, &mut patch),
        Some(WriteNode::Delete) => return Err(key.missing(depth)),
        None => (child.ok_or_else(|| key.missing(depth))?, &mut patch),
    };

    if tail.is_empty()
        && let ObjectKey(_) = next
        && !current.is_object()
        && !current.is_array()
        && let Some(new) = value
    {
        let old = current.clone();
        patch.insert(next.clone(), new.into());
        node.insert(
            key.clone(),
            WriteNode::SetChildren(FlowValue::Object(FlowObject::new()), patch),
        );
        return Ok((depth + 1, Some(old)));
    }

    let entry = next.lookup(current, depth + 1)?;
    if let (ListIndex(index), FlowValue::Array(items)) = (next, current)
        && *index > items.len()
        && children.child(&ListIndex(index - 1)).is_none()
    {
        return Err(PathError::InvalidIndex(depth + 1));
    }
    let result = write(children, entry, next, tail, depth + 1, value)?;
    if !patch.is_empty() {
        node.insert(key.clone(), WriteNode::PatchChildren(patch));
    }
    Ok(result)
}

impl WriteNode {
    fn into_value(self, base: Option<&mut FlowValue>) -> Option<FlowValue> {
        match self {
            Self::SetChildren(mut value, children) => {
                apply(children, &mut value);
                Some(value)
            }
            Self::SetValue(value) => Some(value),
            Self::PatchChildren(children) => {
                apply(children, base?);
                None
            }
            Self::Delete => None,
        }
    }
}

fn apply(children: Children, base: &mut FlowValue) {
    if children.is_empty() {
        return;
    }
    if let Some(object) = base.as_object_mut() {
        apply_object(children, object);
    } else if let Some(items) = base.as_vec_mut() {
        apply_list(children, items);
    }
}

fn apply_object(children: Children, object: &mut FlowObject) {
    for (key, write) in children.into_children() {
        if let ObjectKey(key) = key {
            if matches!(write, WriteNode::Delete) {
                object.remove(&key);
            } else if let Some(value) = write.into_value(object.get_mut(&key)) {
                object.insert(key, value);
            }
        }
    }
}

// A swap may move a later write's item.
// Track just the items that moved, in
// both directions in case one moves twice.
fn apply_list(children: Children, items: &mut Vec<FlowValue>) {
    let original_len = items.len();
    let mut moved = HashMap::default();
    let mut original = HashMap::default();
    for (key, write) in children.into_children() {
        let ListIndex(index) = key else { continue };
        if index >= original_len {
            if let Some(value) = write.into_value(None) {
                if items.len() < original_len {
                    original.insert(items.len(), index);
                }
                items.push(value);
            }
            continue;
        }
        let position = moved.get(&index).copied().unwrap_or(index);
        if matches!(write, WriteNode::Delete) {
            items.swap_remove(position);
            if position < items.len() {
                let tail = original.remove(&items.len()).unwrap_or(items.len());
                original.insert(position, tail);
                moved.insert(tail, position);
            }
        } else if let Some(item) = items.get_mut(position)
            && let Some(value) = write.into_value(Some(item))
        {
            *item = value;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn key(name: &str) -> Segment {
        ObjectKey(name.into())
    }

    fn object<const N: usize>(entries: [(&str, FlowValue); N]) -> FlowObject {
        entries.into_iter().map(|(k, v)| (k.into(), v)).collect()
    }

    #[test]
    fn a_parent_write_returns_the_patched_object_and_replaces_it() {
        let position = object([("x", 1_i64.into()), ("y", 2_i64.into())]);
        let mut base = object([("position", position.clone().into())]);
        let mut root = RootNode::default();
        let x = [key("position"), key("x")];
        let y = [key("position"), key("y")];
        assert_eq!(
            root.set(&base, &x, 3_i64.into()),
            Ok((2, Some(1_i64.into())))
        );
        assert_eq!(root.get(&base, &y).as_deref(), Some(&2_i64.into()));
        let patched = object([("x", 3_i64.into()), ("y", 2_i64.into())]);
        let replacement = object([("x", FlowValue::Null)]);
        assert_eq!(
            root.set(&base, &x[..1], replacement.into()),
            Ok((1, Some(patched.into())))
        );
        assert!(root.get(&base, &y).is_none());
        assert_eq!(root.delete(&base, &x), Ok(Some(FlowValue::Null)));
        assert_eq!(root.delete(&base, &x), Ok(None));
        assert_eq!(base["position"], FlowValue::from(position));
        root.apply(&mut base);
        assert_eq!(base["position"], FlowValue::from(FlowObject::new()));
    }

    #[test]
    fn a_set_replaces_only_its_immediate_scalar_parent() {
        let mut base = object([("a", false.into())]);
        let mut root = RootNode::default();
        let path = [key("a"), key("b"), key("c")];
        assert_eq!(
            root.set(&base, &path, FlowValue::Null),
            Err(PathError::ExpectedObject(1))
        );
        assert_eq!(
            root.delete(&base, &path[..2]),
            Err(PathError::ExpectedObject(1))
        );
        assert!(root.is_empty());
        assert_eq!(
            root.set(&base, &path[..2], FlowValue::Null),
            Ok((1, Some(false.into())))
        );
        assert_eq!(
            root.set(&base, &path, true.into()),
            Ok((2, Some(FlowValue::Null)))
        );
        let expected = object([("b", object([("c", true.into())]).into())]);
        assert_eq!(
            root.get(&base, &path[..1]).as_deref(),
            Some(&expected.clone().into())
        );
        root.apply(&mut base);
        assert_eq!(base["a"], FlowValue::from(expected));
    }

    #[test]
    fn invalid_paths_leave_no_partial_patches() {
        let base = object([("a", FlowObject::new().into())]);
        let mut root = RootNode::default();
        let path = [key("a"), key("b"), key("c")];
        assert_eq!(root.delete(&base, &[]), Err(PathError::Empty));
        assert_eq!(root.delete(&base, &path[..2]), Ok(None));
        assert_eq!(
            root.set(&base, &path, true.into()),
            Err(PathError::MissingKey(1))
        );
        assert!(root.is_empty());
        root.set(&base, &path[..2], FlowObject::new().into())
            .unwrap();
        root.delete(&base, &path[..1]).unwrap();
        assert_eq!(
            root.set(&base, &path, true.into()),
            Err(PathError::MissingKey(0))
        );
        assert!(root.get(&base, &path[..1]).is_none());
    }

    #[test]
    fn a_removed_index_stays_vacant_until_commit() {
        let mut base = object([("rows", vec!["a", "b", "c", "d"].into())]);
        let mut root = RootNode::default();
        let at = |i| [key("rows"), ListIndex(i)];
        assert_eq!(root.delete(&base, &at(0)), Ok(Some("a".into())));
        assert_eq!(
            root.set(&base, &at(5), "gap".into()),
            Err(PathError::InvalidIndex(1))
        );
        root.set(&base, &at(4), "e".into()).unwrap();
        root.delete(&base, &at(1)).unwrap();
        assert!(root.get(&base, &at(0)).is_none());
        assert_eq!(
            root.set(&base, &at(3), "D".into()),
            Ok((2, Some("d".into())))
        );
        let expected = FlowValue::from(vec!["D", "e", "c"]);
        assert_eq!(root.get(&base, &[key("rows")]).as_deref(), Some(&expected));
        root.apply(&mut base);
        assert_eq!(base["rows"], expected);
    }

    #[test]
    fn items_in_a_replacement_are_nodes_too() {
        let mut base = FlowObject::new();
        let mut root = RootNode::default();
        let rows = [key("rows")];
        let cell = [key("rows"), ListIndex(1), key("cell")];
        root.set(
            &base,
            &rows,
            vec![FlowValue::Null, FlowObject::new().into()].into(),
        )
        .unwrap();
        root.delete(&base, &[key("rows"), ListIndex(0)]).unwrap();
        assert_eq!(root.set(&base, &cell, "x".into()), Ok((3, None)));
        assert_eq!(root.delete(&base, &cell), Ok(Some("x".into())));
        assert_eq!(
            root.delete(&base, &[key("rows"), ListIndex(0), key("cell")]),
            Err(PathError::MissingItem(1))
        );
        root.apply(&mut base);
        assert_eq!(base["rows"], FlowValue::from(vec![FlowObject::new()]));
    }
}
