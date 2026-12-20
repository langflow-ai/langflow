//! Serialize the types in [`crate::types`]

use std::fmt;

use crate::types::{FlowObject, FlowString, FlowValue};

/// Encode a [`FlowValue`] for JSON serialization.
pub(crate) fn encode_value(buf: &mut Vec<u8>, value: &FlowValue, ensure_ascii: bool) {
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
pub(crate) fn encode_map(buf: &mut Vec<u8>, map: &FlowObject, ensure_ascii: bool) {
    encode_entries(
        buf,
        map.iter(),
        |buf, value| encode_value(buf, value, ensure_ascii),
        ensure_ascii,
    );
}

/// Encode `items` as a JSON array
pub(crate) fn encode_seq<T>(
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
pub(crate) fn encode_entries<'a, V>(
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

/// Bytes the buffer holds as text
pub(crate) fn into_string(buf: Vec<u8>) -> String {
    String::from_utf8(buf).expect("JSON text is encoded as UTF-8")
}

impl fmt::Display for FlowValue {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        let mut out = Vec::new();
        encode_value(&mut out, self, false);
        f.write_str(&into_string(out))
    }
}

// --- Strings as Python's `repr` prints them ------------------

/// A string as error messages quote it: as Python's `repr`
/// prints it, so messages read the same in every runtime.
pub(crate) fn quoted(value: &str) -> String {
    let quote = if value.contains('\'') && !value.contains('"') {
        '"'
    } else {
        '\''
    };
    let mut out = String::with_capacity(value.len() + 2);
    out.push(quote);
    for c in value.chars() {
        match c {
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c if c == quote => {
                out.push('\\');
                out.push(c);
            }
            c if is_printable(c) => out.push(c),
            c => {
                let code = u32::from(c);
                let escaped = if code < 0x100 {
                    format!("\\x{code:02x}")
                } else if code < 0x1_0000 {
                    format!("\\u{code:04x}")
                } else {
                    format!("\\U{code:08x}")
                };
                out.push_str(&escaped);
            }
        }
    }
    out.push(quote);
    out
}

/// Whether Python's `str.isprintable` holds for a character:
/// not a control, format, separator (other than a space),
/// surrogate or private-use character.
fn is_printable(c: char) -> bool {
    !(c.is_control()
        || matches!(
            c,
            '\u{a0}' | '\u{ad}' | '\u{600}'..='\u{605}' | '\u{61c}' | '\u{6dd}' | '\u{70f}' | '\u{1680}'
                | '\u{180e}' | '\u{2000}'..='\u{200f}' | '\u{2028}'..='\u{202f}' | '\u{205f}'..='\u{2064}'
                | '\u{2066}'..='\u{206f}' | '\u{3000}' | '\u{e000}'..='\u{f8ff}' | '\u{feff}'
                | '\u{fff9}'..='\u{fffb}' | '\u{f0000}'..='\u{10ffff}'
        ))
}

#[cfg(test)]
mod tests {
    #[test]
    fn strings_are_quoted_as_python_prints_them() {
        assert_eq!(quoted("e1"), "'e1'");
        assert_eq!(quoted("it's"), "\"it's\"");
        assert_eq!(quoted("a'b\"c"), "'a\\'b\"c'");
        assert_eq!(quoted("tab\there\\"), "'tab\\there\\\\'");
        assert_eq!(quoted("\u{1}\u{a0}é"), "'\\x01\\xa0é'");
    }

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
            crate::bindings::json_text(&value),
            text.replace('é', r"\u00e9").replace('😀', r"\ud83d\ude00")
        );
    }
}
