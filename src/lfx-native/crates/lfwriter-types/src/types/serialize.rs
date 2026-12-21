//! Serialize the types in [`crate::types`]

use std::fmt;

use crate::types::{FlowObject, FlowString, FlowValue};

/// Encode a [`FlowValue`] for JSON serialization.
///
/// # Panics
/// Panics if encoding a number into a byte vector fails.
pub fn encode_value(buf: &mut Vec<u8>, value: &FlowValue, ensure_ascii: bool) {
    match value {
        FlowValue::Null => buf.extend_from_slice(b"null"),
        FlowValue::Bool(true) => buf.extend_from_slice(b"true"),
        FlowValue::Bool(false) => buf.extend_from_slice(b"false"),
        FlowValue::Number(number) => {
            number
                .write_json(buf)
                .expect("the number should be written to the buffer without issues");
        }
        FlowValue::String(s) if ensure_ascii => s.write_ascii(buf),
        FlowValue::String(s) => s.write(buf),
        FlowValue::Array(items) => {
            encode_seq(buf, items.iter(), |buf, item| {
                encode_value(buf, item, ensure_ascii);
            });
        }
        FlowValue::Object(map) => encode_map(buf, map, ensure_ascii),
    }
}

/// Encode an object as JSON text
pub fn encode_map(buf: &mut Vec<u8>, map: &FlowObject, ensure_ascii: bool) {
    encode_entries(
        buf,
        map.iter(),
        |buf, value| encode_value(buf, value, ensure_ascii),
        ensure_ascii,
    );
}

/// Encode `items` as a JSON array
pub fn encode_seq<T>(
    buf: &mut Vec<u8>,
    items: impl IntoIterator<Item = T>,
    mut encode_item: impl FnMut(&mut Vec<u8>, T),
) {
    buf.push(b'[');
    for (index, item) in items.into_iter().enumerate() {
        if index > 0 {
            buf.push(b',');
        }
        encode_item(buf, item);
    }
    buf.push(b']');
}

/// Encode keys and values as a JSON object
pub fn encode_entries<'a, V>(
    buf: &mut Vec<u8>,
    entries: impl IntoIterator<Item = (&'a FlowString, V)>,
    mut encode_value: impl FnMut(&mut Vec<u8>, V),
    ensure_ascii: bool,
) {
    let write = if ensure_ascii {
        FlowString::write_ascii
    } else {
        FlowString::write
    };
    buf.push(b'{');
    for (index, (key, value)) in entries.into_iter().enumerate() {
        if index > 0 {
            buf.push(b',');
        }
        write(key, buf);
        buf.push(b':');
        encode_value(buf, value);
    }
    buf.push(b'}');
}

/// Convert encoded JSON bytes to text.
///
/// # Panics
/// Panics if the buffer contains invalid UTF-8.
#[must_use]
pub fn into_string(buf: Vec<u8>) -> String {
    String::from_utf8(buf).expect("JSON text is encoded as UTF-8")
}

impl fmt::Display for FlowValue {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        let mut out = Vec::new();
        encode_value(&mut out, self, false);
        f.write_str(&into_string(out))
    }
}

/// Render a compact JSON string with non-ASCII characters escaped.
#[must_use]
pub fn json_text(value: &FlowValue) -> String {
    let mut out = Vec::new();
    encode_value(&mut out, value, true);
    into_string(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn strings_are_written_by_the_escape_rules() {
        let pieces = [
            "a", "\"", "\\", "\n", "\r", "\t", "\u{8}", "\u{c}", "\u{0}", "\u{1f}", "\u{7f}", "é",
            "œ", "😀", "\u{2028}", "\u{fffd}", "/",
        ];
        for ensure_ascii in [false, true] {
            let write = [FlowString::write, FlowString::write_ascii][usize::from(ensure_ascii)];
            let reference = |text: &str| {
                let json = serde_json::to_string(text).unwrap();
                if ensure_ascii && !text.is_ascii() {
                    json.replace('é', r"\u00e9")
                        .replace('œ', r"\u0153")
                        .replace('😀', r"\ud83d\ude00")
                        .replace('\u{2028}', r"\u2028")
                        .replace('\u{fffd}', r"\ufffd")
                } else {
                    json
                }
            };
            for piece in pieces {
                for before in 0..96 {
                    for after in [0, 1, 7, 8, 15, 16, 17, 31, 32, 33, 63, 64] {
                        let text =
                            format!("{}{piece}{}{piece}", "x".repeat(before), "y".repeat(after));
                        let mut out = Vec::new();
                        write(&FlowString::from(text.as_str()), &mut out);
                        assert_eq!(into_string(out), reference(&text), "{text:?}");
                    }
                }
            }
            let dense: String = pieces.concat().repeat(9);
            let mut out = Vec::new();
            write(&FlowString::from(dense.as_str()), &mut out);
            assert_eq!(into_string(out), reference(&dense));
        }
    }

    #[test]
    fn values_are_written_compact_in_their_order() {
        let text = r#"{"b":[1,-2,1.0,1e+300,9223372036854775807,null,true,false,{}],"a":"é\n","a key longer than inline 😀":"a value longer than inline é\n","":[]}"#;
        let value: FlowValue = serde_json::from_str(text).unwrap();
        assert_eq!(value.to_string(), text);
        assert_eq!(
            json_text(&value),
            text.replace('é', r"\u00e9").replace('😀', r"\ud83d\ude00")
        );
    }
}
