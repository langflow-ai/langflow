//! Table rows: their `__id__` and `__pos__` keys, which the engine owns.
//!
//! The editor and the server call these before they save a table, and to
//! read or export one.

use crate::json::FlowValue;
use crate::map::hash::{HashMap, HashSet};

use crate::flow::id::{new_table_row_id, unused_id};
use crate::flow::list::{Position, Renumber, fill_missing_positions, is_row_position, item_order};
use crate::flow::model::EntryExt;
use crate::flow::model::{FLOW_MODEL, field_value_path};

fn row_id_key() -> &'static str {
    &FLOW_MODEL.table_input_keys.id
}

fn row_position_key() -> &'static str {
    &FLOW_MODEL.table_input_keys.position
}

fn is_row_key(key: &str) -> bool {
    key == row_id_key() || key == row_position_key()
}

/// A row without `__id__` and `__pos__`. A value that is not an object stays as is.
fn without_row_keys(row: &FlowValue) -> FlowValue {
    match row {
        FlowValue::Object(map) => FlowValue::Object(
            map.iter()
                .filter(|(key, _)| !is_row_key(key))
                .map(|(key, value)| (key.clone(), value.clone()))
                .collect(),
        ),
        other => other.clone(),
    }
}

/// Table rows in order, without `__id__` and `__pos__`. A value that is not a list stays as is.
#[must_use]
pub fn strip_row_keys(rows: &FlowValue) -> FlowValue {
    match rows {
        FlowValue::Array(rows) => FlowValue::Array(
            ordered_rows(rows)
                .into_iter()
                .map(without_row_keys)
                .collect(),
        ),
        other => other.clone(),
    }
}

/// The names of a node's template fields whose value is a table list.
#[must_use]
pub fn table_fields(node: &FlowValue) -> Vec<String> {
    let Some(template) = node.template() else {
        return Vec::new();
    };
    template
        .iter()
        .filter(|(name, field)| {
            field.get("value").is_some_and(FlowValue::is_array)
                && FLOW_MODEL.is_table_input_at(node, &field_value_path(name))
        })
        .map(|(name, _)| name.to_string())
        .collect()
}

fn table_value_mut<'n>(node: &'n mut FlowValue, field: &str) -> Option<&'n mut Vec<FlowValue>> {
    node.get_mut("data")?
        .get_mut("node")?
        .get_mut("template")?
        .get_mut(field)?
        .get_mut("value")?
        .as_vec_mut()
}

/// Order the rows of every table value of a node and strip `__id__` and `__pos__`, in place.
pub fn strip_node_table_row_keys(node: &mut FlowValue) {
    for field in table_fields(node) {
        if let Some(rows) = table_value_mut(node, &field) {
            let stripped = strip_row_keys(&FlowValue::Array(std::mem::take(rows)));
            if let FlowValue::Array(stripped) = stripped {
                *rows = stripped;
            }
        }
    }
}

/// Order and strip the table values of every node of a flow, in place.
pub fn strip_flow_table_row_keys(flow: &mut FlowValue) {
    for node in flow
        .get_mut("nodes")
        .and_then(FlowValue::as_array_mut)
        .into_iter()
        .flatten()
    {
        strip_node_table_row_keys(node);
    }
}

/// Whether each row is an object with a unique `__id__` and a numeric `__pos__`.
#[must_use]
pub fn has_table_row_ids(rows: &[FlowValue]) -> bool {
    let mut seen = HashSet::default();
    rows.iter().all(|row| {
        row.non_empty_str(row_id_key())
            .is_some_and(|id| seen.insert(id))
            && row.get(row_position_key()).is_some_and(is_row_position)
    })
}

/// Give one table's rows ids and positions, in place ([`assign_missing_row_ids`],
/// [`fill_missing_positions`]). A table with a row that is not an object stays as is.
pub fn assign_row_ids(rows: &mut [FlowValue], previous: Option<&FlowValue>, renumber: Renumber) {
    if !rows.iter().all(FlowValue::is_object) {
        return;
    }
    assign_missing_row_ids(rows, previous);
    fill_missing_positions(&FLOW_MODEL.table_input, rows, renumber);
}

/// Give each row without a unique `__id__` one, in place.
///
/// The previous table's ids are reserved when generating new ids.
pub(crate) fn assign_missing_row_ids(rows: &mut [FlowValue], previous: Option<&FlowValue>) {
    let id_key = row_id_key();
    let mut used: HashSet<String> = HashSet::default();
    let mut need_id = Vec::new();
    for (index, row) in rows.iter().enumerate() {
        match row.non_empty_str(id_key) {
            Some(id) if used.insert(id.to_owned()) => {}
            _ => need_id.push(index),
        }
    }
    if need_id.is_empty() {
        return;
    }
    used.extend(
        previous
            .and_then(FlowValue::as_array)
            .into_iter()
            .flatten()
            .filter_map(|row| row.non_empty_str(id_key).map(str::to_owned)),
    );
    for index in need_id {
        let row = &mut rows[index];
        let id = unused_id(&used, new_table_row_id);
        used.insert(id.clone());
        if let Some(row) = row.as_object_mut() {
            row.insert(id_key.to_owned(), FlowValue::from(id));
        }
    }
}

/// Give each table of a new node row ids and positions, in place.
pub fn assign_table_row_ids(node: &mut FlowValue, renumber: Renumber) {
    for field in table_fields(node) {
        if let Some(rows) = table_value_mut(node, &field) {
            assign_row_ids(rows, None, renumber);
        }
    }
}

/// Give row ids and positions to the tables of `node` that differ from `previous`, in place.
///
/// A table equal to the stored one stays as is, so opening a flow does not rewrite it.
pub fn assign_changed_node_table_row_ids(
    node: &mut FlowValue,
    previous: Option<&FlowValue>,
    renumber: Renumber,
) {
    let stored: HashMap<String, &FlowValue> = previous
        .map(|previous| {
            table_fields(previous)
                .into_iter()
                .filter_map(|field| Some((field.clone(), previous.field_value(&field)?)))
                .collect()
        })
        .unwrap_or_default();
    for field in table_fields(node) {
        let previous_value = stored.get(&field).copied();
        if let (Some(previous_value), Some(value)) = (previous_value, node.field_value(&field))
            && previous_value == value
        {
            continue;
        }
        if let Some(rows) = table_value_mut(node, &field) {
            assign_row_ids(rows, previous_value, renumber);
        }
    }
}

/// Give row ids and positions to the tables of `target` that differ from `base`, in place.
pub fn assign_changed_table_row_ids(base: &FlowValue, target: &mut FlowValue, renumber: Renumber) {
    let mut stored: HashMap<&str, &FlowValue> = HashMap::default();
    for node in base
        .get("nodes")
        .and_then(FlowValue::as_array)
        .into_iter()
        .flatten()
    {
        if let Some(id) = node.get("id").and_then(FlowValue::as_str) {
            stored.entry(id).or_insert(node);
        }
    }
    for node in target
        .get_mut("nodes")
        .and_then(FlowValue::as_array_mut)
        .into_iter()
        .flatten()
    {
        if !node.is_object() {
            continue;
        }
        let previous = node
            .get("id")
            .and_then(FlowValue::as_str)
            .and_then(|id| stored.get(id))
            .copied();
        assign_changed_node_table_row_ids(node, previous, renumber);
    }
}

/// Append `new_rows`, each with a new `__id__` and the next whole `__pos__`.
/// Example: after positions 1 and 2.5, a new row gets 3.
pub fn append_table_rows(rows: &mut Vec<FlowValue>, new_rows: &[FlowValue]) {
    if !has_table_row_ids(rows) {
        assign_row_ids(rows, None, Renumber::WhenNoRoom);
    }
    let id_key = row_id_key();
    let position_key = row_position_key();
    let mut used: HashSet<String> = rows
        .iter()
        .filter_map(|row| row.non_empty_str(id_key).map(str::to_owned))
        .collect();
    let mut last = rows
        .iter()
        .filter_map(|row| {
            row.get(position_key)
                .and_then(|value| Position::try_from(value).ok())
        })
        .map(|position| position.value)
        .fold(0.0, f64::max);
    for row in new_rows {
        let mut fresh = without_row_keys(row);
        let id = unused_id(&used, new_table_row_id);
        used.insert(id.clone());
        last = last.floor() + 1.0;
        if let Some(fresh) = fresh.as_object_mut() {
            fresh.insert(id_key.to_owned(), FlowValue::from(id));
            fresh.insert(position_key.to_owned(), Position::integer(last).to_value());
        }
        rows.push(fresh);
    }
}

/// A table's rows in order: by `(__pos__, __id__)`, or as stored for a legacy table without them.
///
/// Positions compare as doubles, and ids by their bytes.
#[must_use]
pub fn ordered_rows(rows: &[FlowValue]) -> Vec<&FlowValue> {
    row_order(rows)
        .into_iter()
        .map(|item_index| &rows[item_index])
        .collect()
}

/// The array indexes of a table's rows, in the order [`ordered_rows`] gives.
pub(crate) fn row_order(rows: &[FlowValue]) -> Vec<usize> {
    item_order(&FLOW_MODEL.table_input, rows)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::flow_value;

    #[test]
    fn assigning_row_ids_preserves_field_order_and_uses_explicit_ids() {
        let previous = flow_value!([{"__id__": "old", "__pos__": 9i64, "x": 1i64, "y": 2i64}]);
        let mut rows = [
            flow_value!({"x": 1i64, "y": 2i64}),
            flow_value!({"y": 2i64, "x": 1i64}),
            flow_value!({"__id__": "kept", "__pos__": 3i64}),
        ];

        assign_row_ids(&mut rows, Some(&previous), Renumber::Never);

        assert!(has_table_row_ids(&rows));
        assert_ne!(rows[0]["__id__"], previous[0]["__id__"]);
        assert_ne!(rows[1]["__id__"], previous[0]["__id__"]);
        assert_eq!(rows[0]["__pos__"], flow_value!(1i64));
        assert_eq!(rows[1]["__pos__"], flow_value!(2i64));
        assert_eq!(
            without_row_keys(&rows[1]),
            flow_value!({"y": 2i64, "x": 1i64})
        );
        assert_eq!(rows[2], flow_value!({"__id__": "kept", "__pos__": 3i64}));
    }
}
