//! Resolve writes against pending edits and the base object.

use crate::{
    tree::write_tree::{Key, PathError, WriteNode, previous_value},
    types::FlowValue,
};

/// Why a write could not finish in the pending tree.
#[derive(Debug)]
enum WriteError<'a> {
    Invalid(PathError),
    /// The remaining path needs to be attached to the tree.
    Missing {
        /// Position of the first missing key in the path.
        index: usize,
        /// The node that will receive the new child.
        parent: &'a mut WriteNode,
        /// The corresponding value in the base object, if present.
        parent_value: Option<&'a FlowValue>,
        /// The value to write at the end of the path.
        write_value: FlowValue,
    },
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

pub(super) fn write(
    path: &[Key],
    write_value: FlowValue,
    root: &mut WriteNode,
    object: &FlowValue,
) -> Result<Option<FlowValue>, PathError> {
    match write_in_tree(path, write_value, root, object) {
        Ok(previous) => Ok(previous),
        Err(WriteError::Invalid(error)) => Err(error),
        Err(WriteError::Missing {
            index,
            parent,
            parent_value,
            write_value,
        }) => {
            let key = &path[index];
            let start = index + 1;
            let suffix = &path[start..];
            let object = get_child_value(parent, parent_value, key, index)?;
            let (previous, tree) = write_with_tree(suffix, object, write_value)
                .map_err(|error| error.offset(start))?;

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

    let mut parent_node = &mut *root;
    let mut parent_value = Some(object);

    for (i, key) in rest.iter().enumerate() {
        if parent_node.get_child_mut(key).is_none() {
            return Err(WriteError::Missing {
                index: i,
                parent: parent_node,
                parent_value,
                write_value,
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
    let previous = match (&mut *parent_node, last_key) {
        // failure cases
        (WriteNode::Delete, _) => return Err(Invalid(PathError::Deleted(last_index - 1))),
        (WriteNode::WalkObject(_) | WriteNode::SetObject(_), Key::ListIndex(_)) => {
            return Err(Invalid(PathError::ExpectedList(last_index)));
        }
        (WriteNode::WalkList(_) | WriteNode::SetList(_), Key::ObjectKey(_)) => {
            return Err(Invalid(PathError::ExpectedObject(last_index)));
        }
        // success cases
        (WriteNode::WalkObject(node), Key::ObjectKey(key)) => {
            // build a new node from `write_value`
            // via WriteNode::from (for FlowValue)
            let new_child = write_value.into();
            // add the new node and extract the previous
            // child node held under the same `key`, if there is one.
            // Return such previous child node, if found, as a FlowValue.
            let prev_child_node = node.insert_child(key.clone(), new_child);
            // fallback to the base object
            // to see if the `path` held a value
            // at this `last_key`
            let prev_child_value = parent_value.and_then(|value| value.lookup(last_key));
            previous_value(prev_child_node, prev_child_value)
        }
        (WriteNode::SetObject(node), Key::ObjectKey(key)) => {
            let prev_child_node = node.insert_child(key.clone(), write_value.into());
            prev_child_node.and_then(WriteNode::into_replacement) // no fallback to base object
        }
        (WriteNode::WalkList(list), Key::ListIndex(index)) => {
            let prev_child_node = list
                .set(*index, write_value)
                .map_err(|_| Invalid(PathError::InvalidIndex(last_index)))?;
            let prev_child_value = parent_value.and_then(|value| value.lookup(last_key));
            previous_value(prev_child_node, prev_child_value)
        }
        (WriteNode::SetList(list), Key::ListIndex(index)) => {
            let prev_child_node = list
                .set(*index, write_value)
                .map_err(|_| Invalid(PathError::InvalidIndex(last_index)))?;
            prev_child_node.and_then(WriteNode::into_replacement) // no fallback to base object
        }
        // in this case, second-last node
        // in the path is a SetScalar node
        // which is allowed to be changed to
        // a SetObject node
        (write_node, Key::ObjectKey(key)) if write_node.is_set_scalar() => {
            *write_node = WriteNode::new_set_object();
            write_node.insert_child_to_object_node(key, write_value.into());
            // No value was held
            // along `path` previously
            None
        }
        (WriteNode::SetScalar(_), _) => return Err(Invalid(PathError::ExpectedList(last_index))),
    };
    Ok(previous)
}

/// Try to create a `WriteNode`
/// tree from `path`,
/// using `object`
/// to determine the value
/// held under each node.
/// If successful, returns
/// the previous value held
/// in the `object` at the end
/// of the `path`, and the new
/// `WriteNode` tree.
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
) -> Result<(Option<FlowValue>, WriteNode), PathError> {
    let mut new_tree = write_node_from_flow_value(object);

    let Some((last_key, rest)) = path.split_last() else {
        return Err(PathError::Empty);
    };

    let mut cur_node = &mut new_tree;
    let mut cur_object = object;

    for (i, key) in rest.iter().enumerate() {
        match (key, cur_node, cur_object) {
            (Key::ObjectKey(key), WriteNode::WalkObject(node), FlowValue::Object(object)) => {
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
            (Key::ListIndex(index), WriteNode::WalkList(node), FlowValue::Array(list)) => {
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
        (Key::ObjectKey(key), WriteNode::WalkObject(node), FlowValue::Object(object)) => {
            let new_child = write_value.into();
            node.insert_child(key.clone(), new_child);
            Ok((object.get(key).cloned(), new_tree))
        }
        (Key::ListIndex(index), WriteNode::WalkList(node), FlowValue::Array(list)) => {
            node.set(*index, write_value)
                .map_err(|_| PathError::InvalidIndex(last_index))?;
            Ok((list.get(*index).cloned(), new_tree))
        }
        // in this case, we overwrite
        // the parent which is currently a scalar,
        // to now become an object
        (Key::ObjectKey(key), write_node, value)
            if write_node.is_set_scalar() && value.is_scalar() =>
        {
            let new_child = write_value.into();
            *write_node = WriteNode::new_set_object();
            write_node.insert_child_to_object_node(key, new_child);
            Ok((None, new_tree))
        }

        (Key::ObjectKey(_), _, _) => Err(PathError::ExpectedObject(last_index)),
        (Key::ListIndex(_), _, _) => Err(PathError::ExpectedList(last_index)),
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
