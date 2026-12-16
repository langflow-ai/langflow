//! `backward_cases.json` and `editor_cases.json`: what only the editor's engine had.

use lfx_ops::compare::graphs_equal;
use lfx_ops::flow::list::Renumber;
use lfx_ops::flow_value;
use lfx_ops::json::{FlowObject, FlowValue};
use lfx_ops::node_input::table_input::{
    append_table_rows, assign_changed_table_row_ids, assign_row_ids,
};
use lfx_ops::restore::{edge_fixes, fixes_for_edges};
use lfx_ops::{ApplyOptions, GraphState, Operation, ReplayOptions};
use libtest_mimic::{Failed, Trial};

use crate::support::{assert_json_matches, cases, compact, load, section_cases};

/// Compare backward operations without the order of what they list: the ids a
/// delete names, and the nodes or edges an add lists, are sets keyed by id.
pub fn unordered(operations: &FlowValue) -> FlowValue {
    let mut operations = operations.clone();
    for operation in operations
        .as_array_mut()
        .into_iter()
        .flatten()
        .flat_map(|list| list.as_array_mut().into_iter().flatten())
        .filter_map(FlowValue::as_object_mut)
    {
        let key = match operation.get("type").and_then(FlowValue::as_str) {
            Some("delete_nodes" | "delete_edges") => "ids",
            Some("add_nodes") => "nodes",
            Some("add_edges") => "edges",
            _ => continue,
        };
        if let Some(items) = operation.get_mut(key).and_then(FlowValue::as_array_mut) {
            items.sort_by_key(|item| {
                item.as_str()
                    .or_else(|| item.as_object()?.get("id")?.as_str())
                    .map(str::to_owned)
            });
        }
    }
    operations
}

fn backward_case(case: &FlowObject) -> Result<(), Failed> {
    let base = &case["base"];
    let mut state = GraphState::new(base.clone()).map_err(|error| error.to_string())?;
    let operations = Operation::list_from_value(case["operations"].clone())
        .map_err(|error| error.to_string())?;
    let options = ApplyOptions {
        backward: true,
        ..ApplyOptions::default()
    };
    let applied = state
        .apply(operations, options)
        .map_err(|error| format!("refused: {error}"))?;
    let backward: FlowValue = applied
        .backward
        .iter()
        .map(|list| FlowValue::Array(list.iter().map(Operation::to_value).collect()))
        .collect();
    assert_json_matches(
        "backward operations",
        &unordered(&backward),
        &unordered(&case["backward"]),
    )?;
    for list in applied.backward.into_iter().rev() {
        state
            .replay(list, ReplayOptions::default())
            .map_err(|error| format!("a backward operation is refused: {error}"))?;
    }
    let restored = state.to_value();
    if graphs_equal(&restored, base) {
        return Ok(());
    }
    Err(format!(
        "backward operations do not restore the base: {}",
        compact(&restored)
    )
    .into())
}

/// A user's undo: the backward operation lists, last first, in one batch that is
/// applied under every rule.
fn undo_case(case: &FlowObject) -> Result<(), Failed> {
    let base = &case["base"];
    let mut state = GraphState::new(base.clone()).map_err(|error| error.to_string())?;
    let operations = Operation::list_from_value(case["operations"].clone())
        .map_err(|error| error.to_string())?;
    let options = ApplyOptions {
        backward: true,
        ..ApplyOptions::default()
    };
    let applied = state
        .apply(operations, options)
        .map_err(|error| format!("refused: {error}"))?;
    let undo: Vec<Operation> = applied.backward.into_iter().rev().flatten().collect();
    let shown = FlowValue::Array(undo.iter().map(Operation::to_value).collect());
    assert_json_matches(
        "undo",
        &unordered(&flow_value!([shown])),
        &unordered(&flow_value!([(&case["undo"])])),
    )?;
    state
        .apply(undo, ApplyOptions::default())
        .map_err(|error| format!("the undo is refused: {error}"))?;
    let restored = state.to_value();
    if graphs_equal(&restored, base) {
        return Ok(());
    }
    Err(format!("the undo does not restore the base: {}", compact(&restored)).into())
}

fn rows(case: &FlowObject, key: &str) -> Vec<FlowValue> {
    case.get(key)
        .and_then(FlowValue::as_array)
        .map(<[_]>::to_vec)
        .unwrap_or_default()
}

fn assign(case: &FlowObject) -> Result<(), Failed> {
    let mut assigned = rows(case, "rows");
    assign_row_ids(&mut assigned, case.get("previous"), Renumber::WhenNoRoom);
    assert_json_matches("rows", &FlowValue::Array(assigned), &case["expected"])
}

fn append(case: &FlowObject) -> Result<(), Failed> {
    let mut appended = rows(case, "rows");
    append_table_rows(&mut appended, &rows(case, "new_rows"));
    assert_json_matches("rows", &FlowValue::Array(appended), &case["expected"])
}

fn assign_nodes(case: &FlowObject) -> Result<(), Failed> {
    let mut target = flow_value!({"nodes": (&case["nodes"])});
    assign_changed_table_row_ids(
        &flow_value!({"nodes": (&case["previous"])}),
        &mut target,
        Renumber::WhenNoRoom,
    );
    assert_json_matches(
        "nodes",
        &target.as_object().unwrap()["nodes"],
        &case["expected"],
    )
}

fn fixes(case: &FlowObject) -> Result<(), Failed> {
    let fixes =
        edge_fixes(&rows(case, "read"), &rows(case, "shown")).map_err(|error| error.to_string())?;
    let fixes = FlowValue::Array(fixes.iter().map(Operation::to_value).collect());
    assert_json_matches("fixes", &fixes, &case["fixes"])
}

fn for_edges(case: &FlowObject) -> Result<(), Failed> {
    let all =
        Operation::list_from_value(case["fixes"].clone()).map_err(|error| error.to_string())?;
    let ids: Vec<_> = rows(case, "edge_ids")
        .iter()
        .filter_map(|id| id.as_str().map(Into::into))
        .collect();
    let kept = FlowValue::Array(
        fixes_for_edges(&all, &ids)
            .iter()
            .map(Operation::to_value)
            .collect(),
    );
    assert_json_matches("fixes", &kept, &case["expected"])
}

type Check = fn(&FlowObject) -> Result<(), Failed>;

/// Every backward case, undo case and editor case.
pub fn trials() -> Vec<Trial> {
    let backward = load("backward_cases.json");
    let mut trials: Vec<Trial> = cases(&backward)
        .into_iter()
        .map(|(name, case)| {
            Trial::test(format!("backward_cases::{name}"), move || {
                backward_case(&case)
            })
        })
        .collect();
    for (name, case) in section_cases(&backward, "undo") {
        trials.push(Trial::test(
            format!("backward_cases::undo::{name}"),
            move || undo_case(&case),
        ));
    }
    let document = load("editor_cases.json");
    let sections: [(&str, Check); 5] = [
        ("assign", assign),
        ("append", append),
        ("assign_nodes", assign_nodes),
        ("edge_fixes", fixes),
        ("fixes_for_edges", for_edges),
    ];
    for (section, check) in sections {
        for (name, case) in section_cases(&document, section) {
            trials.push(Trial::test(
                format!("editor_cases::{section}::{name}"),
                move || check(&case),
            ));
        }
    }
    trials
}
