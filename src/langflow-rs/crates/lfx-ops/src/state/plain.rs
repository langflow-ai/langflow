//! [`GraphPlain`]: a flow graph read once, for many checks.
//!
//! A save validates, repairs, compares, diffs and hashes a graph. A plain
//! graph reads the Python dict once, so each call does only its own work.
//! It remembers the checks it passed, and the graph cannot change.
//!
//! `repair` and `ops_diff` are in `ops::repair` and `ops::diff`, beside the
//! functions they call.

use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex, PoisonError};

use crate::json::FlowValue;

use crate::compare;
use crate::validate::{Violation, find_graph_violations, validate_flow_data};
use crate::violation::error::Result;

/// A parsed flow graph that no rule has been checked on yet.
#[derive(Debug)]
pub struct GraphPlain {
    flow: FlowValue,
    /// The graph has no violation of its own.
    clean: AtomicBool,
    /// A lifetime token for this immutable value and its checked copies.
    identity: Arc<()>,
    /// The token of the base that every rule passed against, not its graph.
    /// Holding the token prevents address reuse.
    clean_against: Mutex<Option<Arc<()>>>,
}

impl GraphPlain {
    /// Keep a graph as it is, without checking it.
    #[must_use]
    pub fn new(flow: FlowValue) -> Self {
        Self {
            flow,
            clean: AtomicBool::new(false),
            identity: Arc::new(()),
            clean_against: Mutex::new(None),
        }
    }

    /// A copy of this graph that passed every check, against `base` too. It
    /// shares this graph's `identity`, because base checks read only the value.
    pub(crate) fn checked_copy(&self, base: Option<&Self>) -> Self {
        Self::checked(self.flow.clone(), Arc::clone(&self.identity), base)
    }

    /// A new graph that passed every check, against `base` too.
    pub(crate) fn checked_new(flow: FlowValue, base: Option<&Self>) -> Self {
        Self::checked(flow, Arc::new(()), base)
    }

    fn checked(flow: FlowValue, identity: Arc<()>, base: Option<&Self>) -> Self {
        Self {
            flow,
            clean: AtomicBool::new(true),
            identity,
            clean_against: Mutex::new(base.map(|base| Arc::clone(&base.identity))),
        }
    }

    /// The graph.
    #[must_use]
    pub fn as_value(&self) -> &FlowValue {
        &self.flow
    }

    /// The graph, without copying it.
    #[must_use]
    pub fn into_value(self) -> FlowValue {
        self.flow
    }

    fn passed(&self) -> bool {
        self.clean.load(Ordering::Relaxed)
    }

    /// Whether a full check against this exact `base` passed. Only then does
    /// repair return the graph unchanged.
    pub(crate) fn passed_against(&self, base: Option<&Self>) -> bool {
        let Some(base) = base else {
            return self.passed();
        };
        self.clean_against
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .as_ref()
            .is_some_and(|identity| Arc::ptr_eq(identity, &base.identity))
    }

    fn pass_against(&self, base: &Self) {
        *self
            .clean_against
            .lock()
            .unwrap_or_else(PoisonError::into_inner) = Some(Arc::clone(&base.identity));
    }

    /// Fail with the graph's violations, unless the check passed before.
    pub(crate) fn require(&self, context: &str) -> Result<()> {
        if !self.passed() {
            validate_flow_data(&self.flow, context, None)?;
            self.clean.store(true, Ordering::Relaxed);
        }
        Ok(())
    }

    /// Every rule the graph breaks, also against `base` when given.
    ///
    /// # Errors
    ///
    /// What [`find_graph_violations`] fails with.
    pub fn violations(&self, base: Option<&Self>) -> Result<Vec<Violation>> {
        if self.passed_against(base) {
            return Ok(Vec::new());
        }
        let violations = find_graph_violations(&self.flow, base.map(Self::as_value))?;
        // The rules against a base include the rules of the graph alone.
        if violations.is_empty() {
            self.clean.store(true, Ordering::Relaxed);
            if let Some(base) = base {
                self.pass_against(base);
            }
        }
        Ok(violations)
    }

    /// The SHA-256 hex digest of the graph's canonical form.
    #[must_use]
    pub fn graph_hash(&self) -> String {
        compare::graph_hash(&self.flow)
    }

    /// Whether two graphs are the same graph.
    #[must_use]
    pub fn equals(&self, other: &Self) -> bool {
        compare::graphs_equal(&self.flow, &other.flow)
    }
}

#[cfg(test)]
mod tests {
    use crate::flow_value;

    use super::*;
    use crate::json::pointer::{PathPart, resolve, resolve_mut};
    use crate::op::diff::derive_flow_operations;
    use crate::op::repair::repair_flow_data;

    /// A graph of one node, with `value` in its one field.
    fn graph(value: &FlowValue) -> FlowValue {
        let template = flow_value!({"t": {"value": value, "type": "str"}});
        flow_value!({"nodes": [{"id": "a", "data": {"node": {"template": template}}}], "edges": []})
    }

    #[test]
    fn calls_answer_as_the_functions_on_the_graph_do() {
        let (base, target) = (graph(&flow_value!("x")), graph(&flow_value!("y")));
        let (plain_base, plain_target) = (
            GraphPlain::new(base.clone()),
            GraphPlain::new(target.clone()),
        );
        assert_eq!(
            plain_base.ops_diff(&plain_target).unwrap(),
            derive_flow_operations(base.clone(), &target).unwrap()
        );
        assert!(!plain_base.equals(&plain_target));
        assert!(plain_base.equals(&GraphPlain::new(base.clone())));
        assert_eq!(plain_target.graph_hash(), compare::graph_hash(&target));
    }

    #[test]
    fn a_check_that_passed_is_not_run_again() {
        let plain = GraphPlain::new(graph(&flow_value!(1i64)));
        assert!(!plain.passed());
        assert_eq!(plain.violations(None).unwrap(), []);
        assert!(plain.passed());
    }

    #[test]
    fn a_graph_that_breaks_a_rule_stays_unchecked() {
        let broken = GraphPlain::new(flow_value!({"nodes": [{"data": {}}], "edges": []}));
        assert_ne!(broken.violations(None).unwrap(), []);
        assert!(!broken.passed());
        let (repaired, fixes) = broken.repair(None).unwrap();
        assert_ne!(fixes, []);
        assert!(repaired.passed());
    }

    fn legacy_table() -> FlowValue {
        flow_value!({"nodes":[{"id":"n","data":{"node":{"template":{"t":{
            "type":"table", "_input_type":"TableInput", "value":[{"v":1i64}]
        }}}}}],"edges":[]})
    }

    fn table_field_path() -> [PathPart; 6] {
        [
            "nodes".into(),
            0.into(),
            "data".into(),
            "node".into(),
            "template".into(),
            "t".into(),
        ]
    }

    fn first_row_path() -> Vec<PathPart> {
        let mut path = table_field_path().to_vec();
        path.extend(["value".into(), 0.into()]);
        path
    }

    fn nodes(plain: &GraphPlain) -> &FlowValue {
        &plain.as_value().as_object().unwrap()["nodes"]
    }

    fn reserved_columns() -> FlowValue {
        let mut value = legacy_table();
        let field = resolve_mut(&mut value, &table_field_path())
            .unwrap()
            .as_object_mut()
            .unwrap();
        field.insert(
            "value".into(),
            flow_value!([{"__id__":"row", "__pos__":1i64, "v":1i64}]),
        );
        field.insert(
            "table_schema".into(),
            flow_value!([{"name":"__pos__"}, {"name":"__id__"}]),
        );
        value
    }

    #[test]
    fn full_validation_against_the_same_base_makes_repair_a_shared_copy() {
        let base = GraphPlain::new(graph(&flow_value!(0i64)));
        let target = GraphPlain::new(graph(&flow_value!(1i64)));
        assert_eq!(target.violations(Some(&base)).unwrap(), []);
        assert!(target.passed_against(Some(&base)));
        let (repaired, fixes) = target.repair(Some(&base)).unwrap();
        assert_eq!(fixes, []);
        assert!(std::ptr::eq(nodes(&target), nodes(&repaired),));
        assert_eq!(target.violations(Some(&base)).unwrap(), []);
    }

    #[test]
    fn a_different_base_still_checks_and_repairs_new_table_rows() {
        let value = legacy_table();
        let unchanged = GraphPlain::new(value.clone());
        let added = GraphPlain::new(flow_value!({"nodes":[], "edges":[]}));
        let target = GraphPlain::new(value);
        assert_eq!(target.violations(Some(&unchanged)).unwrap(), []);
        assert_ne!(target.violations(Some(&added)).unwrap(), []);
        assert!(!target.passed_against(Some(&added)));
        let (repaired, fixes) = target.repair(Some(&added)).unwrap();
        assert_eq!(fixes.len(), 2);
        let mut row_id = first_row_path();
        row_id.push("__id__".into());
        assert!(
            resolve(repaired.as_value(), &row_id)
                .and_then(FlowValue::as_str)
                .is_some()
        );
        // Repair neither changes the original nor invalidates its proof for the other base.
        assert!(resolve(target.as_value(), &row_id).is_none());
        assert!(target.passed_against(Some(&unchanged)));
    }

    #[test]
    fn a_standalone_check_does_not_authorize_a_base_specific_repair() {
        let target = GraphPlain::new(legacy_table());
        let added = GraphPlain::new(flow_value!({"nodes":[], "edges":[]}));
        assert_eq!(target.violations(None).unwrap(), []);
        assert!(!target.passed_against(Some(&added)));
        assert_eq!(target.repair(Some(&added)).unwrap().1.len(), 2);
    }

    #[test]
    fn an_invalid_graph_never_gets_a_base_success_token() {
        let base = GraphPlain::new(flow_value!({"nodes":[], "edges":[]}));
        let target = GraphPlain::new(flow_value!({"nodes":[{"data":{}}], "edges":[]}));
        assert_ne!(target.violations(Some(&base)).unwrap(), []);
        assert!(!target.passed_against(Some(&base)));
        assert_ne!(target.repair(Some(&base)).unwrap().1, []);
        assert!(!target.passed_against(Some(&base)));
    }

    #[test]
    fn cached_validation_keeps_manual_error_order_for_another_base() {
        let value = reserved_columns();
        let same = GraphPlain::new(value.clone());
        let added = GraphPlain::new(flow_value!({"nodes":[], "edges":[]}));
        let target = GraphPlain::new(value);
        assert_eq!(target.violations(Some(&same)).unwrap(), []);
        let expected = repair_flow_data(target.as_value(), Some(added.as_value())).unwrap_err();
        let actual = target.repair(Some(&added)).unwrap_err();
        assert_eq!(actual, expected);
        assert_eq!(actual.violations.len(), 2);
    }

    #[test]
    fn base_tokens_do_not_retain_graphs_or_alias_later_bases() {
        let target = GraphPlain::new(legacy_table());
        let base = Arc::new(GraphPlain::new(legacy_table()));
        let weak_graph = Arc::downgrade(&base);
        let weak_token = Arc::downgrade(&base.identity);
        assert_eq!(target.violations(Some(&base)).unwrap(), []);
        drop(base);
        assert!(weak_graph.upgrade().is_none());
        // The cached token keeps its allocation alive after its graph is gone.
        let old_token = weak_token.upgrade().unwrap();
        let new_base = GraphPlain::new(flow_value!({"nodes":[], "edges":[]}));
        assert!(!Arc::ptr_eq(&old_token, &new_base.identity));
        drop(old_token);
        assert!(!target.passed_against(Some(&new_base)));
        assert_eq!(target.repair(Some(&new_base)).unwrap().1.len(), 2);
        let replacement = GraphPlain::new(legacy_table());
        assert_eq!(target.violations(Some(&replacement)).unwrap(), []);
        // One replacement drops the prior token. The cache cannot grow with old bases.
        assert!(weak_token.upgrade().is_none());
    }

    #[test]
    fn concurrent_base_checks_cannot_authorize_a_different_base() {
        let target = GraphPlain::new(reserved_columns());
        let a = GraphPlain::new(reserved_columns());
        let mut changed_view = reserved_columns();
        changed_view
            .as_object_mut()
            .unwrap()
            .insert("zoom".into(), flow_value!(2i64));
        let c = GraphPlain::new(changed_view);
        let invalid = GraphPlain::new(flow_value!({"nodes":[], "edges":[]}));
        let barrier = std::sync::Barrier::new(3);
        std::thread::scope(|scope| {
            for base in [&a, &c] {
                let target = &target;
                let barrier = &barrier;
                scope.spawn(move || {
                    barrier.wait();
                    for _ in 0..100 {
                        assert_eq!(target.violations(Some(base)).unwrap(), []);
                        assert_eq!(target.repair(Some(base)).unwrap().1, []);
                    }
                });
            }
            scope.spawn(|| {
                barrier.wait();
                for _ in 0..100 {
                    assert_ne!(target.violations(Some(&invalid)).unwrap(), []);
                    assert_eq!(
                        target.repair(Some(&invalid)).unwrap_err().violations.len(),
                        2
                    );
                }
            });
        });
        assert!(!target.passed_against(Some(&invalid)));
    }

    #[test]
    fn a_returned_clean_graph_keeps_its_base_proof_without_retaining_the_base_graph() {
        let target = GraphPlain::new(reserved_columns());
        let base = Arc::new(GraphPlain::new(reserved_columns()));
        let weak_graph = Arc::downgrade(&base);
        assert_eq!(target.violations(Some(&base)).unwrap(), []);
        let (repaired, fixes) = target.repair(Some(&base)).unwrap();
        assert_eq!(fixes, []);
        assert!(repaired.passed_against(Some(&base)));
        assert_eq!(repaired.violations(Some(&base)).unwrap(), []);
        let (again, fixes) = repaired.repair(Some(&base)).unwrap();
        assert_eq!(fixes, []);
        assert!(std::ptr::eq(nodes(&repaired), nodes(&again)));
        let other = GraphPlain::new(flow_value!({"nodes":[], "edges":[]}));
        assert!(!repaired.passed_against(Some(&other)));
        assert_eq!(
            repaired.repair(Some(&other)).unwrap_err().violations.len(),
            2
        );
        drop(base);
        assert!(weak_graph.upgrade().is_none());
    }

    #[test]
    fn a_changed_repair_keeps_the_proof_for_its_repaired_value() {
        let target = GraphPlain::new(legacy_table());
        let base = GraphPlain::new(flow_value!({"nodes":[], "edges":[]}));
        assert_ne!(target.violations(Some(&base)).unwrap(), []);
        let (repaired, fixes) = target.repair(Some(&base)).unwrap();
        assert_eq!(fixes.len(), 2);
        assert!(!Arc::ptr_eq(&target.identity, &repaired.identity));
        assert!(!target.passed_against(Some(&base)));
        assert!(repaired.passed_against(Some(&base)));
        assert_eq!(repaired.violations(Some(&base)).unwrap(), []);
        let (again, fixes) = repaired.repair(Some(&base)).unwrap();
        assert_eq!(fixes, []);
        assert!(std::ptr::eq(nodes(&repaired), nodes(&again)));
        let other = GraphPlain::new(flow_value!({"nodes":[], "edges":[]}));
        assert!(!repaired.passed_against(Some(&other)));
    }

    #[test]
    fn checked_copies_are_safe_aliases_when_used_as_a_base() {
        let base = Arc::new(GraphPlain::new(legacy_table()));
        let weak_graph = Arc::downgrade(&base);
        assert_eq!(base.violations(None).unwrap(), []);
        let (alias, fixes) = base.repair(None).unwrap();
        assert_eq!(fixes, []);
        let (second_alias, fixes) = alias.repair(None).unwrap();
        assert_eq!(fixes, []);
        assert!(Arc::ptr_eq(&base.identity, &alias.identity));
        assert!(Arc::ptr_eq(&base.identity, &second_alias.identity));
        let target = GraphPlain::new(legacy_table());
        assert_eq!(target.violations(Some(&base)).unwrap(), []);
        assert!(target.passed_against(Some(&alias)));
        assert!(target.passed_against(Some(&second_alias)));
        assert_eq!(target.repair(Some(&alias)).unwrap().1, []);
        drop(base);
        assert!(weak_graph.upgrade().is_none());
        assert_eq!(target.repair(Some(&second_alias)).unwrap().1, []);
        drop(alias);
        drop(second_alias);
        let different = GraphPlain::new(flow_value!({"nodes":[], "edges":[]}));
        assert!(!target.passed_against(Some(&different)));
        assert_eq!(target.repair(Some(&different)).unwrap().1.len(), 2);
    }

    #[test]
    fn consuming_a_base_alias_does_not_transfer_its_identity_to_mutable_values() {
        let base = Arc::new(GraphPlain::new(legacy_table()));
        let weak_graph = Arc::downgrade(&base);
        assert_eq!(base.violations(None).unwrap(), []);
        let target = GraphPlain::new(legacy_table());
        assert_eq!(target.violations(Some(&base)).unwrap(), []);
        let (alias, _) = base.repair(None).unwrap();
        let mut value = alias.into_value();
        let mut cell = first_row_path();
        cell.push("v".into());
        *resolve_mut(&mut value, &cell).unwrap() = flow_value!(2i64);
        // A live original is protected by copy-on-write.
        assert_eq!(resolve(base.as_value(), &cell), Some(&flow_value!(1i64)));
        let changed = GraphPlain::new(value);
        assert!(!Arc::ptr_eq(&base.identity, &changed.identity));
        assert!(!target.passed_against(Some(&changed)));
        assert_eq!(target.repair(Some(&changed)).unwrap().1.len(), 2);
        let (last_alias, _) = base.repair(None).unwrap();
        drop(base);
        assert!(weak_graph.upgrade().is_none());
        // A changed value gets a new identity, even from the last owner.
        let mut value = last_alias.into_value();
        *resolve_mut(&mut value, &cell).unwrap() = flow_value!(3i64);
        let replacement = GraphPlain::new(value);
        assert!(!target.passed_against(Some(&replacement)));
        assert_eq!(target.repair(Some(&replacement)).unwrap().1.len(), 2);
    }
}
