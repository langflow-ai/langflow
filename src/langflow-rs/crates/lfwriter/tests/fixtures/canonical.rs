//! `canonical_cases.json`: canonical text, value equality, graph equality and handles.

use lfwriter::compare::{canonical_json, graph_hash, graphs_equal, values_equal};
use lfwriter::flow::edge_handle::parse_handle;
use lfwriter::flow_value;
use lfwriter::json::FlowValue;
use libtest_mimic::{Failed, Trial};

use crate::support::{assert_json_eq, load, section_cases};

fn parse(text: &str) -> Result<FlowValue, Failed> {
    lfwriter::json::from_str(text).map_err(|error| format!("not JSON: {error}").into())
}

/// Every canonical case.
pub fn trials() -> Vec<Trial> {
    let document = load("canonical_cases.json");
    let mut trials = limit_trials();
    for section in ["numbers", "values"] {
        for (name, case) in section_cases(&document, section) {
            trials.push(Trial::test(
                format!("canonical_cases::{section}::{name}"),
                move || {
                    let value = parse(case["json"].as_str().unwrap_or_default())?;
                    let actual = flow_value!({"canonical": (canonical_json(&value))});
                    let expected = flow_value!({"canonical": (&case["canonical"])});
                    assert_json_eq("canonical form", &actual, &expected)
                },
            ));
        }
    }
    let samples = document["equality_samples"].clone();
    trials.push(Trial::test(
        "canonical_cases::equality_samples",
        move || {
            let samples: Vec<(FlowValue, &str)> = samples
                .as_array()
                .into_iter()
                .flatten()
                .map(|sample| {
                    let sample = sample
                        .as_object()
                        .ok_or("an equality sample must be an object")?;
                    Ok((
                        parse(sample["json"].as_str().unwrap_or_default())?,
                        sample["canonical"].as_str().unwrap_or_default(),
                    ))
                })
                .collect::<Result<_, Failed>>()?;
            for (left, left_canonical) in &samples {
                for (right, right_canonical) in &samples {
                    let equal = values_equal(left, right);
                    if equal != (left_canonical == right_canonical) {
                        return Err(format!("values_equal({left:?}, {right:?}) is {equal}").into());
                    }
                }
            }
            Ok(())
        },
    ));
    for (name, case) in section_cases(&document, "graphs") {
        trials.push(Trial::test(
            format!("canonical_cases::graphs::{name}"),
            move || {
                let (left, right) = (&case["left"], &case["right"]);
                let actual = flow_value!({
                    "equal": (graphs_equal(left, right)),
                    "left_hash": (graph_hash(left)),
                    "right_hash": (graph_hash(right)),
                });
                let expected = flow_value!({
                    "equal": (&case["equal"]),
                    "left_hash": (&case["left_hash"]),
                    "right_hash": (&case["right_hash"]),
                });
                assert_json_eq("graph comparison", &actual, &expected)
            },
        ));
    }
    for (name, case) in section_cases(&document, "handles") {
        trials.push(Trial::test(
            format!("canonical_cases::handles::{name}"),
            move || {
                let parsed =
                    parse_handle(&case["handle"]).map_or(FlowValue::Null, FlowValue::Object);
                assert_json_eq("parsed handle", &parsed, &case["parsed"])
            },
        ));
    }
    trials
}

/// `limit_cases.json`: JSON text the engine refuses or accepts as it reads it.
fn limit_trials() -> Vec<Trial> {
    let document = load("limit_cases.json");
    let mut trials = Vec::new();
    for section in ["refused", "accepted"] {
        for (name, case) in section_cases(&document, section) {
            trials.push(Trial::test(
                format!("limit_cases::{section}::{name}"),
                move || {
                    let actual = match lfwriter::bindings::canonical_json(
                        case["json"].as_str().unwrap_or_default().into(),
                    ) {
                        Ok(text) => flow_value!({"canonical": text}),
                        Err(error) => {
                            flow_value!({"error": {"error": (error.kind()), "code": (error.code())}})
                        }
                    };
                    let expected = if let Some(error) = case.get("error") {
                        flow_value!({"error": error})
                    } else {
                        flow_value!({"canonical": (&case["canonical"])})
                    };
                    assert_json_eq("reading the text", &actual, &expected)
                },
            ));
        }
    }
    trials
}
