//! [`Graph`]: nodes and edges by id, and edges by the nodes
//! they touch. [`Lists`]: the keyed-list indexes of stored
//! nodes.

use std::borrow::Cow;

use crate::json::{FlowObject, FlowString, FlowValue};
use lfwriter_types::maps::hash::{HashMap, HashSet, IndexSet};
use lfwriter_types::maps::pending::PendingMap;

use crate::flow::edge::Edge;
use crate::flow::list::ListIndex;
use crate::flow::node::Node;
use crate::flow::path::Segment;
use crate::rule::edge::GraphRead;
use crate::violation::error::Result;
use lfwriter_types::tree::{Key as Step, WriteNode};

/// The ids of the edges at each node.
#[derive(Debug, Default)]
pub(crate) struct EdgesAt {
    by_node: PendingMap<IndexSet<FlowString>>,
}

impl EdgesAt {
    pub(super) fn commit(&mut self) {
        self.by_node.commit();
    }

    pub(super) fn attach(&mut self, edge: &Edge) {
        for end in ends(edge) {
            if self
                .by_node
                .update(end, |ids| ids.insert(edge.id().clone()))
                .is_none()
            {
                self.by_node
                    .insert(end, IndexSet::from_iter([edge.id().clone()]));
            }
        }
    }

    pub(super) fn detach(&mut self, id: &str, edge: &Edge) {
        for end in ends(edge) {
            // Remove the last id with its key, without copying
            // the set.
            let kept = self.by_node.update_if(
                end,
                |ids| ids.len() > 1,
                |ids| {
                    ids.shift_remove(id);
                },
            );
            if !kept {
                self.by_node.delete(end);
            }
        }
    }
}

fn ends(edge: &Edge) -> impl Iterator<Item = &str> {
    let source = edge.source();
    let target = edge.target();
    [source, target]
        .into_iter()
        .take(if source == target { 1 } else { 2 })
}

/// Nodes and edges by id, and edges by the nodes they touch.
#[derive(Debug)]
pub(crate) struct Graph {
    pub(crate) nodes: PendingMap<Node, WriteNode>,
    pub(super) edges: PendingMap<Edge>,
    pub(super) edges_at: EdgesAt,
}

impl Graph {
    /// The ids of the edges at a node.
    pub fn edges_at(&self, node_id: &str) -> impl Iterator<Item = &str> {
        self.edge_keys_at(node_id).map(FlowString::as_str)
    }

    /// The shared ids of the edges at a node, in the same order
    /// as `edges_at`.
    pub(crate) fn edge_keys_at(&self, node_id: &str) -> impl Iterator<Item = &FlowString> {
        self.edges_at
            .by_node
            .get(node_id)
            .into_iter()
            .flat_map(|(ids, _)| ids)
    }

    /// Whether the graph has an edge with `id`.
    pub fn has_edge(&self, id: &str) -> bool {
        self.edges.contains(id)
    }

    pub(super) fn drop_pending(&mut self) {
        self.nodes.drop_pending();
        self.edges.drop_pending();
        self.edges_at.by_node.drop_pending();
    }
}

impl GraphRead for Graph {
    fn has_node(&self, id: &str) -> bool {
        self.nodes.contains(id)
    }

    fn node_value(&self, id: &str, path: &[&str]) -> Option<Cow<'_, FlowValue>> {
        let (node, writes) = self.nodes.get(id)?;
        if let Some(writes) = writes {
            let path: Vec<Step> = path
                .iter()
                .map(|key| Step::ObjectKey((*key).into()))
                .collect();
            return writes
                .construct(node.as_map(), &path)
                .expect("staged writes match the original node")
                .map(Cow::Owned);
        }

        let mut value = node.as_value();
        for key in path {
            let object = value.as_object()?;
            value = object.get(key)?;
        }
        Some(Cow::Borrowed(value))
    }

    fn edge(&self, id: &str) -> Option<&FlowObject> {
        self.edges.get(id).map(|(edge, _)| edge.as_map())
    }

    fn edge_ids_at(&self, node_id: &str) -> impl Iterator<Item = &str> {
        self.edges_at(node_id)
    }
}

/// The keyed lists indexed so far, by node and by the path of
/// the list.
///
/// During a batch they map keys to current indexes in the
/// write tree. Ordinary cell edits keep their indexes.
#[derive(Debug, Default)]
pub(crate) struct Lists {
    by_node: HashMap<String, Vec<IndexedList>>,
    /// Only these nodes may have indexes built from a
    /// replacement or extended with a new item in this batch.
    pending: HashSet<String>,
}

/// The index of one list of a node.
#[derive(Debug)]
struct IndexedList {
    /// The object keys that lead to the list.
    path: Vec<Segment>,
    index: ListIndex,
    /// A structural write or position change requires reindexing after commit.
    dirty: bool,
}

impl Lists {
    /// Build the index on first use, before edits can shift list items.
    /// Every part of `path` is an object key.
    pub fn index(
        &mut self,
        node_id: &str,
        path: &[Segment],
        staged: bool,
        dirty: bool,
        build: impl FnOnce() -> Result<ListIndex>,
    ) -> Result<&mut ListIndex> {
        let lists = self.by_node.entry(node_id.to_owned()).or_default();
        let position = if let Some(position) = lists.iter().position(|list| path == list.path) {
            position
        } else {
            let index = build()?;
            if staged {
                self.pending.insert(node_id.to_owned());
            }
            lists.push(IndexedList {
                path: path.to_vec(),
                index,
                dirty: false,
            });
            lists.len() - 1
        };
        if dirty {
            self.pending.insert(node_id.to_owned());
            lists[position].dirty = true;
        }
        Ok(&mut lists[position].index)
    }

    /// Rebuild changed lists on the next read.
    pub(super) fn commit(&mut self, id: &str) {
        if self.pending.remove(id)
            && let Some(lists) = self.by_node.get_mut(id)
        {
            lists.retain(|list| !list.dirty);
        }
    }

    pub(super) fn drop_pending(&mut self) {
        for id in self.pending.drain() {
            self.by_node.remove(&id);
        }
    }

    /// A replacement or deletion also hides the lists below it.
    pub fn forget_under(&mut self, id: &str, path: &[Segment]) {
        if let Some(lists) = self.by_node.get_mut(id) {
            lists.retain(|list| !list.path.starts_with(path));
        }
    }

    pub(super) fn forget_node(&mut self, node_id: &str) {
        self.pending.remove(node_id);
        self.by_node.remove(node_id);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::flow::model::{FLOW_MODEL, OUTPUTS_PATH};
    use crate::flow_value;

    #[test]
    fn cell_edits_reuse_the_index_across_batches_and_rollbacks() -> Result<()> {
        let mut lists = Lists::default();
        let path: Vec<_> = OUTPUTS_PATH
            .iter()
            .map(|key| Segment::Key((*key).into()))
            .collect();
        let keyed = FLOW_MODEL.listed_at(&path);
        let rows = [flow_value!({"name":"x","__pos__":1i64})];
        let build = || Ok(ListIndex::build(keyed, &rows));
        lists.index("n", &path, false, false, build)?;
        lists.commit("n");
        lists.drop_pending();
        assert_eq!(lists.by_node["n"].len(), 1);
        lists.index("n", &path, true, false, build)?;
        lists.drop_pending();
        assert_eq!(lists.by_node["n"].len(), 1);
        lists.index("n", &path, false, true, build)?.append("y");
        lists.drop_pending();
        assert!(!lists.by_node.contains_key("n"));
        lists.index("n", &path, true, false, build)?;
        lists.drop_pending();
        assert!(!lists.by_node.contains_key("n"));
        Ok(())
    }
}
