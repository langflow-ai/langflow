//! `restore_cases.json`: restore fixes.

use lfwriter::Operation;
use lfwriter::flow_value;
use lfwriter::json::FlowObject;
use lfwriter::restore::apply_restore_fixes;
use libtest_mimic::{Failed, Trial};

use crate::support::{assert_json_eq, cases, error_json, load};

fn restore(case: &FlowObject) -> Result<(), Failed> {
    let fixes =
        Operation::list_from_value(case["fixes"].clone()).map_err(|error| error.to_string())?;
    let actual = match apply_restore_fixes(&case["revision"], &case["stored"], fixes) {
        Ok(graph) => flow_value!({"expected": graph}),
        Err(error) => flow_value!({"error": (error_json(&error))}),
    };
    let expected = if let Some(error) = case.get("error") {
        flow_value!({"error": error})
    } else {
        flow_value!({"expected": (&case["expected"])})
    };
    assert_json_eq("restored revision", &actual, &expected)
}

/// Every restore case.
pub fn trials() -> Vec<Trial> {
    cases(&load("restore_cases.json"))
        .into_iter()
        .map(|(name, case)| Trial::test(format!("restore_cases::{name}"), move || restore(&case)))
        .collect()
}
