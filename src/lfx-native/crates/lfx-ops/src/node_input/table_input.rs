//! Table rows: their `__id__` and `__pos__` keys, which the engine owns.
//!
//! The editor and the server call these before they save a table, and to
//! read or export one.

use std::collections::VecDeque;
use std::collections::hash_map::RandomState;
use std::hash::{BuildHasher, Hash, Hasher};

use crate::json::FlowValue;
use crate::map::hash::{HashMap, HashSet};

use crate::compare::values_equal;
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

/// Give one table's rows ids and positions, in place ([`match_row_ids`],
/// [`fill_missing_positions`]). A table with a row that is not an object stays as is.
pub fn assign_row_ids(rows: &mut [FlowValue], previous: Option<&FlowValue>, renumber: Renumber) {
    if !rows.iter().all(FlowValue::is_object) {
        return;
    }
    match_row_ids(rows, previous);
    fill_missing_positions(&FLOW_MODEL.table_input, rows, renumber);
}

/// Hash a value in any key order, without copying it.
/// Example: `{"x":1,"y":2}` and `{"y":2,"x":1}` have the same hash.
/// With `row`, the row keys at the top level do not count.
fn content_hash(value: &FlowValue, state: &RandomState, row: bool) -> u64 {
    let mut hash = state.build_hasher();
    std::mem::discriminant(value).hash(&mut hash);
    match value {
        FlowValue::Null => {}
        FlowValue::Bool(value) => value.hash(&mut hash),
        FlowValue::String(value) => value.hash(&mut hash),
        FlowValue::Number(value) => value.hash(&mut hash),
        FlowValue::Array(values) => {
            values.len().hash(&mut hash);
            for value in values {
                content_hash(value, state, false).hash(&mut hash);
            }
        }
        FlowValue::Object(values) => {
            let mut sum = 0_u64;
            let mut count = 0_usize;
            for (key, value) in values {
                if row && is_row_key(key) {
                    continue;
                }
                let mut entry = state.build_hasher();
                key.hash(&mut entry);
                content_hash(value, state, false).hash(&mut entry);
                sum = sum.wrapping_add(entry.finish());
                count += 1;
            }
            count.hash(&mut hash);
            sum.hash(&mut hash);
        }
    }
    hash.finish()
}

fn row_contents_equal(left: &FlowValue, right: &FlowValue) -> bool {
    let (Some(left), Some(right)) = (left.as_object(), right.as_object()) else {
        return values_equal(left, right);
    };
    let visible = |map: &crate::json::FlowObj| map.keys().filter(|key| !is_row_key(key)).count();
    visible(left) == visible(right)
        && left.iter().all(|(key, value)| {
            is_row_key(key)
                || right
                    .get(key)
                    .is_some_and(|right| values_equal(value, right))
        })
}

/// The rows of a table's previous version that a row may take its id from.
struct PreviousRows<'p> {
    /// The rows with an id not used at the start, by content hash.
    by_content: HashMap<u64, VecDeque<&'p FlowValue>>,
    state: RandomState,
}

impl<'p> PreviousRows<'p> {
    fn new(previous: Option<&'p FlowValue>, used: &HashSet<String>) -> Self {
        let id_key = row_id_key();
        let state = RandomState::new();
        let mut by_content: HashMap<u64, VecDeque<&FlowValue>> = HashMap::default();
        for row in previous.and_then(FlowValue::as_array).into_iter().flatten() {
            if row.is_object()
                && row
                    .non_empty_str(id_key)
                    .is_some_and(|id| !used.contains(id))
            {
                let hash = content_hash(row, &state, true);
                by_content.entry(hash).or_default().push_back(row);
            }
        }
        Self { by_content, state }
    }

    /// Take the first previous row equal to `row` whose id is not in `used`.
    fn take_match(&mut self, row: &FlowValue, used: &HashSet<String>) -> Option<&'p FlowValue> {
        if self.by_content.is_empty() {
            return None;
        }
        let bucket = self
            .by_content
            .get_mut(&content_hash(row, &self.state, true))?;
        take_matching_row(bucket, row, used)
    }
}

/// Remove and return the first row of `bucket` that equals `row`.
/// It also drops rows whose id is in `used`. A hash collision gives no match.
fn take_matching_row<'a>(
    bucket: &mut VecDeque<&'a FlowValue>,
    row: &FlowValue,
    used: &HashSet<String>,
) -> Option<&'a FlowValue> {
    let mut item_index = 0;
    while item_index < bucket.len() {
        if used.contains(
            bucket[item_index]
                .non_empty_str(row_id_key())
                .unwrap_or_default(),
        ) {
            bucket.remove(item_index);
        } else if row_contents_equal(bucket[item_index], row) {
            return bucket.remove(item_index);
        } else {
            item_index += 1;
        }
    }
    None
}

/// Give `row` the id of `previous`, the row it equals, and its position if
/// `row` has none. Returns the id.
fn take_previous_id(row: &mut FlowValue, previous: &FlowValue) -> String {
    let position_key = row_position_key();
    if !row.get(position_key).is_some_and(is_row_position)
        && let Some(position) = previous
            .get(position_key)
            .filter(|position| is_row_position(position))
        && let Some(row) = row.as_object_mut()
    {
        row.insert(position_key.to_owned(), position.clone());
    }
    previous
        .non_empty_str(row_id_key())
        .unwrap_or_default()
        .to_owned()
}

/// Give each row without a unique `__id__` one, in place.
///
/// A row equal to an unmatched row of `previous` takes its id, and its position
/// if the row has none. Other rows get a new random id.
pub fn match_row_ids(rows: &mut [FlowValue], previous: Option<&FlowValue>) {
    let id_key = row_id_key();
    let mut used: HashSet<String> = HashSet::default();
    let mut need_id = Vec::new();
    for (index, row) in rows.iter().enumerate() {
        match row.non_empty_str(id_key) {
            Some(id) if !used.contains(id) => {
                used.insert(id.to_owned());
            }
            _ => need_id.push(index),
        }
    }
    if need_id.is_empty() {
        return;
    }
    let mut previous_rows = PreviousRows::new(previous, &used);
    for index in need_id {
        let row = &mut rows[index];
        let id = match previous_rows.take_match(row, &used) {
            Some(previous) => take_previous_id(row, previous),
            None => unused_id(&used, new_table_row_id),
        };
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
            && values_equal(previous_value, value)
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
    fn row_matching_uses_exact_content_in_any_key_order() {
        let previous = flow_value!([
            {"__id__":"first", "__pos__":1, "v":{"x":1,"y":2}},
            {"__id__":"second", "__pos__":2, "v":{"x":1.0,"y":2}},
            {"__id__":"large", "__pos__":3, "v":9_007_199_254_740_993_u64},
            {"__id__":"nan", "__pos__":4, "v":f64::NAN}
        ]);
        let mut rows = vec![
            flow_value!({"v":{"y":2,"x":1}}),
            flow_value!({"v":{"y":2,"x":1.0}}),
            flow_value!({"v":9_007_199_254_740_993_u64}),
            flow_value!({"v":f64::NAN}),
            flow_value!({"v":9_007_199_254_740_992_u64}),
        ];
        match_row_ids(&mut rows, Some(&previous));
        for (row, id) in rows.iter().zip(["first", "second", "large", "nan"]) {
            assert_eq!(row["__id__"].as_str(), Some(id));
        }
        assert!(
            !["first", "second", "large", "nan"].contains(&rows[4]["__id__"].as_str().unwrap())
        );
        assert_eq!(rows[0]["__pos__"], flow_value!(1));
        assert_eq!(rows[1]["__pos__"], flow_value!(2));
    }

    #[test]
    fn row_matching_reserves_existing_ids_and_keeps_nested_metadata() {
        let previous = flow_value!([
            {"__id__":"reserved", "__pos__":1, "v":{"__id__":"nested-a"}},
            {"__id__":"other", "__pos__":2, "v":{"__id__":"nested-a"}},
            {"__id__":"different", "__pos__":3, "v":{"__id__":"nested-b"}}
        ]);
        let mut rows = vec![
            flow_value!({"__id__":"reserved", "v":0}),
            flow_value!({"v":{"__id__":"nested-a"}}),
            flow_value!({"v":{"__id__":"nested-b"},"__pos__":9}),
        ];
        match_row_ids(&mut rows, Some(&previous));
        assert_eq!(rows[1]["__id__"], flow_value!("other"));
        assert_eq!(rows[2]["__id__"], flow_value!("different"));
        assert_eq!(rows[2]["__pos__"], flow_value!(9));
    }

    #[test]
    fn fingerprint_collisions_still_require_equal_content() {
        let different = flow_value!({"__id__":"wrong", "v":1});
        let equal = flow_value!({"__id__":"right", "v":2});
        let mut bucket = VecDeque::from([&different, &equal]);
        let row = flow_value!({"v":2});
        assert_eq!(
            take_matching_row(&mut bucket, &row, &HashSet::default()),
            Some(&equal)
        );
        assert_eq!(bucket, VecDeque::from([&different]));
    }

    #[test]
    fn equal_rows_claim_each_previous_id_only_once() {
        let previous = FlowValue::Array(
            (0..2000)
                .map(|i| flow_value!({"__id__":i.to_string(),"__pos__":i,"v":1}))
                .collect(),
        );
        let mut rows = vec![flow_value!({"v":1}); 2000];
        match_row_ids(&mut rows, Some(&previous));
        for (i, row) in rows.iter().enumerate() {
            assert_eq!(row["__id__"], flow_value!(i.to_string()));
        }
    }
}
