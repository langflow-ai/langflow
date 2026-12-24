//! A field update's place in a batch and the operations that undo it.
//! Apply and replay share them.

use std::fmt;

use crate::json::{FlowString, FlowValue};
use lfwriter_types::data_structures::hash::HashSet;

use crate::flow::edge::Edge;
use crate::flow::path::Segment;
use crate::json::serialize::quoted;
use crate::op::Report;
use crate::op::operation::{FieldUpdate, NodePath, Operation};
use crate::violation::error::{Error, invalid};

/// The edges an `add_edges` adds, kept for its forward and
/// backward operations.
#[derive(Debug, Default)]
pub(crate) struct AddedEdges {
    /// With `forward`: the added edges.
    pub(crate) edges: Vec<Edge>,
    /// With `backward`: their ids.
    pub(crate) ids: Vec<FlowString>,
    /// How many edges were added.
    pub(crate) count: usize,
}

impl AddedEdges {
    /// Record the `add_edges` and what undoes it, if it added
    /// an edge.
    pub(crate) fn record(self, report: &mut Report) {
        if self.count == 0 {
            return;
        }
        report.record(Operation::AddEdges(self.edges));
        report.record_backward(Operation::DeleteEdges(self.ids));
    }
}

/// A field update, with its place in its `update_nodes` for
/// error messages.
#[derive(Debug)]
pub(crate) struct SequencedUpdate<'w> {
    pub(crate) update: &'w FieldUpdate,
    /// Where the update is in its operation, for messages.
    pub(crate) context: SeqNum,
}

/// Where a field update is, for error messages.
/// Example: `update_nodes[1]` or `update_nodes[1].path[2]`.
#[derive(Debug, Clone, Copy)]
pub(crate) struct SeqNum {
    update: usize,
    segment: Option<usize>,
}

impl SeqNum {
    pub(crate) fn new(update: usize) -> Self {
        Self {
            update,
            segment: None,
        }
    }

    /// The place of segment `index` of the update's path.
    pub(crate) fn segment(self, index: usize) -> Self {
        Self {
            segment: Some(index),
            ..self
        }
    }
}

impl fmt::Display for SeqNum {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "update_nodes[{}]", self.update)?;
        if let Some(segment) = self.segment {
            write!(f, ".path[{segment}]")?;
        }
        Ok(())
    }
}

/// The error for the first segment of a path that does not
/// exist.
pub(crate) fn missing_segment(sequenced: &SequencedUpdate<'_>, missing: usize) -> Error {
    let context = sequenced.context;
    match &sequenced.update.path[missing] {
        Segment::Key(key) => invalid!(
            "{context}.path[{missing}]: object path part must be an existing string key: {}",
            quoted(key)
        ),
        Segment::Item(key) => invalid!(
            "{context}.path[{missing}]: list item does not exist: {}",
            quoted(key)
        ),
    }
}

// --- Backward operations of field writes ---------------------

/// The writes that undo an `update_nodes`. One operation may
/// write a path only once, so a path written twice splits into
/// separate operations.
#[derive(Debug, Default)]
pub(crate) struct FieldBackward {
    entries: Vec<FieldUpdate>,
}

impl FieldBackward {
    /// Add what undoes `update`. It puts
    /// back `current`, or deletes the path when `current` is
    /// `None`.
    pub(crate) fn add(&mut self, update: &FieldUpdate, current: Option<FlowValue>) {
        let path = update.path.clone();
        match current {
            Some(current) => {
                self.entries
                    .push(FieldUpdate::set(update.id.clone(), path, current));
            }
            None if !update.is_delete() => self
                .entries
                .push(FieldUpdate::delete(update.id.clone(), path)),
            // A delete that finds nothing writes nothing to
            // undo.
            None => {}
        }
    }

    /// Record the `update_nodes` operations that undo the
    /// operation, last write first.
    pub(crate) fn record(self, report: &mut Report) {
        let mut batch: Vec<FieldUpdate> = Vec::new();
        let mut written: HashSet<(FlowString, NodePath)> = HashSet::default();
        for entry in self.entries.into_iter().rev() {
            let key = (entry.id.clone(), entry.path.clone());
            if written.contains(&key) {
                report.record_backward(Operation::UpdateNodes(std::mem::take(&mut batch)));
                written.clear();
            }
            written.insert(key);
            batch.push(entry);
        }
        if !batch.is_empty() {
            report.record_backward(Operation::UpdateNodes(batch));
        }
    }
}
