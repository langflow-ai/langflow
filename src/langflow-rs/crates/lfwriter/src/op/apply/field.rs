//! Translate keyed list items to indexes for the write tree.
//! Both directions of the log keep the original item keys.

use lfwriter_types::maps::hash::IndexSet;
use lfwriter_types::tree::{Key as Step, PathError, WriteNode};

use crate::flow::list::{ListIndex, ListProblem, check_position};
use crate::flow::model::{FLOW_MODEL, KeyedList};
use crate::flow::path::{AsKey, PathExt, Segment};
use crate::json::serialize::quoted;
use crate::json::{FlowObject, FlowString, FlowValue};
use crate::op::field_update::{FieldBackward, SeqNum, SequencedUpdate, missing_segment};
use crate::op::operation::{Change, FieldUpdate};
use crate::rule::edge::GraphRead;
use crate::state::{Graph, GraphState};
use crate::violation::error::{Error, Result, bail, invalid};

pub(crate) enum Mode<'a> {
    Apply {
        forward: bool,
        cascaded: &'a mut IndexSet<FlowString>,
    },
    Replay,
}

struct Item {
    index: usize,
    check_position: Option<&'static KeyedList>,
    move_from: Option<usize>,
}

impl GraphState {
    /// Return whether to keep this update in the forward log.
    pub(crate) fn write_field_update(
        &mut self,
        update: &mut FieldUpdate,
        context: SeqNum,
        mode: Mode<'_>,
        backward: Option<&mut FieldBackward>,
    ) -> Result<bool> {
        let id = update.id.as_str();
        let sequenced = SequencedUpdate { update, context };
        let mut path = Vec::with_capacity(update.path.len());
        let mut position = None;
        let mut move_from = None;
        for segment in update.path.iter() {
            match segment {
                Segment::Key(key) => path.push(Step::ObjectKey(key.clone())),
                Segment::Item(key) => {
                    let item = self.item_index(&sequenced, &path, key, &mode)?;
                    move_from = item.move_from;
                    if let Some(keyed) = item.check_position {
                        position = Some((path.len(), keyed));
                    }
                    path.push(Step::ListIndex(item.index));
                }
            }
        }

        let Some((node, tree)) = self.graph.nodes.change(id) else {
            return Err(self.node_write_error(id));
        };
        let base = node.as_map();
        let result = match &mut update.change {
            Change::Set(value) => {
                let value = if matches!(mode, Mode::Apply { forward: true, .. }) {
                    value.clone()
                } else {
                    std::mem::take(value)
                };
                let scalar =
                    scalar_parent(tree, base, &path).map_err(|err| invalid!("{context}: {err}"))?;
                tree.set(base, &path, value).map(|previous| match scalar {
                    Some(parent) => (path.len() - 1, Some(parent)),
                    None => (path.len(), previous),
                })
            }
            Change::Delete => {
                delete_field(tree, base, &path, move_from).map(|old| (path.len(), old))
            }
        };
        let (length, previous) =
            result.map_err(|err| path_error(&SequencedUpdate { update, context }, err))?;
        if update.is_delete() && previous.is_none() {
            return Ok(false);
        }

        // A set on a scalar replaced the parent. Undo and
        // endpoint checks must use that shorter path.
        let parent;
        let effective = if length == path.len() {
            &*update
        } else {
            let value = tree
                .construct(base, &path[..length])
                .map_err(|err| invalid!("{context}: {err}"))?
                .ok_or_else(|| invalid!("{context}: missing parent"))?;
            parent = FieldUpdate::set(
                update.id.clone(),
                update.path[..length].to_vec().try_into()?,
                value,
            );
            parent
                .check_keys_kept()
                .map_err(|err| err.into_error(&context.to_string()))?;
            &parent
        };
        if let Some((i, keyed)) = position
            && !tree
                .construct(base, &path[..=i])
                .map_err(|err| invalid!("{context}: {err}"))?
                .is_some_and(|row| keyed.has_position(&row))
        {
            bail!("{context}: {}", ListProblem::Unpositioned(&keyed.position));
        }
        self.lists.forget_under(id, &effective.path);
        if let Mode::Apply { cascaded, .. } = mode
            && let Some(old) = &previous
        {
            cascaded.extend(self.edges_at_removed(effective, old)?);
        }
        if let Some(backward) = backward {
            backward.add(effective, previous);
        }
        Ok(true)
    }

    fn node_write_error(&self, id: &str) -> Error {
        if self.graph.nodes.contains(id) {
            invalid!(
                "update_nodes: cannot update node that does not exist in the original flow: {}",
                quoted(id)
            )
        } else {
            invalid!("update_nodes: node does not exist: {}", quoted(id))
        }
    }

    /// Resolve a key against the list as edited so far in this batch.
    fn item_index(
        &mut self,
        sequenced: &SequencedUpdate<'_>,
        path: &[Step],
        key: &str,
        mode: &Mode<'_>,
    ) -> Result<Item> {
        let update = sequenced.update;
        let id = update.id.as_str();
        let i = path.len();
        let context = sequenced.context.segment(i);
        let Some((node, pending)) = self.graph.nodes.get(id) else {
            return Err(self.node_write_error(id));
        };
        if !self.graph.nodes.base().contains_key(id) {
            return Err(self.node_write_error(id));
        }
        let keyed = keyed_list(&self.graph, sequenced, i)?;
        let inner = &update.path[i + 1..];
        let position = inner.first().and_then(AsKey::as_key) == Some(&keyed.position);
        let index = self.lists.index(
            id,
            &update.path[..i],
            pending.is_some(),
            inner.is_empty() || position,
            || {
                let empty = WriteNode::default();
                let tree = pending.unwrap_or(&empty);
                let list = tree
                    .construct(node.as_map(), path)
                    .map_err(|err| invalid!("{context}: {err}"))?
                    .ok_or_else(|| missing_segment(sequenced, i.saturating_sub(1)))?;
                let items = list
                    .as_array()
                    .ok_or_else(|| path_error(sequenced, PathError::ExpectedList(i)))?;
                Ok(ListIndex::build(keyed, items))
            },
        )?;
        let found = index.find(key, &context)?;
        if matches!(mode, Mode::Apply { .. }) {
            if let Some(problem) = index.problem() {
                bail!("{context}: {problem}");
            }
            if inner.is_empty()
                && let Change::Set(value) = &update.change
            {
                check_position(keyed, value, &context)?;
            }
        }
        let item = match found {
            Some(index) => index,
            None if !inner.is_empty() => return Err(missing_segment(sequenced, i)),
            None if update.is_delete() => index.next_index(),
            None => index.append(key),
        };
        let move_from = if found.is_some() && inner.is_empty() && update.is_delete() {
            index.swap_remove(key, item)
        } else {
            None
        };
        Ok(Item {
            index: item,
            check_position: (position && matches!(mode, Mode::Apply { .. })).then_some(keyed),
            move_from,
        })
    }
}

// The tree preserves list order. Keyed lists instead move the last row
// into the gap, so the tree and the key index must both record the move.
fn delete_field(
    tree: &mut WriteNode,
    base: &FlowObject,
    path: &[Step],
    move_from: Option<usize>,
) -> Result<Option<FlowValue>, PathError> {
    let Some(last) = move_from else {
        return tree.delete(base, path);
    };
    let mut tail = path[..path.len() - 1].to_vec();
    tail.push(Step::ListIndex(last));
    let row = tree
        .delete(base, &tail)?
        .ok_or(PathError::MissingItem(path.len() - 1))?;
    tree.set(base, path, row)
}

// A field set on a scalar replaces its parent. Keep that scalar for undo
// without reconstructing objects or lists that already have pending edits.
fn scalar_parent(
    tree: &WriteNode,
    base: &FlowObject,
    path: &[Step],
) -> Result<Option<FlowValue>, PathError> {
    let Some((Step::ObjectKey(_), parent)) = path.split_last() else {
        return Ok(None);
    };
    Ok(match tree.get(parent) {
        Some(WriteNode::SetScalar(value)) => Some(value.clone()),
        Some(_) => None,
        None => tree.construct(base, parent)?.filter(FlowValue::is_scalar),
    })
}

fn path_error(sequenced: &SequencedUpdate<'_>, error: PathError) -> Error {
    let context = sequenced.context;
    match error {
        PathError::Deleted(i) | PathError::MissingKey(i) | PathError::MissingItem(i) => {
            missing_segment(sequenced, i)
        }
        PathError::ExpectedList(i) => {
            invalid!("{context}.path[{i}]: list item key on a value that is not a list")
        }
        PathError::ExpectedObject(i) => {
            if let Segment::Key(key) = &sequenced.update.path[i] {
                invalid!(
                    "{context}.path[{i}]: {} reads a key of a value that is not an object",
                    quoted(key)
                )
            } else {
                invalid!("{context}: {error}")
            }
        }
        _ => invalid!("{context}: {error}"),
    }
}

/// The keyed list whose item `path[index]` names. Checks that
/// `model.json` declares it keyed.
fn keyed_list(
    graph: &Graph,
    sequenced: &SequencedUpdate<'_>,
    index: usize,
) -> Result<&'static KeyedList> {
    let id = sequenced.update.id.as_str();
    let context = sequenced.context;
    let list_path = &sequenced.update.path[..index];
    let keyed = list_path.all_keys().then(|| {
        FLOW_MODEL.keyed_list_by(list_path, |field_path, key| {
            let keys: Vec<&str> = field_path
                .iter()
                .filter_map(AsKey::as_key)
                .chain([key])
                .collect();
            graph.node_value(id, &keys)
        })
    });
    let Some(keyed) = keyed.flatten() else {
        bail!(
            "{context}.path[{index}]: list item key on a list the node schema does not declare keyed"
        );
    };
    Ok(keyed)
}
