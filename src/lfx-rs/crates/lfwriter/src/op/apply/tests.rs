use crate::flow_value;
use crate::json::FlowValue;

use super::*;
use crate::flow::edge_handle::escape_handle;
use crate::flow::model::{EntryExt, OUTPUTS_PATH};
use crate::op::ReplayOptions;

fn target_handle(field: &str) -> FlowValue {
    flow_value!({"fieldName": field, "id": "T", "inputTypes": ["Message"], "type": "str"})
}

fn edge(id: &str, field: &str) -> FlowValue {
    let source =
        flow_value!({"dataType": "X", "id": "S", "name": "out", "output_types": ["Message"]});
    flow_value!({
        "id": id, "source": "S", "target": "T",
        "sourceHandle": (escape_handle(&source)),
        "targetHandle": (escape_handle(&target_handle(field))),
        "data": {"sourceHandle": source, "targetHandle": (target_handle(field))},
    })
}

fn operations(value: FlowValue) -> Vec<Operation> {
    Operation::list_from_value(value).unwrap()
}

#[test]
fn deletion_options_preserve_cascade_order_duplicates_and_rollback() {
    let field = flow_value!({"type": "str", "value": ""});
    let graph = flow_value!({
        "nodes": [
            {"id": "S", "data": {"node": {"template": {}, "outputs": [{"name": "out"}]}}},
            {"id": "T", "data": {"node": {"template": {"A": (&field), "B": (&field)}}}},
        ],
        "edges": [(edge("e1", "A")), (edge("e2", "B"))],
    });
    for forward in [false, true] {
        for backward in [false, true] {
            let options = ApplyOptions { forward, backward };
            let mut state = GraphState::new(graph.clone()).unwrap();
            let before = state.to_json();
            let applied = state
                .apply(
                    operations(flow_value!([
                        {"type": "delete_nodes", "ids": ["T", "S", "T"]},
                        {"type": "delete_edges", "ids": ["e1", "e1", "absent"]},
                    ])),
                    options,
                )
                .unwrap();
            let result = state.to_value();
            let result = result.as_object().unwrap();
            assert_eq!(result["nodes"], flow_value!([]));
            assert_eq!(result["edges"], flow_value!([]));
            if forward {
                assert_eq!(
                    applied.forward,
                    operations(flow_value!([
                        {"type": "delete_nodes", "ids": ["T", "S"]},
                        {"type": "delete_edges", "ids": ["e1", "e2"]},
                    ]))
                );
            } else {
                assert_eq!(applied.forward, Vec::<Operation>::new());
            }
            if backward {
                assert_eq!(applied.backward.len(), 2);
                assert_eq!(applied.backward[1], Vec::<Operation>::new());
                for batch in applied.backward.into_iter().rev() {
                    state.replay(batch, ReplayOptions::default()).unwrap();
                }
                assert_eq!(
                    state.graph_hash(),
                    GraphState::new(graph.clone()).unwrap().graph_hash()
                );
            } else {
                assert_eq!(applied.backward, Vec::<Vec<Operation>>::new());
            }
            let mut state = GraphState::new(graph.clone()).unwrap();
            let refused = operations(flow_value!([
                {"type": "delete_edges", "ids": ["e1", "e1"]},
                {"type": "delete_nodes", "ids": ["T", "absent", "S"]},
            ]));
            let error = state.apply(refused, options).unwrap_err();
            assert!(error.to_string().contains("absent"));
            assert_eq!(state.to_json(), before);
            assert!(!state.is_staged());
        }
    }
}

#[test]
fn an_update_error_names_the_update_and_the_segment() {
    let graph = flow_value!({
        "nodes": [{"id": "a", "data": {"node": {"template": {"f": {"value": 1i64}}}}}],
        "edges": [],
    });
    let mut state = GraphState::new(graph).unwrap();
    let write = flow_value!([{"type": "update_nodes", "updates": [
        {"id": "a", "op": "set_field", "path": ["position"], "value": {}},
        {"id": "a", "op": "set_field", "path": ["data", "node", "template", "f", "value", {"key": "r"}], "value": {"__id__": "r", "__pos__": 1i64}},
    ]}]);
    let error = state
        .apply(operations(write), ApplyOptions::default())
        .unwrap_err();
    assert!(
        error.message.starts_with("update_nodes[1].path[5]: "),
        "{}",
        error.message
    );
}

#[test]
fn a_kept_state_swaps_two_edges_by_deleting_and_adding_them() {
    let field = flow_value!({"type": "str", "value": ""});
    let graph = flow_value!({
        "nodes": [
            {"id": "S", "data": {"node": {"template": {}, "outputs": [{"name": "out"}]}}},
            {"id": "T", "data": {"node": {"template": {"A": (&field), "B": (&field), "C": (&field)}}}},
        ],
        "edges": [(edge("e1", "B")), (edge("e2", "A"))],
    });
    let mut state = GraphState::new(graph).unwrap();
    // This batch indexes the connections of T, which the next
    // batch reuses.
    let add = flow_value!([{"type": "add_edges", "edges": [(edge("e3", "C"))]}]);
    state
        .apply(operations(add), ApplyOptions::default())
        .unwrap();
    let swap = flow_value!([
        {"type": "delete_edges", "ids": ["e1", "e2"]},
        {"type": "add_edges", "edges": [(edge("e1", "A")), (edge("e2", "B"))]},
    ]);
    state
        .apply(operations(swap), ApplyOptions::default())
        .unwrap();
}

#[test]
fn a_refused_batch_keeps_the_indexes_earlier_batches_built() {
    let field = flow_value!({"type": "str", "value": ""});
    let graph = flow_value!({
        "nodes": [
            {"id": "S", "data": {"node": {"template": {}, "outputs": [{"name": "out"}]}}},
            {"id": "T", "data": {"node": {"template": {"A": (&field), "B": (&field)}}}},
        ],
        "edges": [(edge("e1", "A"))],
    });
    let mut state = GraphState::new(graph).unwrap();
    let add = flow_value!([{"type": "add_edges", "edges": [(edge("e2", "B"))]}]);
    state
        .apply(operations(add), ApplyOptions::default())
        .unwrap();
    assert!(state.edge_index.has_connections("T"));
    // A writes T, then the second edge into A is refused: the
    // batch changes nothing.
    let refused = flow_value!([
        {"type": "update_nodes", "updates": [
            {"id": "T", "op": "set_field", "path": ["data", "node", "template", "A", "value"], "value": "x"},
        ]},
        {"type": "add_edges", "edges": [(edge("e3", "A"))]},
    ]);
    let before = state.to_value();
    state
        .apply(operations(refused), ApplyOptions::default())
        .unwrap_err();
    assert_eq!(state.to_value(), before);
    assert!(state.edge_index.has_connections("T"));
}

fn set(id: &str, path: FlowValue, value: FlowValue) -> FlowValue {
    flow_value!({"id": id, "op": "set_field", "path": path, "value": value})
}

fn delete(id: &str, path: FlowValue) -> FlowValue {
    flow_value!({"id": id, "op": "delete_field", "path": path})
}

fn updates(updates: Vec<FlowValue>) -> Vec<Operation> {
    operations(flow_value!([{"type": "update_nodes", "updates": updates}]))
}

fn table_node() -> FlowValue {
    let row = |id: &str, pos: i64| flow_value!({"__id__": id, "__pos__": pos, "v": "x"});
    flow_value!({"id": "t", "data": {"node": {"template": {
        "rows": {"type": "table", "value": [(row("r1", 1)), (row("r2", 2)), (row("r3", 3))]},
        "text": {"type": "str", "value": ""},
    }}}})
}

fn rows_path(key: Option<&str>) -> FlowValue {
    let mut path = flow_value!(["data", "node", "template", "rows", "value"]);
    if let Some(key) = key {
        path.as_vec_mut().unwrap().push(flow_value!({"key": key}));
    }
    path
}

fn cell_path(key: &str) -> FlowValue {
    let mut path = rows_path(Some(key));
    path.as_vec_mut().unwrap().push(flow_value!("v"));
    path
}

/// A batch on a kept graph state gives what it gives on a fresh
/// one.
fn same_as_fresh(state: &mut GraphState, batch: Vec<Operation>) -> Result<()> {
    let fresh = apply_flow_operations(state.to_value(), batch.clone(), ApplyOptions::default());
    let kept = state.apply(batch, ApplyOptions::default());
    match (fresh, kept) {
        (Ok((graph, _)), Ok(_)) => {
            assert!(crate::compare::graphs_equal(&state.to_value(), &graph));
            Ok(())
        }
        (Err(_), Err(error)) => Err(error),
        (fresh, kept) => panic!("fresh {fresh:?}, kept {kept:?}"),
    }
}

#[test]
fn a_kept_table_keeps_its_index_through_writes_and_refused_batches() {
    let mut state = GraphState::new(flow_value!({"nodes": [(table_node())], "edges": []})).unwrap();
    let row = |id: &str, pos: f64| flow_value!({"__id__": id, "__pos__": pos, "v": "n"});
    same_as_fresh(
        &mut state,
        updates(vec![set("t", cell_path("r2"), flow_value!("y"))]),
    )
    .unwrap();
    same_as_fresh(
        &mut state,
        updates(vec![delete("t", rows_path(Some("r1")))]),
    )
    .unwrap();
    // Refused after a row is added and a cell written: nothing
    // changes.
    let before = state.to_value();
    let refused = updates(vec![
        set("t", rows_path(Some("r4")), row("r4", 4.0)),
        set("t", cell_path("r3"), flow_value!("z")),
        set("t", cell_path("gone"), flow_value!("z")),
    ]);
    same_as_fresh(&mut state, refused).unwrap_err();
    assert_eq!(state.to_value(), before);
    same_as_fresh(
        &mut state,
        updates(vec![
            set("t", rows_path(Some("r5")), row("r5", 0.5)),
            set("t", cell_path("r5"), flow_value!("w")),
            delete("t", rows_path(Some("r2"))),
            set("t", cell_path("r3"), flow_value!("v3")),
        ]),
    )
    .unwrap();
    same_as_fresh(
        &mut state,
        updates(vec![set("t", cell_path("r5"), flow_value!("again"))]),
    )
    .unwrap();
    let graph = state.to_value();
    let node = &graph.as_object().unwrap()["nodes"].as_array().unwrap()[0];
    let rows = node.field_value("rows").unwrap();
    let mut cells: Vec<(String, String)> = rows
        .as_array()
        .unwrap()
        .iter()
        .map(|row| {
            let row = row.as_object().unwrap();
            (
                row["__id__"].as_str().unwrap().into(),
                row["v"].as_str().unwrap().into(),
            )
        })
        .collect();
    cells.sort();
    assert_eq!(
        cells,
        [("r3".into(), "v3".into()), ("r5".into(), "again".into())]
    );
}

#[test]
fn a_field_type_written_in_the_batch_decides_whether_its_value_is_a_table() {
    let node = flow_value!({"id": "t", "data": {"node": {"template": {
        "rows": {"type": "str", "value": [{"__id__": "r1", "__pos__": 1i64}]},
    }}}});
    let graph = flow_value!({"nodes": [node], "edges": []});
    let row = flow_value!({"__id__": "r2", "__pos__": 2i64});
    let refused = updates(vec![set("t", rows_path(Some("r2")), row.clone())]);
    let error = apply_flow_operations(graph.clone(), refused, ApplyOptions::default()).unwrap_err();
    assert!(
        error.message.contains("does not declare keyed"),
        "{}",
        error.message
    );
    let typed = updates(vec![
        set(
            "t",
            flow_value!(["data", "node", "template", "rows", "type"]),
            flow_value!("table"),
        ),
        set("t", rows_path(Some("r2")), row),
    ]);
    let (graph, _) = apply_flow_operations(graph, typed, ApplyOptions::default()).unwrap();
    assert_eq!(
        graph.as_object().unwrap()["nodes"].as_array().unwrap()[0]
            .field_value("rows")
            .unwrap()
            .as_array()
            .unwrap()
            .len(),
        2
    );
}

#[test]
fn a_replaced_table_takes_item_and_cell_writes_and_can_be_undone() {
    let graph = flow_value!({"nodes": [(table_node())], "edges": []});
    let mut state = GraphState::new(graph).unwrap();
    let before = state.graph_hash();
    let field = flow_value!(["data", "node", "template", "rows"]);
    let replacement = flow_value!({"type": "table", "value": [
        {"__id__": "new", "__pos__": 1i64, "v": "a"},
        {"__id__": "gone", "__pos__": 2i64}
    ]});
    let batch = updates(vec![
        set("t", field, replacement),
        set("t", cell_path("new"), flow_value!("b")),
        delete("t", rows_path(Some("gone"))),
        set(
            "t",
            rows_path(Some("last")),
            flow_value!({"__id__": "last", "__pos__": 3i64}),
        ),
    ]);
    let applied = state
        .apply(
            batch,
            ApplyOptions {
                backward: true,
                forward: false,
            },
        )
        .unwrap();
    let rows = state
        .graph
        .node_value("t", &["data", "node", "template", "rows", "value"])
        .unwrap();
    assert_eq!(
        *rows,
        flow_value!([
            {"__id__": "new", "__pos__": 1i64, "v": "b"},
            {"__id__": "last", "__pos__": 3i64}
        ])
    );
    for batch in applied.backward.into_iter().rev() {
        state.replay(batch, ReplayOptions::default()).unwrap();
    }
    assert_eq!(state.graph_hash(), before);
}

#[test]
fn a_list_written_in_the_batch_is_checked_when_a_write_reads_its_items() {
    let graph = flow_value!({"nodes": [(table_node())], "edges": []});
    let update = |update: FlowValue| flow_value!({"type": "update_nodes", "updates": [update]});
    let batch = operations(flow_value!([
        (update(set("t", rows_path(None), flow_value!([1i64, 2i64])))),
        (update(delete("t", rows_path(Some("r1"))))),
    ]));
    let error = apply_flow_operations(graph, batch, ApplyOptions::default()).unwrap_err();
    assert!(
        error.message.contains("non-empty string key"),
        "{}",
        error.message
    );
}

#[test]
fn an_output_deleted_and_added_again_in_one_batch_takes_its_new_position() {
    let output = |name: &str, position: i64| flow_value!({"name": name, "__pos__": position});
    let node = flow_value!({"id": "n", "data": {"node": {"template": {},
        "outputs": [(output("a", 1)), (output("b", 2)), (output("c", 3))]}}});
    let outputs = |key: &str| flow_value!(["data", "node", "outputs", {"key": key}]);
    let update = |update: FlowValue| flow_value!({"type": "update_nodes", "updates": [update]});
    let batch = operations(flow_value!([
        (update(delete("n", outputs("a")))),
        (update(set("n", outputs("d"), output("d", 4)))),
        (update(set("n", outputs("a"), output("a", 5)))),
    ]));
    let mut state = GraphState::new(flow_value!({"nodes": [node], "edges": []})).unwrap();
    state.apply(batch, ApplyOptions::default()).unwrap();
    let outputs = state.graph.node_value("n", &OUTPUTS_PATH).unwrap();
    let mut order: Vec<(u64, &str)> = outputs
        .as_array()
        .unwrap()
        .iter()
        .map(|output| {
            let output = output.as_object().unwrap();
            (
                output["__pos__"].as_u64().unwrap(),
                output["name"].as_str().unwrap(),
            )
        })
        .collect();
    order.sort_unstable();
    let names: Vec<&str> = order.into_iter().map(|(_, name)| name).collect();
    assert_eq!(names, ["b", "c", "d", "a"]);
}

#[test]
fn node_changes_are_exclusive_within_a_batch() {
    let node = flow_value!({"id":"n","data":{"node":{"template":{}}},"position":{"x":1i64}});
    let original = flow_value!({"nodes":[(&node)],"edges":[]});
    let empty = flow_value!({"nodes":[],"edges":[]});
    let add = flow_value!({"type":"add_nodes","nodes":[node]});
    let delete = flow_value!({"type":"delete_nodes","ids":["n"]});
    let edit = flow_value!({"type":"update_nodes","updates":[
        (set("n", flow_value!(["position","x"]), flow_value!(2i64)))
    ]});
    for (base, batch) in [
        (&original, flow_value!([(&delete), (&add)])),
        (&original, flow_value!([(&delete), (&edit)])),
        (&empty, flow_value!([(&add), (&edit)])),
        (&empty, flow_value!([(&add), (&delete)])),
        (&empty, flow_value!([(&add), (&add)])),
    ] {
        let mut state = GraphState::new(base.clone()).unwrap();
        let batch = operations(batch);
        assert!(state.stage(batch.clone(), ApplyOptions::default()).is_err());
        assert_eq!(state.to_value(), *base);
        assert!(state.replay(batch, ReplayOptions::default()).is_err());
        assert_eq!(state.to_value(), *base);
    }

    let mut state = GraphState::new(original.clone()).unwrap();
    let batch = operations(flow_value!([(&edit), (&delete), (&delete)]));
    let report = state
        .stage(
            batch,
            ApplyOptions {
                forward: true,
                backward: true,
            },
        )
        .unwrap();
    assert_eq!(report.forward.len(), 2);
    assert_eq!(report.backward[2], []);
    let mut undo = GraphState::new(empty.clone()).unwrap();
    undo.replay(report.backward[1].clone(), ReplayOptions::default())
        .unwrap();
    assert_eq!(
        *undo.graph.node_value("n", &["position", "x"]).unwrap(),
        flow_value!(2i64)
    );
    undo.replay(report.backward[0].clone(), ReplayOptions::default())
        .unwrap();
    assert_eq!(undo.to_value(), original);
    assert_eq!(state.to_value(), original);
    assert_eq!(
        state.staged_to_json().unwrap(),
        GraphState::new(empty.clone()).unwrap().to_json()
    );
    assert!(state.drop_staged());
    assert_eq!(state.to_value(), original);

    state
        .replay(
            operations(flow_value!([(&delete), delete])),
            ReplayOptions::default(),
        )
        .unwrap();
    assert_eq!(state.to_value(), empty);
    state
        .replay(operations(flow_value!([add])), ReplayOptions::default())
        .unwrap();
    state
        .replay(operations(flow_value!([edit])), ReplayOptions::default())
        .unwrap();
    assert_eq!(
        *state.graph.node_value("n", &["position", "x"]).unwrap(),
        flow_value!(2i64)
    );
}

#[test]
fn an_edge_rule_reads_a_field_written_in_the_batch() {
    let field = flow_value!({"type": "str", "value": ""});
    let graph = flow_value!({
        "nodes": [
            {"id": "S", "data": {"node": {"template": {}, "outputs": [{"name": "out"}]}}},
            {"id": "T", "data": {"node": {"template": {"A": field}}}},
        ],
        "edges": [(edge("e1", "A"))],
    });
    let second = flow_value!({"type": "add_edges", "edges": [(edge("e2", "A"))]});
    let error = apply_flow_operations(
        graph.clone(),
        operations(flow_value!([(&second)])),
        ApplyOptions::default(),
    )
    .unwrap_err();
    assert_eq!(
        error.code,
        crate::violation::error::ErrorCode::Violation(
            crate::validate::ViolationCode::EdgeTargetOccupied
        ),
        "{error}"
    );
    let list = set(
        "T",
        flow_value!(["data", "node", "template", "A", "list"]),
        flow_value!(true),
    );
    let batch = flow_value!([{"type": "update_nodes", "updates": [list]}, second]);
    apply_flow_operations(graph, operations(batch), ApplyOptions::default()).unwrap();
}

#[test]
fn a_write_over_earlier_writes_undoes_to_the_graph_before_the_batch() {
    let graph = flow_value!({"nodes": [(table_node())], "edges": []});
    let field = flow_value!(["data", "node", "template", "rows"]);
    let batch = updates(vec![
        set("t", cell_path("r1"), flow_value!("y")),
        delete("t", rows_path(Some("r2"))),
        set("t", field, flow_value!({"type": "str", "value": "flat"})),
    ]);
    let mut state = GraphState::new(graph.clone()).unwrap();
    let options = ApplyOptions {
        backward: true,
        ..ApplyOptions::default()
    };
    let applied = state.apply(batch, options).unwrap();
    for list in applied.backward.into_iter().rev() {
        state.replay(list, ReplayOptions::default()).unwrap();
    }
    assert!(crate::compare::graphs_equal(&state.to_value(), &graph));
}

#[test]
fn a_staged_batch_is_not_read_until_it_is_kept() {
    let mut state = GraphState::new(flow_value!({"nodes": [(table_node())], "edges": []})).unwrap();
    let before = state.to_value();
    let batch = updates(vec![
        set("t", cell_path("r2"), flow_value!("y")),
        delete("t", rows_path(Some("r1"))),
    ]);
    let options = ApplyOptions {
        forward: true,
        backward: true,
    };
    let (expected_graph, expected) =
        apply_flow_operations(before.clone(), batch.clone(), options).unwrap();
    assert!(state.staged_to_json().is_none(), "nothing is staged yet");
    let staged = state.stage(batch, options).unwrap();
    assert_eq!(staged, expected);
    assert!(state.is_staged());
    assert_eq!(state.to_value(), before);
    assert_eq!(crate::json::from_str(&state.to_json()).unwrap(), before);
    // The staged graph is the graph that keep makes, while the
    // committed graph stays.
    let staged_text = state.staged_to_json().unwrap();
    assert!(crate::compare::graphs_equal(
        &crate::json::from_str(&staged_text).unwrap(),
        &expected_graph
    ));
    assert!(state.keep());
    assert!(!state.is_staged());
    assert_eq!(state.to_json(), staged_text);
    assert!(crate::compare::graphs_equal(
        &state.to_value(),
        &expected_graph
    ));
    assert!(!state.keep(), "nothing is staged after keep");
    assert!(
        state.staged_to_json().is_none(),
        "nothing is staged after keep"
    );
}

#[test]
fn a_dropped_batch_leaves_the_graph_and_its_indexes() {
    let field = flow_value!({"type": "str", "value": ""});
    let graph = flow_value!({
        "nodes": [
            {"id": "S", "data": {"node": {"template": {}, "outputs": [{"name": "out"}]}}},
            {"id": "T", "data": {"node": {"template": {"A": (&field), "B": (&field)}}}},
        ],
        "edges": [(edge("e1", "A"))],
    });
    let mut state = GraphState::new(graph).unwrap();
    let add = flow_value!([{"type": "add_edges", "edges": [(edge("e2", "B"))]}]);
    state
        .apply(operations(add), ApplyOptions::default())
        .unwrap();
    let before = state.to_value();
    let batch = flow_value!([
        {"type": "delete_edges", "ids": ["e1"]},
        {"type": "update_nodes", "updates": [
            (set("T", flow_value!(["data", "node", "template", "A", "value"]), flow_value!("x"))),
        ]},
        {"type": "add_edges", "edges": [(edge("e3", "A"))]},
    ]);
    state
        .stage(operations(batch.clone()), ApplyOptions::default())
        .unwrap();
    assert!(state.drop_staged());
    assert!(!state.is_staged());
    assert_eq!(state.to_value(), before);
    assert!(state.edge_index.has_connections("T"));
    // The indexes still hold e1 in A: a second edge into A is
    // refused.
    let second = flow_value!([{"type": "add_edges", "edges": [(edge("e3", "A"))]}]);
    state
        .apply(operations(second), ApplyOptions::default())
        .unwrap_err();
    // The dropped batch applies as it would have.
    state
        .apply(operations(batch), ApplyOptions::default())
        .unwrap();
    assert!(!state.drop_staged(), "nothing is staged after apply");
}

#[test]
fn a_refused_batch_is_not_staged() {
    let mut state = GraphState::new(flow_value!({"nodes": [(table_node())], "edges": []})).unwrap();
    let before = state.to_value();
    let refused = updates(vec![
        set("t", cell_path("r2"), flow_value!("y")),
        set("t", cell_path("gone"), flow_value!("z")),
    ]);
    state.stage(refused, ApplyOptions::default()).unwrap_err();
    assert!(!state.is_staged());
    assert!(!state.keep());
    assert_eq!(state.to_value(), before);
}

#[test]
fn a_group_sub_flow_node_is_not_selected_by_key() {
    let inner =
        flow_value!({"id": "lm", "data": {"node": {"template": {"api_key": {"value": ""}}}}});
    let graph = flow_value!({
        "nodes": [{"id": "g", "data": {"node": {
            "template": {},
            "flow": {"data": {"nodes": [inner], "edges": []}},
        }}}],
        "edges": [],
    });
    let path = flow_value!([
        "data", "node", "flow", "data", "nodes", {"key": "lm"},
        "data", "node", "template", "api_key", "value",
    ]);
    let write = flow_value!([{"type": "update_nodes", "updates": [
        {"id": "g", "op": "set_field", "path": path, "value": "x"},
    ]}]);
    let error =
        apply_flow_operations(graph, operations(write), ApplyOptions::default()).unwrap_err();
    assert!(
        error.to_string().contains("does not declare keyed"),
        "{error}"
    );
}

#[test]
fn setting_a_key_under_a_scalar_undoes_at_the_parent() {
    let graph = flow_value!({"nodes": [(table_node())], "edges": []});
    let write = updates(vec![set(
        "t",
        flow_value!(["data", "node", "template", "rows", "type", "x"]),
        flow_value!(1i64),
    )]);
    let mut state = GraphState::new(graph.clone()).unwrap();
    let applied = state
        .apply(
            write.clone(),
            ApplyOptions {
                forward: true,
                backward: true,
            },
        )
        .unwrap();
    assert_eq!(applied.forward, write);
    assert_eq!(
        *state
            .graph
            .node_value("t", &["data", "node", "template", "rows", "type"])
            .unwrap(),
        flow_value!({"x": 1i64})
    );
    assert_eq!(
        applied.backward,
        vec![updates(vec![set(
            "t",
            flow_value!(["data", "node", "template", "rows", "type"]),
            flow_value!("table")
        )])]
    );
    let mut replayed = GraphState::new(graph.clone()).unwrap();
    let replay = replayed
        .replay(applied.forward, ReplayOptions { backward: true })
        .unwrap();
    assert_eq!(state.to_json(), replayed.to_json());
    assert_eq!(applied.backward, replay.backward);
    state
        .apply(
            applied.backward.into_iter().flatten().collect(),
            ApplyOptions::default(),
        )
        .unwrap();
    assert_eq!(state.to_value(), graph);
}

#[test]
fn promotion_in_a_stored_or_replaced_table_keeps_the_row_and_undo() {
    let graph = flow_value!({"nodes": [(table_node())], "edges": []});
    for setup in [
        None,
        Some(set("t", cell_path("r1"), FlowValue::Null)),
        Some(set(
            "t",
            rows_path(Some("r1")),
            flow_value!({"__id__": "r1", "__pos__": 1i64, "v": false}),
        )),
        Some(set(
            "t",
            rows_path(None),
            flow_value!([{"__id__": "r1", "__pos__": 1i64, "v": false}]),
        )),
    ] {
        let mut path = cell_path("r1");
        path.as_vec_mut().unwrap().push(flow_value!("x"));
        let write = updates(
            setup
                .into_iter()
                .chain([set("t", path, flow_value!(3i64))])
                .collect(),
        );
        let mut state = GraphState::new(graph.clone()).unwrap();
        let applied = state
            .stage(
                write.clone(),
                ApplyOptions {
                    forward: true,
                    backward: true,
                },
            )
            .unwrap();
        assert_eq!(applied.forward, write);
        let preview = state.staged_to_json().unwrap();
        assert!(state.keep());
        assert_eq!(preview, state.to_json());
        let rows = state
            .graph
            .node_value("t", &["data", "node", "template", "rows", "value"])
            .unwrap();
        let first = rows.as_array().unwrap()[0].as_object().unwrap();
        assert_eq!(first["v"], flow_value!({"x": 3i64}));
        assert_eq!(first["__id__"], flow_value!("r1"));
        let mut replayed = GraphState::new(graph.clone()).unwrap();
        let replay = replayed
            .replay(applied.forward, ReplayOptions { backward: true })
            .unwrap();
        assert_eq!(state.to_json(), replayed.to_json());
        assert_eq!(applied.backward, replay.backward);
        state
            .apply(
                applied.backward.into_iter().rev().flatten().collect(),
                ApplyOptions::default(),
            )
            .unwrap();
        assert_eq!(state.to_value(), graph);
    }
}

#[test]
fn descending_through_a_row_id_cannot_replace_the_key() {
    let graph = flow_value!({"nodes": [(table_node())], "edges": []});
    let mut state = GraphState::new(graph.clone()).unwrap();
    let path = flow_value!(["data","node","template","rows","value",{"key":"r1"},"__id__","x"]);
    let batch = updates(vec![
        set("t", cell_path("r2"), flow_value!(9i64)),
        set("t", path, flow_value!(3i64)),
    ]);
    let err = state
        .apply(batch.clone(), ApplyOptions::default())
        .unwrap_err();
    assert!(
        err.message.contains("cannot change a list item's key"),
        "{}",
        err.message
    );
    assert_eq!(state.to_value(), graph);
    assert!(state.replay(batch, ReplayOptions::default()).is_err());
    assert_eq!(state.to_value(), graph);
}

#[test]
fn promotion_only_applies_to_the_immediate_parent_of_a_set() {
    let graph = flow_value!({"nodes": [(table_node())], "edges": []});
    let mut state = GraphState::new(graph.clone()).unwrap();
    for update in [
        set("t", flow_value!(["missing", "x"]), flow_value!(1i64)),
        set(
            "t",
            flow_value!(["data", "node", "template", "rows", "type", "x", "y"]),
            flow_value!(1i64),
        ),
        set(
            "t",
            flow_value!(["data", "node", "template", "rows", "value", "x"]),
            flow_value!(1i64),
        ),
        delete(
            "t",
            flow_value!(["data", "node", "template", "rows", "type", "x"]),
        ),
    ] {
        let batch = updates(vec![update]);
        assert!(state.apply(batch.clone(), ApplyOptions::default()).is_err());
        assert!(state.replay(batch, ReplayOptions::default()).is_err());
        assert_eq!(state.to_value(), graph);
    }
}

#[test]
fn list_indexes_are_local_to_the_batch_and_logs_keep_item_keys() {
    let graph = flow_value!({"nodes": [(table_node())], "edges": []});
    let mut state = GraphState::new(graph.clone()).unwrap();
    let batch = updates(vec![
        delete("t", rows_path(Some("r1"))),
        set(
            "t",
            rows_path(Some("r4")),
            flow_value!({"__id__": "r4", "__pos__": 4i64}),
        ),
        delete("t", rows_path(Some("r2"))),
        set("t", cell_path("r3"), flow_value!("third")),
        set("t", cell_path("r4"), flow_value!("fourth")),
    ]);
    let options = ApplyOptions {
        forward: true,
        backward: true,
    };
    let report = state.stage(batch.clone(), options).unwrap();
    assert_eq!(report.forward, batch);
    let preview = state.staged_to_json().unwrap();
    assert!(state.drop_staged());
    assert_eq!(state.to_value(), graph);
    assert_eq!(state.apply(batch, options).unwrap(), report);
    assert_eq!(state.to_json(), preview);
    let rows = state
        .graph
        .node_value("t", &["data", "node", "template", "rows", "value"])
        .unwrap();
    assert_eq!(
        *rows,
        flow_value!([
            {"__id__":"r3","__pos__":3i64,"v":"third"},
            {"__id__":"r4","__pos__":4i64,"v":"fourth"}
        ])
    );
    let mut replay = GraphState::new(graph.clone()).unwrap();
    let replayed = replay
        .replay(report.forward, ReplayOptions { backward: true })
        .unwrap();
    assert_eq!(replay.to_json(), preview);
    assert_eq!(replayed.backward, report.backward);
    for undo in report.backward.into_iter().rev() {
        state.apply(undo, ApplyOptions::default()).unwrap();
    }
    assert!(crate::compare::graphs_equal(&graph, &state.to_value()));
}
