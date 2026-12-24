//! Tests of the canonical form, its text and its hash.

use std::fmt::Write as _;

use crate::json::FlowValue;
use sha2::{Digest, Sha256};

use crate::compare::canonical_form::{
    CanonicalForm, CanonicalRef, canonical_edge, canonical_equal, canonical_graph, canonical_node,
};
use crate::compare::graph_hash::{HashWriter, flow_part, write_part};
use crate::flow::model::FLOW_MODEL;
use crate::flow_value;
use crate::json::pointer::resolve_mut;

use super::*;

/// Flow data in canonical graph form, as text.
fn canonical_graph_json(flow: &FlowValue) -> String {
    let mut out = HashWriter::text();
    write_part(flow_part(flow), &mut out);
    out.into_text()
}

#[test]
fn graphs_compare_their_canonical_forms() {
    let left = flow_value!({
        "viewport": {"x": 1i64},
        "description": "every top-level key but nodes and edges is view state",
        "nodes": [
            {"id": "b", "selected": true, "data": {"node": {"template": {}}}},
            {"id": "a", "data": {"node": {"last_updated": "x", "template": {
                "rows": {"type": "table", "value": [{"__id__": "r2", "__pos__": 2i64}, {"__id__": "r1", "__pos__": 1i64}]}
            }}}},
        ],
        "edges": [{"id": "e", "sourceHandle": "{œnameœ: œoutœ}", "animated": true}],
    });
    let right = flow_value!({
        "nodes": [
            {"id": "a", "data": {"node": {"template": {
                "rows": {"type": "table", "value": [{"__id__": "r1", "__pos__": 1i64}, {"__id__": "r2", "__pos__": 2i64}]}
            }}}},
            {"id": "b", "data": {"node": {"template": {}}}},
        ],
        "edges": [{"id": "e", "sourceHandle": "{œnameœ:œoutœ}"}],
    });
    assert!(graphs_equal(&left, &right));
    assert_eq!(graph_hash(&left), graph_hash(&right));

    let mut changed = right.clone();
    let path = [
        "nodes".into(),
        1.into(),
        "data".into(),
        "node".into(),
        "template".into(),
    ];
    resolve_mut(&mut changed, &path)
        .unwrap()
        .as_object_mut()
        .unwrap()
        .insert("x".into(), flow_value!(1i64));
    assert!(!graphs_equal(&left, &changed));
    assert_ne!(graph_hash(&left), graph_hash(&changed));
}

#[rustfmt::skip]
    const FIXTURES: [&str; 12] = [
        include_str!("../../../../fixtures/apply_cases.json"),
        include_str!("../../../../fixtures/backward_cases.json"),
        include_str!("../../../../fixtures/canonical_cases.json"),
        include_str!("../../../../fixtures/diff_cases.json"),
        include_str!("../../../../fixtures/editor_cases.json"),
        include_str!("../../../../fixtures/limit_cases.json"),
        include_str!("../../../../fixtures/merge_cases.json"),
        include_str!("../../../../fixtures/property_cases.json"),
        include_str!("../../../../fixtures/repair_cases.json"),
        include_str!("../../../../fixtures/restore_cases.json"),
        include_str!("../../../../fixtures/table_cases.json"),
        include_str!("../../../../fixtures/validation_cases.json"),
    ];

/// Every graph in every fixture case.
fn fixture_graphs() -> Vec<FlowValue> {
    let mut out = Vec::new();
    for text in FIXTURES {
        let file: FlowValue = crate::json::from_str(text).unwrap();
        let mut found = Vec::new();
        graphs(&file, &mut found);
        out.extend(found.into_iter().cloned());
    }
    out
}

#[test]
fn graph_hash_streams_the_canonical_text() {
    let all = fixture_graphs();
    assert!(all.len() > 500, "only {} graphs", all.len());
    for graph in &all {
        let text = canonical_graph_json(graph);
        let digest = Sha256::digest(text.as_bytes());
        let hex = digest.iter().fold(String::new(), |mut hex, byte| {
            write!(hex, "{byte:02x}").ok();
            hex
        });
        assert_eq!(graph_hash(graph), hex, "{graph:?}");
    }
}

#[test]
fn a_loaded_graph_hashes_as_its_value_does() {
    let mut loaded = 0;
    for graph in fixture_graphs() {
        let Ok(state) = crate::GraphState::new(graph) else {
            continue;
        };
        assert_eq!(state.graph_hash(), graph_hash(&state.to_value()));
        loaded += 1;
    }
    assert!(loaded > 300, "only {loaded} graphs loaded");
}

/// A comparison that makes every node canonical before it compares.
fn graphs_equal_eager(left: &FlowValue, right: &FlowValue) -> bool {
    fn eager(canon: CanonicalForm<'_>) -> CanonicalForm<'_> {
        match canon {
            CanonicalForm::Node(node) => canonical_node(node),
            CanonicalForm::Edge(edge) => canonical_edge(edge),
            CanonicalForm::Object(map) => CanonicalForm::Object(
                map.into_iter()
                    .map(|(key, value)| (key, eager(value)))
                    .collect(),
            ),
            CanonicalForm::Array(items) => {
                CanonicalForm::Array(items.into_iter().map(eager).collect())
            }
            other => other,
        }
    }
    let left = eager(canonical_graph(left));
    let right = eager(canonical_graph(right));
    canonical_equal(CanonicalRef::of(&left), CanonicalRef::of(&right), None)
}

/// Every graph in a fixture case, nested ones included.
fn graphs<'v>(value: &'v FlowValue, out: &mut Vec<&'v FlowValue>) {
    match value {
        FlowValue::Object(map) => {
            if map.get("nodes").is_some_and(FlowValue::is_array) {
                out.push(value);
            }
            map.values().for_each(|value| graphs(value, out));
        }
        FlowValue::Array(items) => items.iter().for_each(|value| graphs(value, out)),
        _ => {}
    }
}

/// The graph with its nodes in reverse order, and `number` under `key`
/// on each node.
fn reshuffled(graph: &FlowValue, key: &str, number: &FlowValue) -> FlowValue {
    let mut graph = graph.clone();
    if let Some(nodes) = graph
        .as_object_mut()
        .and_then(|graph| graph.get_mut("nodes"))
        .and_then(FlowValue::as_array_mut)
    {
        nodes.reverse();
        for node in nodes.iter_mut().filter_map(FlowValue::as_object_mut) {
            node.insert(key.into(), number.clone());
        }
    }
    graph
}

#[test]
fn graphs_equal_answers_as_the_eager_comparison() {
    let hidden = FLOW_MODEL
        .node_view_state
        .iter()
        .min()
        .expect("a node view-state key");
    assert!(!FLOW_MODEL.node_view_state.contains("compared"));
    let mut pairs = 0;
    for text in FIXTURES {
        let file: FlowValue = crate::json::from_str(text).unwrap();
        let cases = file
            .as_object()
            .into_iter()
            .flat_map(crate::json::FlowObject::values)
            .filter_map(FlowValue::as_array)
            .flatten();
        for case in cases {
            let mut found = Vec::new();
            graphs(case, &mut found);
            // A display-only key with a finite or an infinite number, and
            // NaN where the comparison reads it.
            let shuffled: Vec<FlowValue> = found
                .iter()
                .flat_map(|graph| {
                    [
                        reshuffled(graph, hidden, &FlowValue::from(1i64)),
                        reshuffled(graph, hidden, &FlowValue::from(f64::INFINITY)),
                        reshuffled(graph, "compared", &FlowValue::from(f64::NAN)),
                    ]
                })
                .collect();
            let all: Vec<&FlowValue> = found.into_iter().chain(&shuffled).collect();
            for left in &all {
                for right in &all {
                    let equal = graphs_equal(left, right);
                    assert_eq!(
                        equal,
                        graphs_equal_eager(left, right),
                        "{left:?}\n{right:?}"
                    );
                    pairs += 1;
                }
            }
        }
    }
    assert!(pairs > 10_000, "only {pairs} pairs");
}
