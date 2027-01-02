//! Applying an operation batch to a flow.
//!
//! Apply runs every rule. A batch applies in order, all or nothing.
//! [`replay`](crate::op::replay) runs stored operations with the same steps
//! and no rule.
//!
//! Forward operations drop a delete that finds nothing, and add a
//! `delete_edges` for each cascade delete. Backward operations undo each
//! operation. Example: `delete_nodes ["b"]`, where `b` has the edge `e1`,
//! gives forward `delete_nodes ["b"]`, `delete_edges ["e1"]` and backward
//! `add_nodes [b]`, `add_edges [e1]`.

mod field;

use crate::json::{FlowString, FlowValue};
use lfwriter_types::maps::hash::IndexSet;

use crate::flow::edge::Edge;
use crate::flow::node::Node;
use crate::json::serialize::quoted;
use crate::op::field_update::{AddedEdges, FieldBackward, SeqNum};
use crate::op::operation::{FieldUpdate, Operation};
use crate::op::{Applied, ApplyOptions, OperationStep, Report};
use crate::rule::edge::{GraphRead, check_edge, removed_endpoints};
use crate::state::GraphState;
use crate::violation::error::{Result, bail, invalid};

pub(crate) use field::Mode;

impl GraphState {
    /// Apply a batch of operations in order, with every rule. On an error
    /// nothing is applied. It checks only what the batch changes.
    ///
    /// # Errors
    ///
    /// An operation is invalid for the flow.
    pub fn apply(&mut self, operations: Vec<Operation>, options: ApplyOptions) -> Result<Applied> {
        let applied = self.apply_pending(operations, options)?;
        self.commit();
        Ok(applied)
    }

    /// Apply a batch as [`Self::apply`] does, but stage it. [`Self::keep`]
    /// commits it, and [`Self::drop_staged`] or the next batch drops it.
    ///
    /// # Errors
    ///
    /// An operation is invalid for the flow.
    pub fn stage(&mut self, operations: Vec<Operation>, options: ApplyOptions) -> Result<Applied> {
        let applied = self.apply_pending(operations, options)?;
        self.set_staged();
        Ok(applied)
    }

    /// Apply a batch as pending changes, without committing them.
    fn apply_pending(
        &mut self,
        operations: Vec<Operation>,
        options: ApplyOptions,
    ) -> Result<Applied> {
        let mut report = Report::new(options);
        self.run_batch(operations, &mut report, Self::apply_operation)?;
        Ok(report.into_applied())
    }

    /// Carry out each operation with `step` as pending changes. On an
    /// error, drop the pending changes. The caller commits them.
    pub(crate) fn run_batch(
        &mut self,
        operations: Vec<Operation>,
        report: &mut Report,
        step: OperationStep,
    ) -> Result<()> {
        // A panicked batch or an unkept staged batch leaves its pending changes behind.
        self.drop_staged();
        self.drop_pending();
        for operation in operations {
            report.begin_operation();
            if let Err(error) = step(self, operation, report) {
                self.drop_pending();
                return Err(error);
            }
        }
        Ok(())
    }

    fn apply_operation(&mut self, operation: Operation, report: &mut Report) -> Result<()> {
        match operation {
            Operation::AddNodes(nodes) => self.add_nodes(nodes, report)?,
            Operation::UpdateNodes(updates) => self.update_nodes(updates, report)?,
            Operation::DeleteNodes(ids) => self.delete_nodes(&ids, report)?,
            Operation::AddEdges(edges) => self.add_edges(edges, report)?,
            Operation::DeleteEdges(ids) => self.remove_edges(&ids, report),
        }
        Ok(())
    }

    // --- Nodes -------------------------------------------------------------------------

    /// Add nodes. It refuses an id the flow already has. The parser checked
    /// the rest.
    pub(crate) fn add_nodes(&mut self, nodes: Vec<Node>, report: &mut Report) -> Result<()> {
        if nodes.is_empty() {
            return Ok(());
        }
        let mut added = Vec::new();
        let mut payloads = Vec::new();
        for node in nodes {
            if report.options.forward {
                payloads.push(node.clone());
            }
            if report.options.backward {
                added.push(node.id().to_owned());
            }
            if let Err(node) = self.graph.nodes.add(node.id().clone(), node) {
                bail!("add_nodes: node id already exists: {}", quoted(node.id()));
            }
        }
        report.record(Operation::AddNodes(payloads));
        report.record_backward(Operation::DeleteNodes(added));
        Ok(())
    }

    fn update_nodes(&mut self, updates: Vec<FieldUpdate>, report: &mut Report) -> Result<()> {
        if updates.is_empty() {
            return Ok(());
        }
        let mut backward = report.options.backward.then(FieldBackward::default);
        let mut applied = Vec::new();
        let mut cascaded = IndexSet::default();
        for (index, mut update) in updates.into_iter().enumerate() {
            let context = SeqNum::new(index);
            let mode = Mode::Apply {
                forward: report.options.forward,
                cascaded: &mut cascaded,
            };
            if self.write_field_update(&mut update, context, mode, backward.as_mut())?
                && report.options.forward
            {
                applied.push(update);
            }
        }
        if !applied.is_empty() {
            report.record(Operation::UpdateNodes(applied));
        }
        if let Some(backward) = backward {
            backward.record(report);
        }
        self.remove_edges(&cascaded, report);
        Ok(())
    }

    /// The edges at the endpoints that `update` removed from its node.
    /// `before` is what the path held before the write.
    fn edges_at_removed(
        &mut self,
        update: &FieldUpdate,
        before: &FlowValue,
    ) -> Result<IndexSet<FlowString>> {
        let node_id = update.id.as_str();
        let graph = &self.graph;
        let removed = removed_endpoints(
            &update.path,
            update.is_delete(),
            before,
            |keys| graph.node_value(node_id, keys),
            node_id,
        )?;
        if removed.is_empty() {
            return Ok(IndexSet::default());
        }
        let connections = self.edge_index.connections(&self.graph, node_id)?;
        Ok(removed
            .iter()
            .flat_map(|endpoint| connections.at(endpoint))
            .cloned()
            .collect())
    }

    fn delete_nodes(&mut self, ids: &[FlowString], report: &mut Report) -> Result<()> {
        let mut incident = IndexSet::default();
        self.remove_nodes(ids, report, Some(&mut incident))
            .map_err(|id| {
                invalid!(
                    "delete_nodes: cannot delete node that does not exist in the original flow: {}",
                    quoted(id)
                )
            })?;
        self.remove_edges(&incident, report);
        Ok(())
    }

    /// Remove the nodes among `ids` that have not already been deleted.
    /// When applying a batch, collect their edges in `incident` so the
    /// caller can remove them. Replay has explicit edge deletions.
    pub(crate) fn remove_nodes<'a>(
        &mut self,
        ids: &'a [FlowString],
        report: &mut Report,
        mut incident: Option<&mut IndexSet<FlowString>>,
    ) -> std::result::Result<(), &'a str> {
        let mut removed = Vec::new();
        let mut removed_nodes = Vec::new();
        for id in ids {
            if !self.graph.nodes.base().contains_key(id) {
                return Err(id);
            }
            let Some((node, writes)) = self.remove_node(id) else {
                continue; // This batch already deleted the node.
            };
            if report.options.backward {
                let mut node = node.into_owned();
                if let Some(writes) = writes {
                    writes
                        .apply(node.as_map_mut())
                        .expect("staged writes match the original node");
                }
                removed_nodes.push(node);
            }
            if let Some(edges) = &mut incident {
                edges.extend(self.graph.edge_keys_at(id).cloned());
            }
            if report.options.forward {
                removed.push(id.clone());
            }
        }
        if !removed.is_empty() {
            report.record(Operation::DeleteNodes(removed));
        }
        if !removed_nodes.is_empty() {
            report.record_backward(Operation::AddNodes(removed_nodes));
        }
        Ok(())
    }

    // --- Edges -------------------------------------------------------------------------

    /// Add edges. Each edge must pass the edge rules, with the edges before
    /// it added.
    fn add_edges(&mut self, edges: Vec<Edge>, report: &mut Report) -> Result<()> {
        let mut added = AddedEdges::default();
        for edge in edges {
            self.require_new_edge(&edge)?;
            check_edge(&self.graph, &mut self.edge_index, edge.as_map())?;
            self.insert_added_edge(edge, report, &mut added);
        }
        added.record(report);
        Ok(())
    }

    /// Check that the flow has both nodes of `edge`, and not its id.
    pub(crate) fn require_new_edge(&self, edge: &Edge) -> Result<()> {
        if self.graph.has_edge(edge.id()) {
            bail!("add_edges: edge id already exists: {}", quoted(edge.id()));
        }
        if !self.graph.has_node(edge.source()) {
            bail!(
                "add_edges: source node does not exist: {}",
                quoted(edge.source())
            );
        }
        if !self.graph.has_node(edge.target()) {
            bail!(
                "add_edges: target node does not exist: {}",
                quoted(edge.target())
            );
        }
        Ok(())
    }

    /// Add `edge`, which [`Self::require_new_edge`] checked.
    pub(crate) fn insert_added_edge(
        &mut self,
        edge: Edge,
        report: &Report,
        added: &mut AddedEdges,
    ) {
        if report.options.forward {
            added.edges.push(edge.clone());
        }
        if report.options.backward {
            added.ids.push(edge.id().to_owned());
        }
        added.count += 1;
        self.insert_edge(edge);
    }

    /// Remove the edges among `ids` that exist, each once, and record them as
    /// a `delete_edges`.
    pub(crate) fn remove_edges<'i>(
        &mut self,
        ids: impl IntoIterator<Item = &'i FlowString>,
        report: &mut Report,
    ) {
        let mut removed = Vec::new();
        let mut copies = Vec::new();
        for id in ids {
            let Some(edge) = self.remove_edge(id) else {
                continue;
            };
            if report.options.backward {
                copies.push(edge.into_owned());
            }
            if report.options.forward {
                removed.push(id.clone());
            }
        }
        if !removed.is_empty() {
            report.record(Operation::DeleteEdges(removed));
        }
        if !copies.is_empty() {
            report.record_backward(Operation::AddEdges(copies));
        }
    }
}

/// Apply operations to a flow graph, with every rule.
///
/// # Errors
///
/// The graph breaks a structural rule, or an operation is invalid for it.
pub fn apply_flow_operations(
    base: FlowValue,
    operations: Vec<Operation>,
    options: ApplyOptions,
) -> Result<(FlowValue, Applied)> {
    let mut state = GraphState::new(base)?;
    let applied = state.apply(operations, options)?;
    Ok((state.into_value(), applied))
}

#[cfg(test)]
mod tests;
