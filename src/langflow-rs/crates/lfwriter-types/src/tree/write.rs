//! Resolve writes against pending edits and the existing object.

use super::error::{PathError, WriteError};
use super::write_tree::{Key, WriteNode, previous_value};
use crate::types::FlowValue;

/// Represent a write as either
/// a FlowValue or a Deletion.
#[derive(Debug)]
pub(super) enum Write {
    Value(FlowValue),
    Delete,
}

/// The result of building a new tree for a write.
#[derive(Debug)]
enum NewTreeResult {
    /// When deleting something that doesn't exist.
    NoopDelete,
    /// A write added a key-value pair or appended a list item.
    Write { tree: WriteNode },
    /// A write replaced or deleted an existing value.
    Overwrite {
        tree: WriteNode,
        previous_value: FlowValue,
    },
}

pub(super) fn write(
    path: &[Key],
    write: Write,
    root: &mut WriteNode,
    object: &FlowValue,
) -> Result<Option<FlowValue>, PathError> {
    match write_in_tree(path, write, root, object) {
        Ok(previous) => Ok(previous),
        Err(WriteError::Invalid(error)) => Err(error),
        Err(WriteError::Missing {
            index,
            parent,
            parent_value,
            write,
        }) => {
            let key = &path[index];
            let start = index + 1;
            let suffix = &path[start..];
            let object = get_child_value(parent, parent_value, key, index)?;
            let result = new_tree_with_write(suffix, object, write)
                .map_err(|error| error.offset(start))?;
            let (tree, previous) = match result {
                NewTreeResult::Write { tree } => (tree, None),
                NewTreeResult::Overwrite {
                    tree,
                    previous_value,
                } => (tree, Some(previous_value)),
                NewTreeResult::NoopDelete => return Ok(None),
            };

            // A missing intermediate key passed the type check in get_child_value.
            match (parent, key) {
                (WriteNode::WalkObject(node), Key::ObjectKey(key)) => {
                    node.insert_child(key.clone(), tree);
                }
                (WriteNode::WalkList(node), Key::ListIndex(pos)) => {
                    node.insert_existing(*pos, tree)
                        .ok_or(PathError::MissingItem(index))?;
                }
                _ => unreachable!(
                    "write: parent cannot store the child at path[{index}] after validation"
                ),
            }
            Ok(previous)
        }
    }
}

/// Try to walk the branch defined
/// by `path` along the tree under
/// `root`, and create a new node
/// for the new `write`, or update it
/// if one already exists.
///
/// Succeeds when there exists
/// a branch under `root` obtained
/// by walking every key in `path`,
/// except possibly the last,
/// in which case, a new node is
/// created for the new `write`.
///
/// If the write succeeds,
/// return the previous value
/// that existed at `path`.
///
/// Otherwise, return the node
/// and index `i` along `path`
/// where `path[i]` did not match
/// any child of the node.
fn write_in_tree<'a>(
    path: &[Key],
    write: Write,
    root: &'a mut WriteNode,
    object: &'a FlowValue,
) -> Result<Option<FlowValue>, WriteError<'a>> {
    use WriteError::Invalid;

    if !matches!(object, FlowValue::Object(_)) {
        return Err(Invalid(PathError::ExpectedObject(0)));
    }

    let Some((last_key, rest)) = path.split_last() else {
        return Err(Invalid(PathError::Empty));
    };

    let mut parent_node = root;
    let mut parent_value = Some(object);

    for (i, key) in rest.iter().enumerate() {
        if parent_node.get_child_mut(key).is_none() {
            return Err(WriteError::Missing {
                index: i,
                parent: parent_node,
                parent_value,
                write,
            });
        }
        // note that we do a double hashtable lookup
        // todo: bring it down to one
        parent_node = parent_node
            .get_child_mut(key)
            .expect("write: the same child lookup just succeeded and the tree hasn't changed");

        // try to walk the same path in `object`
        // but dont terminate if
        // an intermediate key is not found.
        // Instead, let `parent_value` become None
        parent_value = if parent_node.is_walk() {
            parent_value.and_then(|value| value.lookup(key))
        } else {
            None
        };
    }

    let last_index = path.len() - 1;
    match (parent_node, last_key, write) {
        // An earlier write deleted the parent, so the path cannot continue through it.
        (
            WriteNode::Delete,
            _,
            _
        ) => Err(Invalid(PathError::Deleted(last_index - 1))),
        // A list index cannot be used on an object or scalar value.
        (
            WriteNode::WalkObject(_) | WriteNode::SetObject(_) | WriteNode::SetScalar(_),
            Key::ListIndex(_),
            _,
        ) => {
            Err(Invalid(PathError::ExpectedList(last_index)))
        },
        // An object key cannot be used on a list.
        (
            WriteNode::WalkList(_)  | WriteNode::SetList(_),
            Key::ObjectKey(_),
            _
        ) => {
            Err(Invalid(PathError::ExpectedObject(last_index)))
        },
        // A scalar has no key-value pair to delete.
        (
            WriteNode::SetScalar(_),
            Key::ObjectKey(_),
            Write::Delete
        ) => {
            Err(Invalid(PathError::ExpectedObject(last_index)))
        },
        // Create or update a key-value pair in the existing object (`object`).
        (
            WriteNode::WalkObject(node),
            Key::ObjectKey(key),
            Write::Value(value)
        ) => {
            // build a new node from `value` via WriteNode::from (for FlowValue)
            // and extract the previous child node held under the same `key`, if there is one.
            let prev_child_node = node.insert_child(key.clone(), value.into());
            // fall back to the existing object
            // to see if the `path` held a value
            // at this `last_key`
            let prev_child_value = parent_value.and_then(|value| value.lookup(last_key));
            Ok(previous_value(prev_child_node, prev_child_value))
        }
        // Mark a key-value pair in the existing object for deletion.
        // Such pair might have been newly added by an earlier write.
        (
            WriteNode::WalkObject(node),
            Key::ObjectKey(key),
            Write::Delete
        ) => {
            let prev_child_value = parent_value.and_then(|value| value.lookup(last_key));
            let prev_child_node = if prev_child_value.is_some() {
                node.insert_child(key.clone(), WriteNode::Delete)
            } else {
                // newly added by an earlier write, so delete it in-place
                node.remove_child(key)
            };
            Ok(previous_value(prev_child_node, prev_child_value))
        },
        // Create or update a key-value pair in an object that was created by an earlier write.
        (
            WriteNode::SetObject(node),
            Key::ObjectKey(key),
            Write::Value(value)
        ) => {
            let prev_child_node = node.insert_child(key.clone(), value.into());
            Ok(prev_child_node.and_then(WriteNode::into_replacement)) // no fallback to the existing object
        }
        // Remove a key-value pair from an object created by an earlier write.
        (
            WriteNode::SetObject(node),
            Key::ObjectKey(key),
            Write::Delete
        ) => {
            Ok(node.remove_child(key).and_then(WriteNode::into_replacement))
        },
        // Replace or append an item in the existing list.
        (
            WriteNode::WalkList(list),
            Key::ListIndex(index),
            Write::Value(value)
        ) => {
            let prev_child_node = list
                .set(*index, value)
                .map_err(|_| Invalid(PathError::InvalidIndex(last_index)))?;
            let prev_child_value = parent_value.and_then(|value| value.lookup(last_key));
            Ok(previous_value(prev_child_node, prev_child_value))
        },
        // Mark an item in the existing list for deletion without shifting later indexes.
        (
            WriteNode::WalkList(list),
            Key::ListIndex(index),
            Write::Delete
        ) => {
            let prev_child_node = list.delete(*index);
            let prev_child_value = parent_value.and_then(|value| value.lookup(last_key));
            Ok(previous_value(prev_child_node, prev_child_value))
        }
        // Replace or append an item in a list created by an earlier write.
        (
            WriteNode::SetList(list),
            Key::ListIndex(index),
            Write::Value(value)
        ) => {
            let prev_child_node = list
                .set(*index, value)
                .map_err(|_| Invalid(PathError::InvalidIndex(last_index)))?;
            Ok(prev_child_node.and_then(WriteNode::into_replacement)) // no fallback to the existing list
        }
        // Mark an item for deletion in a list created by an earlier write.
        (
            WriteNode::SetList(list),
            Key::ListIndex(index),
            Write::Delete
        ) => {
            Ok(list.delete(*index).and_then(WriteNode::into_replacement))
        }
        // in this case, second-last node
        // in the path is a SetScalar node
        // which is allowed to be changed to
        // a SetObject node
        (
            parent_node,
            Key::ObjectKey(key),
            Write::Value(value)
        ) if parent_node.is_set_scalar() => {
            *parent_node = WriteNode::new_set_object();
            parent_node.insert_child_to_object_node(key, value.into());
            // No value was held
            // along `path` previously
            Ok(None)
        },
        // The compiler requires this arm for matching all cases.
        (
            WriteNode::SetScalar(_),
            Key::ObjectKey(_),
            Write::Value(_)
        ) => {
            Err(Invalid(PathError::ExpectedObject(last_index)))
        }
    }
}

/// Try to create a new `WriteNode` tree,
/// created by walking `path` in `object`
/// and building a new node for each key.
///
/// Succeeds when `path` is
/// an actual path inside `object`.
///
/// If successful, returns the
/// previous value held in the
/// `object` at the end of the `path`
/// and the new `WriteNode` tree.
///
/// Otherwise, returns an error with
/// the index `i` in `path` where
/// the key `path[i]` could not be found.
fn new_tree_with_write(
    path: &[Key],
    object: &FlowValue,
    write: Write,
) -> Result<NewTreeResult, PathError> {
    let mut tree = write_node_from_flow_value(object);

    let Some((last_key, rest)) = path.split_last() else {
        return Err(PathError::Empty);
    };

    let mut cur_node = &mut tree;
    let mut cur_object = object;

    for (i, key) in rest.iter().enumerate() {
        match (key, cur_node, cur_object) {
            // Follow a key in the existing object and add its child to the new tree.
            (
                Key::ObjectKey(key),
                WriteNode::WalkObject(node),
                FlowValue::Object(object)
            ) => {
                if let Some(child) = object.get(key) {
                    // advance cur_object to child
                    cur_object = child;
                    // advance cur_node to child node
                    let child_node = write_node_from_flow_value(cur_object);
                    cur_node = node.insert_child_and_get_mut(key.clone(), child_node);
                } else {
                    // terminate if intermediate key not found
                    return Err(PathError::MissingKey(i));
                }
            }
            // Follow an item in the existing list. An intermediate index cannot append.
            (
                Key::ListIndex(index),
                WriteNode::WalkList(node),
                FlowValue::Array(list)
            ) => {
                if let Some(child) = list.get(*index) {
                    cur_object = child;
                    let child_node = write_node_from_flow_value(cur_object);
                    cur_node = node
                        .insert_existing(*index, child_node)
                        .ok_or(PathError::MissingItem(i))?;
                } else {
                    // terminate if intermediate key not found
                    return Err(PathError::MissingItem(i));
                }
            }
            // An intermediate object key cannot be used on a list or scalar value.
            (Key::ObjectKey(_), _, _) => {
                return Err(PathError::ExpectedObject(i));
            }
            // An intermediate list index cannot be used on an object or scalar value.
            (Key::ListIndex(_), _, _) => {
                return Err(PathError::ExpectedList(i));
            }
        }
    }

    let last_index = path.len() - 1;
    match (last_key, cur_node, cur_object, write) {
        // Create or update a key-value pair in the existing object.
        // Return the previous value, if any.
        (
            Key::ObjectKey(key),
            WriteNode::WalkObject(node),
            FlowValue::Object(object),
            Write::Value(value),
        ) => {
            node.insert_child(key.clone(), value.into());
            let Some(previous_value) = object.get(key).cloned() else {
                return Ok(NewTreeResult::Write { tree });
            };
            Ok(NewTreeResult::Overwrite { tree, previous_value })
        }
        // Mark the key for deletion. Discard the new tree if the key is absent.
        (
            Key::ObjectKey(key),
            WriteNode::WalkObject(node),
            FlowValue::Object(object),
            Write::Delete,
        ) => {
            let Some(previous_value) = object.get(key).cloned() else {
                return Ok(NewTreeResult::NoopDelete);
            };
            node.insert_child(key.clone(), WriteNode::Delete);
            Ok(NewTreeResult::Overwrite { tree, previous_value })
        }
        // Replace or append an item in the existing list without leaving a gap.
        (
            Key::ListIndex(index),
            WriteNode::WalkList(node),
            FlowValue::Array(list),
            Write::Value(value),
        ) => {
            node.set(*index, value) .map_err(|_| PathError::InvalidIndex(last_index))?;
            let Some(previous_value) = list.get(*index).cloned() else {
                return Ok(NewTreeResult::Write { tree });
            };
            Ok(NewTreeResult::Overwrite { tree, previous_value })
        }
        // Mark the item for deletion. Discard the new tree if the index is out of bounds.
        (
            Key::ListIndex(index),
            WriteNode::WalkList(node),
            FlowValue::Array(list),
            Write::Delete,
        ) => {
            let Some(previous_value) = list.get(*index).cloned() else {
                return Ok(NewTreeResult::NoopDelete);
            };
            node.delete(*index);
            Ok(NewTreeResult::Overwrite { tree, previous_value })
        }
        // in this case, we overwrite
        // the parent which is currently a scalar,
        // to now become an object
        (Key::ObjectKey(key), write_node, parent, Write::Value(value))
            if write_node.is_set_scalar() && parent.is_scalar() =>
        {
            *write_node = WriteNode::new_set_object();
            write_node.insert_child_to_object_node(key, value.into());
            Ok(NewTreeResult::Write { tree })
        }
        // Reject a key on a list or a deletion on a scalar.
        (Key::ObjectKey(_), _, _, _) => Err(PathError::ExpectedObject(last_index)),
        // Reject a list index on an object or scalar.
        (Key::ListIndex(_), _, _, _) => Err(PathError::ExpectedList(last_index)),
    }
}

pub(super) fn write_node_from_flow_value(value: &FlowValue) -> WriteNode {
    match value {
        FlowValue::Object(_) => WriteNode::new_walk_object(),
        FlowValue::Array(list) => WriteNode::new_walk_list(list.len()),
        other => WriteNode::SetScalar(other.clone()),
    }
}

pub(super) fn get_child_value<'a>(
    parent: &WriteNode,
    parent_value: Option<&'a FlowValue>,
    key: &Key,
    i: usize,
) -> Result<&'a FlowValue, PathError> {
    match (parent, key) {
        (WriteNode::Delete, _) => Err(PathError::Deleted(i - 1)),
        (WriteNode::WalkObject(_), Key::ObjectKey(_)) => parent_value
            .and_then(|value| value.lookup(key))
            .ok_or(PathError::MissingKey(i)),
        (WriteNode::WalkList(_), Key::ListIndex(_)) => parent_value
            .and_then(|value| value.lookup(key))
            .ok_or(PathError::MissingItem(i)),
        (WriteNode::SetObject(_), Key::ObjectKey(_)) => Err(PathError::MissingKey(i)),
        (WriteNode::SetList(_), Key::ListIndex(_)) => Err(PathError::MissingItem(i)),
        (_, Key::ObjectKey(_)) => Err(PathError::ExpectedObject(i)),
        (_, Key::ListIndex(_)) => Err(PathError::ExpectedList(i)),
    }
}
