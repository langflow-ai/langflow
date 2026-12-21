//! `repair_cases.json`: repairing what has one fix, and refusing what the client must fix.

use lfwriter::flow_value;
use lfwriter::repair::{Fix, repair_flow_data};
use lfwriter::validate::Violation;
use libtest_mimic::Trial;

use crate::support::{assert_json_matches, cases, error_json, graph_of, load};

/// Every repair case.
pub fn trials() -> Vec<Trial> {
    cases(&load("repair_cases.json"))
        .into_iter()
        .map(|(name, case)| {
            Trial::test(format!("repair_cases::{name}"), move || {
                let flow = graph_of(&case, "flow");
                let actual = match repair_flow_data(&flow, case.get("base")) {
                    Ok(repaired) => flow_value!({
                        "expected": (repaired.flow_data),
                        "fixes": (repaired.fixes.iter().map(Fix::to_value).collect::<Vec<_>>()),
                    }),
                    Err(error) => {
                        let mut recorded = error_json(&error);
                        recorded
                            .as_object_mut()
                            .expect("error_json returns an object")
                            .insert(
                                "violations".into(),
                                error.violations.iter().map(Violation::to_value).collect(),
                            );
                        flow_value!({"error": recorded})
                    }
                };
                let expected = if let Some(error) = case.get("error") {
                    flow_value!({"error": error})
                } else {
                    flow_value!({"expected": (&case["expected"]), "fixes": (&case["fixes"])})
                };
                assert_json_matches("repair", &actual, &expected)
            })
        })
        .collect()
}
