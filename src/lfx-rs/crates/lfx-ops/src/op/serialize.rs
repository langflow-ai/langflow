//! Operations → JSON: as a value, and as text without building the value.

use crate::flow_value;
use crate::json::{FlowObj, FlowValue};

use crate::flow::edge::Edge;
use crate::flow::node::Node;
use crate::flow::path::Segment;
use crate::op::operation::{Change, FieldUpdate, Operation};
impl Operation {
    /// The operation as JSON. It copies every payload; a caller that owns
    /// the operation and drops it after printing uses [`Self::into_value`].
    #[must_use]
    pub fn to_value(&self) -> FlowValue {
        match self {
            Self::AddNodes(nodes) => flow_value!({
                "type": "add_nodes",
                "nodes": nodes.iter().map(|node| node.as_map().clone()).collect::<FlowValue>(),
            }),
            Self::UpdateNodes(updates) => flow_value!({
                "type": "update_nodes",
                "updates": updates.iter().map(FieldUpdate::to_value).collect::<FlowValue>(),
            }),
            Self::DeleteNodes(ids) => flow_value!({
                "type": "delete_nodes",
                "ids": ids.iter().map(String::as_str).collect::<FlowValue>(),
            }),
            Self::AddEdges(edges) => flow_value!({
                "type": "add_edges",
                "edges": edges.iter().map(|edge| edge.as_map().clone()).collect::<FlowValue>(),
            }),
            Self::DeleteEdges(ids) => flow_value!({
                "type": "delete_edges",
                "ids": ids.iter().map(String::as_str).collect::<FlowValue>(),
            }),
        }
    }

    /// The operation as JSON, with its payload moved into the result instead of copied.
    #[must_use]
    pub fn into_value(self) -> FlowValue {
        let (kind, key, payload) = match self {
            Self::AddNodes(nodes) => ("add_nodes", "nodes", objects(nodes, Node::into_map)),
            Self::UpdateNodes(updates) => (
                "update_nodes",
                "updates",
                FlowValue::Array(updates.into_iter().map(FieldUpdate::into_value).collect()),
            ),
            Self::DeleteNodes(ids) => ("delete_nodes", "ids", strings(ids)),
            Self::AddEdges(edges) => ("add_edges", "edges", objects(edges, Edge::into_map)),
            Self::DeleteEdges(ids) => ("delete_edges", "ids", strings(ids)),
        };
        let mut operation = FlowObj::new();
        operation.insert("type".into(), FlowValue::from(kind));
        operation.insert(key.into(), payload);
        FlowValue::Object(operation)
    }
}

fn objects<T>(objects: Vec<T>, into_map: fn(T) -> FlowObj) -> FlowValue {
    FlowValue::Array(
        objects
            .into_iter()
            .map(|object| FlowValue::Object(into_map(object)))
            .collect(),
    )
}

fn strings(strings: Vec<String>) -> FlowValue {
    FlowValue::Array(strings.into_iter().map(FlowValue::from).collect())
}

impl FieldUpdate {
    /// The update as JSON. It copies the value; see [`Self::into_value`].
    #[must_use]
    pub fn to_value(&self) -> FlowValue {
        let path = FlowValue::Array(self.path.iter().map(Segment::to_value).collect());
        match &self.change {
            Change::Set(value) => {
                let value = value.clone();
                flow_value!({"id": self.id.as_str(), "path": path, "op": "set_field", "value": value})
            }
            Change::Delete => {
                flow_value!({"id": self.id.as_str(), "path": path, "op": "delete_field"})
            }
        }
    }

    /// The update as JSON, with its path and value moved into the result instead of copied.
    #[must_use]
    pub fn into_value(self) -> FlowValue {
        let mut update = FlowObj::new();
        update.insert("id".into(), FlowValue::from(self.id));
        update.insert(
            "path".into(),
            FlowValue::Array(
                self.path
                    .into_segments()
                    .into_iter()
                    .map(Segment::into_value)
                    .collect(),
            ),
        );
        match self.change {
            Change::Set(value) => {
                update.insert("op".into(), FlowValue::from("set_field"));
                update.insert("value".into(), value);
            }
            Change::Delete => {
                update.insert("op".into(), FlowValue::from("delete_field"));
            }
        }
        FlowValue::Object(update)
    }
}

#[cfg(feature = "bindings")]
impl Operation {
    /// Encode the operation as JSON text, as [`crate::json::serialize::encode_value`]
    /// encodes [`Self::to_value`], without building that value.
    pub(crate) fn encode_json(&self, buf: &mut Vec<u8>, escape_non_ascii: bool) {
        use crate::json::serialize::{encode_map, encode_seq, encode_str};
        buf.extend_from_slice(b"{\"type\":");
        encode_str(buf, self.kind().as_str(), escape_non_ascii);
        match self {
            Self::AddNodes(nodes) => {
                buf.extend_from_slice(b",\"nodes\":");
                encode_seq(buf, nodes, |buf, node| {
                    encode_map(buf, node.as_map(), escape_non_ascii);
                });
            }
            Self::UpdateNodes(updates) => {
                buf.extend_from_slice(b",\"updates\":");
                encode_seq(buf, updates, |buf, update| {
                    update.encode_json(buf, escape_non_ascii);
                });
            }
            Self::DeleteNodes(ids) | Self::DeleteEdges(ids) => {
                buf.extend_from_slice(b",\"ids\":");
                encode_seq(buf, ids, |buf, id| encode_str(buf, id, escape_non_ascii));
            }
            Self::AddEdges(edges) => {
                buf.extend_from_slice(b",\"edges\":");
                encode_seq(buf, edges, |buf, edge| {
                    encode_map(buf, edge.as_map(), escape_non_ascii);
                });
            }
        }
        buf.push(b'}');
    }
}

#[cfg(feature = "bindings")]
impl FieldUpdate {
    fn encode_json(&self, buf: &mut Vec<u8>, escape_non_ascii: bool) {
        use crate::json::serialize::{encode_seq, encode_str, encode_value};
        buf.extend_from_slice(b"{\"id\":");
        encode_str(buf, &self.id, escape_non_ascii);
        buf.extend_from_slice(b",\"path\":");
        encode_seq(buf, self.path.iter(), |buf, segment| match segment {
            Segment::Key(key) => key.encode_json(buf, escape_non_ascii),
            Segment::Item(key) => {
                buf.extend_from_slice(b"{\"key\":");
                key.encode_json(buf, escape_non_ascii);
                buf.push(b'}');
            }
        });
        match &self.change {
            Change::Set(value) => {
                buf.extend_from_slice(b",\"op\":\"set_field\",\"value\":");
                encode_value(buf, value, escape_non_ascii);
            }
            Change::Delete => buf.extend_from_slice(b",\"op\":\"delete_field\""),
        }
        buf.push(b'}');
    }
}
