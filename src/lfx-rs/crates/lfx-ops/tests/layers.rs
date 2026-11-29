//! Each layer of `src` imports only from its own layer and
//! earlier layers: `types` and `json::serialize`, `map`, the rest of `json`, `flow`, `compare`, `node_input`,
//! `violation`, `invariant`, `rule`, `validate.rs`, `snapshot`,
//! `state`, `op`, then `bindings.rs`.
//!
//! Tests may import from any folder, so the check stops at
//! `#[cfg(test)]` and skips `tests.rs` files.

use std::fs;
use std::path::{Path, PathBuf};

const LAYERS: &[&[&str]] = &[
    &["types", "json::serialize"],
    &["map"],
    &["json"],
    &["flow"],
    &["compare"],
    &["node_input"],
    &["violation"],
    &["invariant"],
    &["rule"],
    &["validate"],
    &["snapshot"],
    &["state"],
    &["op"],
    &["bindings"],
];

fn layer(path: &str) -> Option<usize> {
    LAYERS
        .iter()
        .enumerate()
        .flat_map(|(index, names)| names.iter().map(move |name| (index, *name)))
        .filter(|(_, name)| {
            path.strip_prefix(*name)
                .is_some_and(|rest| rest.is_empty() || rest.starts_with("::"))
        })
        .max_by_key(|(_, name)| name.len())
        .map(|(index, _)| index)
}

/// Every `.rs` file under `dir`.
fn rust_files(dir: &Path, out: &mut Vec<PathBuf>) {
    for entry in fs::read_dir(dir).expect("src is readable") {
        let path = entry.expect("src is readable").path();
        if path.is_dir() {
            rust_files(&path, out);
        } else if path.extension().is_some_and(|ext| ext == "rs") {
            out.push(path);
        }
    }
}

#[test]
fn each_layer_imports_only_from_earlier_layers() {
    let src = Path::new(env!("CARGO_MANIFEST_DIR")).join("src");
    let mut files = Vec::new();
    rust_files(&src, &mut files);
    let mut wrong = Vec::new();
    for file in files {
        let relative = file.strip_prefix(&src).unwrap();
        if relative.ends_with("tests.rs") {
            continue;
        }
        let module = relative
            .with_extension("")
            .iter()
            .map(|part| part.to_str().unwrap())
            .collect::<Vec<_>>()
            .join("::");
        let Some(own) = layer(&module) else {
            continue;
        };
        let text = fs::read_to_string(&file).unwrap();
        for (number, line) in text.lines().enumerate() {
            if line == "#[cfg(test)]" {
                break;
            }
            if line.trim_start().starts_with("//") {
                continue;
            }
            for (at, _) in line.match_indices("crate::") {
                let name: String = line[at + "crate::".len()..]
                    .chars()
                    .take_while(|c| c.is_alphanumeric() || matches!(c, '_' | ':'))
                    .collect();
                if layer(&name).is_some_and(|used| used > own) {
                    wrong.push(format!("{}:{}: {line}", relative.display(), number + 1));
                }
            }
        }
    }
    assert!(
        wrong.is_empty(),
        "imports from a later layer:\n{}",
        wrong.join("\n")
    );
}
