//! Resolve writes against pending edits and the base object.

use std::sync::Arc;

use crate::{
    data_structures::write_tree::{Key, PathError, PathNode, read},
    types::{FlowString, FlowValue},
};

/// The result of following a write path through the pending edits.
#[derive(Debug)]
pub enum WriteResult<'a> {
    /// The write succeeded, returning the previous value if one existed.
    Written(Option<FlowValue>),
    /// The remaining path needs to be attached to the tree.
    Missing {
        /// Position of the first missing key in the path.
        index: usize,
        /// The node that will receive the new child.
        parent: &'a mut PathNode,
        /// The corresponding value in the base object, if present.
        parent_value: Option<&'a FlowValue>,
        /// The value to write at the end of the path.
        write_value: FlowValue,
    },
}

pub(super) fn write(
    path: &[Key],
    write_value: FlowValue,
    root: &mut PathNode,
    object: &FlowValue,
) -> Result<Option<FlowValue>, PathError> {
    match write_in_tree(path, write_value, root, object)? {
        WriteResult::Written(previous) => Ok(previous),
        WriteResult::Missing {
            index,
            parent,
            parent_value,
            write_value,
        } => {
            let key = &path[index];
            let start = index + 1;
            let suffix = &path[start..];
            let (previous, tree) = if suffix.is_empty() {
                (None, write_value.into())
            } else {
                let object = missing_child(parent, parent_value, key, index)?;
                write_with_tree(suffix, object, write_value).map_err(|error| error.offset(start))?
            };

            // A missing intermediate key passed the type check in missing_child.
            // A missing final key can only be a list index at or past the end.
            match (parent, key) {
                (PathNode::WalkObject(node), Key::ObjectKey(key)) => {
                    node.insert_child(key.clone(), tree);
                }
                (PathNode::WalkList(node) | PathNode::SetList(node), Key::ListIndex(pos)) => {
                    if *pos > node.len() {
                        return Err(PathError::InvalidIndex(index));
                    }
                    node.insert_child(*pos, tree);
                }
                _ => unreachable!(
                    "write: parent cannot store the child at path[{index}] after validation"
                ),
            }
            Ok(previous)
        }
    }
}

impl PathError {
    fn offset(self, start: usize) -> Self {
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

/// Try to write `write_value`
/// at `path` if `path` exists
/// in the tree under `root`.
/// If the write succeeds,
/// return the previous value
/// that existed at `path`.
/// Otherwise, return
/// the parent and the index i along path where
/// the path[i] could not be found
/// (if i==0, then the root node does not have
/// a child identified by the first key in path)
/// Note that this does not
/// handle deletion.
fn write_in_tree<'a>(
    path: &[Key],
    write_value: FlowValue,
    root: &'a mut PathNode,
    object: &'a FlowValue,
) -> Result<WriteResult<'a>, PathError> {
    if !matches!(object, FlowValue::Object(_)) {
        return Err(PathError::ExpectedObject(0));
    }

    let Some((last_key, rest)) = path.split_last() else {
        return Err(PathError::Empty);
    };

    let mut parent_node = &mut *root;
    let mut parent_value = Some(object);

    for (i, key) in rest.iter().enumerate() {
        // A miss must return the parent itself. Holding a mutable child borrow
        // across that return would borrow the parent twice, so check first.
        // TODO: Find a way to do this with one lookup.
        if parent_node.get_child_mut(key).is_none() {
            return Ok(WriteResult::Missing {
                index: i,
                parent: parent_node,
                parent_value,
                write_value,
            });
        }
        parent_node = parent_node
            .get_child_mut(key)
            .expect("write: the same child lookup just succeeded and the tree hasn't changed");

        // try to walk the same path in `object`
        // but dont terminate if
        // an intermediate key is not found.
        // Instead, let `parent_value` become None
        if let Some(parent) = parent_value {
            parent_value = get_flow_value(parent, key);
        }
    }

    let last_index = rest.len();
    match (&mut *parent_node, last_key) {
        // failure cases
        (PathNode::Delete, _) => Err(PathError::Deleted(last_index - 1)),
        (PathNode::WalkObject(_) | PathNode::SetObject(_), Key::ListIndex(_)) => {
            Err(PathError::ExpectedList(last_index))
        }
        (PathNode::WalkList(_) | PathNode::SetList(_), Key::ObjectKey(_)) => {
            Err(PathError::ExpectedObject(last_index))
        }
        // success cases
        (PathNode::WalkObject(node), Key::ObjectKey(key)) => {
            // build a new node from `write_value`
            // via PathNode::from (for FlowValue)
            let new_child = write_value.into();
            // add the new node and extract the previous
            // child node held under the same `key`, if there is one.
            // Return such previous child node, if found, as a FlowValue.
            if let Some(child) = node.insert_child(key.clone(), new_child) {
                let base = parent_value.and_then(|parent| get_from_flow_object(parent, key));
                return Ok(WriteResult::Written(read(base, Some(&child))));
            }
            // fallback to the base object
            // to see if the `path` held a value
            // at this `last_key`
            if let Some(parent) = parent_value
                && let Some(child) = get_from_flow_object(parent, key)
            {
                return Ok(WriteResult::Written(Some(child.clone())));
            }
            // No value was held
            // along `path` previously
            Ok(WriteResult::Written(None))
        }

        (PathNode::WalkList(node), Key::ListIndex(index)) => {
            if *index >= node.len() {
                return Ok(WriteResult::Missing {
                    index: last_index,
                    parent: parent_node,
                    parent_value,
                    write_value,
                });
            }
            let new_child: PathNode = write_value.into();

            if let Some(child) = node.insert_child(*index, new_child) {
                let base = parent_value.and_then(|parent| get_from_flow_list(parent, *index));
                return Ok(WriteResult::Written(read(base, Some(&child))));
            }

            if let Some(parent) = parent_value
                && let Some(child) = get_from_flow_list(parent, *index)
            {
                return Ok(WriteResult::Written(Some(child.clone())));
            }

            Ok(WriteResult::Written(None))
        }
        (PathNode::SetObject(node), Key::ObjectKey(key)) => {
            let new_child: PathNode = write_value.into();

            if let Some(child) = node.insert_child(key.clone(), new_child) {
                return Ok(WriteResult::Written(read(None, Some(&child))));
            }

            Ok(WriteResult::Written(None)) // no fallback to base object
        }

        (PathNode::SetList(node), Key::ListIndex(index)) => {
            if *index >= node.len() {
                return Ok(WriteResult::Missing {
                    index: last_index,
                    parent: parent_node,
                    parent_value: None,
                    write_value,
                });
            }
            let new_child = write_value.into();
            if let Some(child) = node.insert_child(*index, new_child) {
                return Ok(WriteResult::Written(read(None, Some(&child))));
            }
            Ok(WriteResult::Written(None)) // no fallback to base object
        }
        // in this case, second-last node
        // in the path is a SetScalar node
        // which is allowed to be changed to
        // a SetObject node
        (path_node, Key::ObjectKey(key)) if path_node.is_set_scalar() => {
            let new_child = write_value.into();
            *path_node = PathNode::new_set_object();
            path_node.insert_child_to_object_node(key, new_child);
            Ok(WriteResult::Written(None))
        }
        (PathNode::SetScalar(_), _) => Err(PathError::ExpectedList(last_index)),
    }
}

fn missing_child<'a>(
    parent: &PathNode,
    parent_value: Option<&'a FlowValue>,
    key: &Key,
    i: usize,
) -> Result<&'a FlowValue, PathError> {
    match (parent, key) {
        (PathNode::Delete, _) => Err(PathError::Deleted(i - 1)),
        (PathNode::WalkObject(_), Key::ObjectKey(_)) => parent_value
            .and_then(|value| get_flow_value(value, key))
            .ok_or(PathError::MissingKey(i)),
        (PathNode::WalkList(_), Key::ListIndex(_)) => parent_value
            .and_then(|value| get_flow_value(value, key))
            .ok_or(PathError::MissingItem(i)),
        (PathNode::SetObject(_), Key::ObjectKey(_)) => Err(PathError::MissingKey(i)),
        (PathNode::SetList(_), Key::ListIndex(_)) => Err(PathError::MissingItem(i)),
        (_, Key::ObjectKey(_)) => Err(PathError::ExpectedObject(i)),
        (_, Key::ListIndex(_)) => Err(PathError::ExpectedList(i)),
    }
}

/// Try to create a `PathNode`
/// tree from `path`,
/// using `object`
/// to determine the value
/// held under each node.
/// If successful, returns
/// the previous value held
/// in the `object` at the end
/// of the `path`, and the new
/// `PathNode` tree.
/// If `path` doesnt
/// resolve in object,
/// then return an error at the index
/// `i` in `path` where
/// the key `path[i]`
/// could not be found.
/// Note that this does not handle deletion.
fn write_with_tree(
    path: &[Key],
    object: &FlowValue,
    write_value: FlowValue,
) -> Result<(Option<FlowValue>, PathNode), PathError> {
    let mut new_tree = path_node_from_flow_value(object);

    let Some((last_key, rest)) = path.split_last() else {
        return Err(PathError::Empty);
    };

    let mut cur_node = &mut new_tree;
    let mut cur_object = object;

    for (i, key) in rest.iter().enumerate() {
        match (key, cur_node, cur_object) {
            (Key::ObjectKey(key), PathNode::WalkObject(node), FlowValue::Object(object)) => {
                if let Some(child) = object.get(key) {
                    // advance cur_object to child
                    cur_object = child;
                    // advance cur_node to child node
                    let child_node = path_node_from_flow_value(cur_object);
                    cur_node = node.insert_child_and_get_mut(key.clone(), child_node);
                } else {
                    // terminate if intermediate key not found
                    return Err(PathError::MissingKey(i));
                }
            }
            (Key::ListIndex(index), PathNode::WalkList(node), FlowValue::Array(list)) => {
                if let Some(child) = get_from_list(list, *index) {
                    cur_object = child;
                    let child_node = path_node_from_flow_value(cur_object);
                    cur_node = node.insert_child_and_get_mut(*index, child_node);
                } else {
                    // terminate if intermediate key not found
                    return Err(PathError::MissingItem(i));
                }
            }
            (Key::ObjectKey(_), _, _) => {
                return Err(PathError::ExpectedObject(i));
            }
            (Key::ListIndex(_), _, _) => {
                return Err(PathError::ExpectedList(i));
            }
        }
    }

    let last_index = path.len() - 1;
    match (last_key, cur_node, cur_object) {
        (Key::ObjectKey(key), PathNode::WalkObject(node), FlowValue::Object(object)) => {
            let new_child = write_value.into();
            node.insert_child(key.clone(), new_child);
            Ok((object.get(key).cloned(), new_tree))
        }
        (Key::ListIndex(index), PathNode::WalkList(node), FlowValue::Array(list)) => {
            if *index > node.len() {
                return Err(PathError::InvalidIndex(last_index));
            }
            let new_child = write_value.into();
            node.insert_child(*index, new_child);
            Ok((get_from_list(list, *index).cloned(), new_tree))
        }
        // in this case, we overwrite
        // the parent which is currently a scalar,
        // to now become an object
        (Key::ObjectKey(key), path_node, value)
            if path_node.is_set_scalar() && value.is_scalar() =>
        {
            let new_child = write_value.into();
            *path_node = PathNode::new_set_object();
            path_node.insert_child_to_object_node(key, new_child);
            Ok((None, new_tree))
        }

        (Key::ObjectKey(_), _, _) => Err(PathError::ExpectedObject(last_index)),
        (Key::ListIndex(_), _, _) => Err(PathError::ExpectedList(last_index)),
    }
}

fn get_from_list(list: &Arc<Vec<FlowValue>>, i: usize) -> Option<&FlowValue> {
    if i < list.len() {
        return Some(&list[i]);
    }
    None
}

fn path_node_from_flow_value(value: &FlowValue) -> PathNode {
    match value {
        FlowValue::Object(_) => PathNode::new_walk_object(),
        FlowValue::Array(list) => PathNode::new_walk_list(list.len()),
        other => PathNode::SetScalar(other.clone()),
    }
}

fn get_flow_value<'a>(object: &'a FlowValue, key: &Key) -> Option<&'a FlowValue> {
    match (object, key) {
        (FlowValue::Object(object), Key::ObjectKey(key)) => object.get(key),
        (FlowValue::Array(list), Key::ListIndex(index)) => {
            let i = *index;
            if i < list.len() {
                return Some(&list[i]);
            }
            None
        }
        _ => None,
    }
}

fn get_from_flow_object<'a>(object: &'a FlowValue, key: &'a FlowString) -> Option<&'a FlowValue> {
    match object {
        FlowValue::Object(object) => object.get(key),
        _ => None,
    }
}

fn get_from_flow_list(list: &FlowValue, i: usize) -> Option<&FlowValue> {
    match list {
        FlowValue::Array(list) => {
            if i < list.len() {
                return Some(&list[i]);
            }
            None
        }
        _ => None,
    }
}
