//! Resolve deletions against pending edits and the base object.

use super::write::{get_child_value, write_node_from_flow_value};
use super::write_tree::previous_value;
use super::{Key, PathError, WriteNode};
use crate::types::FlowValue;

#[derive(Debug)]
enum DeleteError<'a> {
    Invalid(PathError),
    Missing {
        /// Index in `path` of the first intermediate key missing from the tree under `root`.
        index: usize,
        /// The node that would receive the missing child.
        parent: &'a mut WriteNode,
        /// The parent's value in the base object, if any.
        parent_value: Option<&'a FlowValue>,
    },
}

/// Mark the value at `path` for deletion in `root`
/// and return its previous value, if any.
pub(super) fn delete(
    path: &[Key],
    root: &mut WriteNode,
    object: &FlowValue,
) -> Result<Option<FlowValue>, PathError> {
    match delete_in_tree(path, root, object) {
        Ok(previous) => Ok(previous),
        Err(DeleteError::Invalid(error)) => Err(error),
        Err(DeleteError::Missing {
            index,
            parent,
            parent_value,
        }) => {
            let key = &path[index];
            let start = index + 1;
            let suffix = &path[start..];
            let object = get_child_value(parent, parent_value, key, index)?;
            let Some((previous, tree)) =
                delete_with_tree(suffix, object).map_err(|error| error.offset(start))?
            else {
                return Ok(None);
            };

            match (parent, key) {
                (WriteNode::WalkObject(node), Key::ObjectKey(key)) => {
                    node.insert_child(key.clone(), tree);
                }
                (WriteNode::WalkList(node), Key::ListIndex(pos)) => {
                    node.insert_existing(*pos, tree)
                        .ok_or(PathError::MissingItem(index))?;
                }
                (_, Key::ObjectKey(_)) => return Err(PathError::ExpectedObject(index)),
                (_, Key::ListIndex(_)) => return Err(PathError::ExpectedList(index)),
            }
            Ok(Some(previous))
        }
    }
}

/// Delete the value at `path` if its parent is already in the tree.
/// Otherwise return the error with its corresponding metadata in [`DeleteError`].
fn delete_in_tree<'a>(
    path: &[Key],
    root: &'a mut WriteNode,
    object: &'a FlowValue,
) -> Result<Option<FlowValue>, DeleteError<'a>> {
    use DeleteError::Invalid;

    let Some((last_key, rest)) = path.split_last() else {
        return Err(Invalid(PathError::Empty));
    };

    let mut parent_node = root;
    let mut parent_value = Some(object);

    for (i, key) in rest.iter().enumerate() {
        if parent_node.get_child_mut(key).is_none() {
            return Err(DeleteError::Missing {
                index: i,
                parent: parent_node,
                parent_value,
            });
        }
        parent_node = parent_node
            .get_child_mut(key)
            .expect("checked the child above");
        parent_value = if parent_node.is_walk() {
            parent_value.and_then(|value| value.lookup(key))
        } else {
            None
        };
    }

    let last_index = path.len() - 1;
    let previous = match (parent_node, last_key) {
        (WriteNode::WalkObject(node), Key::ObjectKey(key)) => {
            let prev_child_value = parent_value.and_then(|value| value.lookup(last_key));
            let prev_child_node = if prev_child_value.is_some() {
                node.insert_child(key.clone(), WriteNode::Delete)
            } else {
                node.remove_child(key)
            };
            previous_value(prev_child_node, prev_child_value)
        }
        (WriteNode::SetObject(node), Key::ObjectKey(key)) => {
            node.remove_child(key).and_then(WriteNode::into_replacement)
        }
        (WriteNode::WalkList(list), Key::ListIndex(index)) => {
            let prev_child_node = list.delete(*index);
            let prev_child_value = parent_value.and_then(|value| value.lookup(last_key));
            previous_value(prev_child_node, prev_child_value)
        }
        (WriteNode::SetList(list), Key::ListIndex(index)) => {
            list.delete(*index).and_then(WriteNode::into_replacement)
        }
        (WriteNode::Delete, _) => return Err(Invalid(PathError::Deleted(last_index - 1))),
        (_, Key::ObjectKey(_)) => return Err(Invalid(PathError::ExpectedObject(last_index))),
        (_, Key::ListIndex(_)) => return Err(Invalid(PathError::ExpectedList(last_index))),
    };
    Ok(previous)
}

/// Build a separate subtree that deletes
/// the value at `path` within `object`.
/// Return the removed value and the subtree,
/// or `Ok(None)` if the final key is absent.
fn delete_with_tree(
    path: &[Key],
    object: &FlowValue,
) -> Result<Option<(FlowValue, WriteNode)>, PathError> {
    let Some((last_key, rest)) = path.split_last() else {
        return Err(PathError::Empty);
    };

    let mut new_tree = write_node_from_flow_value(object);
    let mut cur_node = &mut new_tree;
    let mut cur_object = object;

    for (i, key) in rest.iter().enumerate() {
        match (key, cur_node, cur_object) {
            (Key::ObjectKey(key), WriteNode::WalkObject(node), FlowValue::Object(object)) => {
                cur_object = object.get(key).ok_or(PathError::MissingKey(i))?;
                let child = write_node_from_flow_value(cur_object);
                cur_node = node.insert_child_and_get_mut(key.clone(), child);
            }
            (Key::ListIndex(index), WriteNode::WalkList(node), FlowValue::Array(list)) => {
                cur_object = list.get(*index).ok_or(PathError::MissingItem(i))?;
                let child = write_node_from_flow_value(cur_object);
                cur_node = node
                    .insert_existing(*index, child)
                    .ok_or(PathError::MissingItem(i))?;
            }
            (Key::ObjectKey(_), _, _) => return Err(PathError::ExpectedObject(i)),
            (Key::ListIndex(_), _, _) => return Err(PathError::ExpectedList(i)),
        }
    }

    let last_index = path.len() - 1;
    let previous = match (last_key, cur_node, cur_object) {
        (Key::ObjectKey(key), WriteNode::WalkObject(node), FlowValue::Object(object)) => {
            let Some(value) = object.get(key) else {
                return Ok(None);
            };
            node.insert_child(key.clone(), WriteNode::Delete);
            value
        }
        (Key::ListIndex(index), WriteNode::WalkList(node), FlowValue::Array(list)) => {
            let Some(value) = list.get(*index) else {
                return Ok(None);
            };
            node.delete(*index);
            value
        }
        (Key::ObjectKey(_), _, _) => return Err(PathError::ExpectedObject(last_index)),
        (Key::ListIndex(_), _, _) => return Err(PathError::ExpectedList(last_index)),
    };
    Ok(Some((previous.clone(), new_tree)))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::types::FlowObject;

    #[test]
    fn a_missing_parent_leaves_the_new_branch_detached() {
        let mut object = FlowObject::new();
        object.insert("rows".into(), vec![true].into());
        let base = FlowValue::Object(object);
        let mut root = WriteNode::new_walk_object();
        let path = [Key::ObjectKey("rows".into()), Key::ListIndex(0)];

        let Err(DeleteError::Missing {
            index: 0,
            parent,
            parent_value: Some(value),
        }) = delete_in_tree(&path, &mut root, &base)
        else {
            panic!("expected the existing tree to stop at rows");
        };
        assert!(parent.get_child_mut(&path[0]).is_none());

        let rows = value.lookup(&path[0]).unwrap();
        let (removed, mut branch) = delete_with_tree(&path[1..], rows).unwrap().unwrap();
        assert_eq!(removed, FlowValue::Bool(true));
        assert!(matches!(
            branch.get_child_mut(&path[1]),
            Some(WriteNode::Delete)
        ));
    }
}
