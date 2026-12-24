//! Translate keyed list items to indexes for the write tree.
//! Both directions of the log keep the original item keys.

use lfwriter_types::data_structures::hash::IndexSet;
use lfwriter_types::data_structures::write_tree::{PathError, RootNode, Segment as Step};

use crate::flow::list::{ListProblem, check_position};
use crate::flow::model::{FLOW_MODEL, KeyedList};
use crate::flow::path::{AsKey, PathExt, Segment};
use crate::json::FlowString;
use crate::json::serialize::quoted;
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
        for segment in update.path.iter() {
            match segment {
                Segment::Key(key) => path.push(Step::ObjectKey(key.clone())),
                Segment::Item(key) => {
                    let (index, check) = self.item_index(&sequenced, &path, key, &mode)?;
                    if let Some(keyed) = check {
                        position = Some((path.len(), keyed));
                    }
                    path.push(Step::ListIndex(index));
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
                tree.set(base, &path, value)
            }
            Change::Delete => tree.delete(base, &path).map(|old| (path.len(), old)),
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
                .get(base, &path[..length])
                .ok_or_else(|| invalid!("{context}: missing parent"))?;
            parent = FieldUpdate::set(
                update.id.clone(),
                update.path[..length].to_vec().try_into()?,
                value.into_owned(),
            );
            parent
                .check_keys_kept()
                .map_err(|err| err.into_error(&context.to_string()))?;
            &parent
        };
        if let Some((i, keyed)) = position
            && !tree
                .get(base, &path[..=i])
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

    /// Resolve the item against the list as assigned, including
    /// indexes reserved for earlier appends. The tree checks
    /// whether the item still exists at this index.
    fn item_index(
        &mut self,
        sequenced: &SequencedUpdate<'_>,
        path: &[Step],
        key: &str,
        mode: &Mode<'_>,
    ) -> Result<(usize, Option<&'static KeyedList>)> {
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
        let empty = RootNode::default();
        let items = pending
            .unwrap_or(&empty)
            .list(node.as_map(), path)
            .map_err(|err| path_error(sequenced, err))?;
        let keyed = keyed_list(&self.graph, sequenced, i)?;
        let inner = &update.path[i + 1..];
        let position = inner.first().and_then(AsKey::as_key) == Some(&keyed.position);
        let index = self.lists.index(
            id,
            &update.path[..i],
            keyed,
            items,
            pending.is_some(),
            inner.is_empty() || position,
        );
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
        let slot = match found {
            Some(index) => index,
            None if !inner.is_empty() => return Err(missing_segment(sequenced, i)),
            None if update.is_delete() => index.next_index(),
            None => index.append(key),
        };
        Ok((
            slot,
            (position && matches!(mode, Mode::Apply { .. })).then_some(keyed),
        ))
    }
}

fn path_error(sequenced: &SequencedUpdate<'_>, error: PathError) -> Error {
    let context = sequenced.context;
    match error {
        PathError::MissingKey(i) | PathError::MissingItem(i) => missing_segment(sequenced, i),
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
