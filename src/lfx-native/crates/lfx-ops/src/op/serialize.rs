//! Operations → JSON: as a value, and as text without building the value.

use crate::flow_value;
use crate::json::{FlowObject, FlowString, FlowValue};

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
                "nodes": (nodes.iter().map(|node| node.as_map().clone()).collect::<FlowValue>()),
            }),
            Self::UpdateNodes(updates) => flow_value!({
                "type": "update_nodes",
                "updates": (updates.iter().map(FieldUpdate::to_value).collect::<FlowValue>()),
            }),
            Self::DeleteNodes(ids) => flow_value!({
                "type": "delete_nodes",
                "ids": (ids.iter().cloned().map(FlowValue::String).collect::<FlowValue>()),
            }),
            Self::AddEdges(edges) => flow_value!({
                "type": "add_edges",
                "edges": (edges.iter().map(|edge| edge.as_map().clone()).collect::<FlowValue>()),
            }),
            Self::DeleteEdges(ids) => flow_value!({
                "type": "delete_edges",
                "ids": (ids.iter().cloned().map(FlowValue::String).collect::<FlowValue>()),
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
        let mut operation = FlowObject::new();
        operation.insert("type".into(), FlowValue::from(kind));
        operation.insert(key.into(), payload);
        FlowValue::Object(operation)
    }
}

fn objects<T>(objects: Vec<T>, into_map: fn(T) -> FlowObject) -> FlowValue {
    FlowValue::Array(
        objects
            .into_iter()
            .map(|object| FlowValue::Object(into_map(object)))
            .collect(),
    )
}

fn strings(strings: Vec<FlowString>) -> FlowValue {
    FlowValue::Array(strings.into_iter().map(FlowValue::String).collect())
}

impl FieldUpdate {
    /// The update as JSON. It copies the value; see [`Self::into_value`].
    #[must_use]
    pub fn to_value(&self) -> FlowValue {
        let id = self.id.as_str();
        let path = FlowValue::Array(self.path.iter().map(Segment::to_value).collect());
        match &self.change {
            Change::Set(value) => {
                let value = value.clone();
                flow_value!({"id": id, "path": path, "op": "set_field", "value": value})
            }
            Change::Delete => {
                flow_value!({"id": id, "path": path, "op": "delete_field"})
            }
        }
    }

    /// The update as JSON, with its path and value moved into the result instead of copied.
    #[must_use]
    pub fn into_value(self) -> FlowValue {
        let mut update = FlowObject::new();
        update.insert("id".into(), FlowValue::String(self.id));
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
    pub(crate) fn encode_json(&self, buf: &mut Vec<u8>) {
        use crate::json::serialize::{encode_map, encode_seq};
        buf.extend_from_slice(b"{\"type\":\"");
        buf.extend_from_slice(self.kind().as_str().as_bytes());
        match self {
            Self::AddNodes(nodes) => {
                buf.extend_from_slice(b"\",\"nodes\":");
                encode_seq(buf, nodes, |buf, node| {
                    encode_map(buf, node.as_map(), true);
                });
            }
            Self::UpdateNodes(updates) => {
                buf.extend_from_slice(b"\",\"updates\":");
                encode_seq(buf, updates, |buf, update| {
                    update.encode_json(buf);
                });
            }
            Self::DeleteNodes(ids) | Self::DeleteEdges(ids) => {
                buf.extend_from_slice(b"\",\"ids\":");
                encode_seq(buf, ids, |buf, id| id.write_ascii(buf));
            }
            Self::AddEdges(edges) => {
                buf.extend_from_slice(b"\",\"edges\":");
                encode_seq(buf, edges, |buf, edge| {
                    encode_map(buf, edge.as_map(), true);
                });
            }
        }
        buf.push(b'}');
    }
}

#[cfg(feature = "bindings")]
impl FieldUpdate {
    fn encode_json(&self, buf: &mut Vec<u8>) {
        use crate::json::serialize::{encode_seq, encode_value};
        buf.extend_from_slice(b"{\"id\":");
        self.id.write_ascii(buf);
        buf.extend_from_slice(b",\"path\":");
        encode_seq(buf, self.path.iter(), |buf, segment| match segment {
            Segment::Key(key) => key.write_ascii(buf),
            Segment::Item(key) => {
                buf.extend_from_slice(b"{\"key\":");
                key.write_ascii(buf);
                buf.push(b'}');
            }
        });
        match &self.change {
            Change::Set(value) => {
                buf.extend_from_slice(b",\"op\":\"set_field\",\"value\":");
                encode_value(buf, value, true);
            }
            Change::Delete => buf.extend_from_slice(b",\"op\":\"delete_field\""),
        }
        buf.push(b'}');
    }
}
