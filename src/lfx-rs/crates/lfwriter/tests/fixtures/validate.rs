//! `validation_cases.json`: every rule a graph breaks.

use lfwriter::flow_value;
use lfwriter::validate::{Violation, find_graph_violations};
use libtest_mimic::Trial;

use crate::support::{assert_json_eq, cases, error_json, graph_of, load};

/// Every validation case.
pub fn trials() -> Vec<Trial> {
    cases(&load("validation_cases.json"))
        .into_iter()
        .map(|(name, case)| {
            Trial::test(format!("validation_cases::{name}"), move || {
                let flow = graph_of(&case, "flow");
                let actual = match find_graph_violations(&flow, case.get("base")) {
                    Ok(violations) => flow_value!({
                        "violations": (violations.iter().map(Violation::to_value).collect::<Vec<_>>()),
                    }),
                    Err(error) => flow_value!({"error": (error_json(&error))}),
                };
                let expected = if let Some(error) = case.get("error") {
                    flow_value!({"error": error})
                } else {
                    flow_value!({"violations": (&case["violations"])})
                };
                assert_json_eq("violations", &actual, &expected)
            })
        })
        .collect()
}
