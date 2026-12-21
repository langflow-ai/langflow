//! Replay one stored batch at a time. Commit each batch before the next
//! so its additions and deletions become part of the next base.
//!
//! Replay runs no rule. The operations passed the rules when
//! they were applied, and a newer rule must not stop history
//! from replaying. Stored operations list every edge they
//! delete, so replay deletes no edge itself. It fails only when
//! an operation cannot be carried out:
//!
//! - `add_nodes` or `add_edges` adds an id that the flow
//!   already has, or a node id deleted in this batch;
//! - `add_edges` names a source or target node that does not
//!   exist;
//! - `update_nodes` or `delete_nodes` names a node that does
//!   not exist;
//! - an update or deletion targets a node added in this batch;
//! - an update's path does not exist up to its last segment;
//! - a list item segment before the last one matches no item,
//!   or two items.
//!
//! [`apply`](crate::op::apply) makes the same checks, so its
//! forward operations always replay to the same flow.

use crate::flow::edge::Edge;
use crate::json::FlowValue;
use crate::json::serialize::quoted;
use crate::op::apply::Mode;
use crate::op::field_update::{AddedEdges, FieldBackward, SeqNum};
use crate::op::operation::{FieldUpdate, Operation};
use crate::op::{ApplyOptions, ReplayOptions, Replayed, Report};
use crate::state::GraphState;
use crate::violation::error::{Result, invalid};

impl GraphState {
    /// Replay one batch of stored operations in order. On an
    /// error nothing is replayed. A deleted node keeps its
    /// edges unless the operations delete them.
    ///
    /// # Errors
    ///
    /// An operation cannot be carried out on the flow.
    pub fn replay(
        &mut self,
        operations: Vec<Operation>,
        options: ReplayOptions,
    ) -> Result<Replayed> {
        let mut report = Report::new(ApplyOptions {
            forward: false,
            backward: options.backward,
        });
        self.run_batch(operations, &mut report, Self::replay_operation)?;
        self.commit();
        Ok(Replayed {
            backward: report.into_applied().backward,
        })
    }

    fn replay_operation(&mut self, operation: Operation, report: &mut Report) -> Result<()> {
        match operation {
            Operation::AddNodes(nodes) => self.add_nodes(nodes, report)?,
            Operation::UpdateNodes(updates) => self.replay_update_nodes(updates, report)?,
            Operation::DeleteNodes(ids) => self
                .remove_nodes(&ids, report, None)
                .map_err(|id| invalid!("delete_nodes: node does not exist: {}", quoted(id)))?,
            Operation::AddEdges(edges) => self.replay_add_edges(edges, report)?,
            Operation::DeleteEdges(ids) => self.remove_edges(&ids, report),
        }
        Ok(())
    }

    fn replay_update_nodes(
        &mut self,
        updates: Vec<FieldUpdate>,
        report: &mut Report,
    ) -> Result<()> {
        let mut backward = report.keeps_backward().then(FieldBackward::default);
        for (index, mut update) in updates.into_iter().enumerate() {
            let context = SeqNum::new(index);
            self.write_field_update(&mut update, context, Mode::Replay, backward.as_mut())?;
        }
        if let Some(backward) = backward {
            backward.record(report);
        }
        Ok(())
    }

    fn replay_add_edges(&mut self, edges: Vec<Edge>, report: &mut Report) -> Result<()> {
        let mut added = AddedEdges::default();
        for edge in edges {
            self.require_new_edge(&edge)?;
            self.insert_added_edge(edge, report, &mut added);
        }
        added.record(report);
        Ok(())
    }
}

/// Replay stored operations on a flow graph, with no rule.
/// Loading the flow checks the structural rules
/// ([`GraphState::new`]).
///
/// # Errors
///
/// The flow breaks a structural rule, or an operation cannot be
/// carried out.
pub fn replay_flow_operations(
    base: FlowValue,
    operations: Vec<Operation>,
    options: ReplayOptions,
) -> Result<(FlowValue, Replayed)> {
    let mut state = GraphState::new(base)?;
    let replayed = state.replay(operations, options)?;
    Ok((state.into_value(), replayed))
}

#[cfg(test)]
mod tests {
    use crate::flow_value;
    use crate::rule::edge::GraphRead;

    use super::*;

    #[test]
    fn a_replay_that_deletes_a_node_but_not_its_edges_does_not_refuse() {
        let node = |id: &str| flow_value!({"id": id, "data": {"node": {"template": {"f": {"value": "", "type": "str"}}}}});
        let edge = flow_value!({"id": "e", "source": "a", "target": "b"});
        let flow = flow_value!({"nodes": [(node("a")), (node("b"))], "edges": [edge]});
        let mut state = GraphState::new(flow).unwrap();
        let delete = flow_value!([{"type": "delete_nodes", "ids": ["a"]}]);
        let delete = Operation::list_from_value(delete).unwrap();
        state.replay(delete, ReplayOptions::default()).unwrap();
        assert!(!state.graph.has_node("a"));
        assert!(state.graph.has_edge("e"));
        // The next apply checks only its own batch.
        let write = flow_value!([{"type": "update_nodes", "updates": [
            {"id": "b", "op": "set_field", "path": ["data", "node", "template", "f", "value"], "value": "x"},
        ]}]);
        let write = Operation::list_from_value(write).unwrap();
        state.apply(write, ApplyOptions::default()).unwrap();
    }
}
