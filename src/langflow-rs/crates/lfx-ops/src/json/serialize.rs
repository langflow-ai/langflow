//! Serialize the types in [`crate::types`]

use std::fmt;
use std::io::{self, Write};

use serde::Serialize;
use serde_json::ser::{Formatter, Serializer};

use crate::types::{FlowObj, FlowStr, FlowValue};

/// encode an escaped version of
/// the string with double quotes surrounding it,
/// as bytes to the provided buffer `buf`.
/// Escaping is done via normal rules
/// for json (handled by [`serde`]),
/// or that plus escaping of non-ASCII
/// chars if `escape_non_ascii` is `true`
pub(crate) fn encode_str(buf: &mut Vec<u8>, text: &str, escape_non_ascii: bool) {
    buf.reserve(text.len() + 2);
    let result = if escape_non_ascii {
        text.serialize(&mut Serializer::with_formatter(buf, AsciiFormatter))
    } else {
        serde_json::to_writer(buf, text)
    };
    result.expect("writing JSON to a Vec cannot fail");
}

struct AsciiFormatter;

impl Formatter for AsciiFormatter {
    fn write_string_fragment<W: Write + ?Sized>(
        &mut self,
        writer: &mut W,
        fragment: &str,
    ) -> io::Result<()> {
        if fragment.is_ascii() {
            return writer.write_all(fragment.as_bytes());
        }

        for ch in fragment.chars() {
            if ch.is_ascii() {
                writer.write_all(ch.encode_utf8(&mut [0; 4]).as_bytes())?;
            } else {
                for escape in ch.encode_utf16(&mut [0; 2]) {
                    write!(writer, "\\u{escape:04x}")?;
                }
            }
        }
        Ok(())
    }
}

/// Encode a value as compact JSON text, object keys in their
/// order.
pub(crate) fn encode_value(buf: &mut Vec<u8>, value: &FlowValue, escape_non_ascii: bool) {
    match value {
        FlowValue::Null => buf.extend_from_slice(b"null"),
        FlowValue::Bool(true) => buf.extend_from_slice(b"true"),
        FlowValue::Bool(false) => buf.extend_from_slice(b"false"),
        FlowValue::Number(number) => {
            write!(buf, "{number}").expect("a number is written to memory");
        }
        FlowValue::String(text) => text.encode_json(buf, escape_non_ascii),
        FlowValue::Array(items) => {
            encode_seq(buf, items, |buf, item| {
                encode_value(buf, item, escape_non_ascii);
            });
        }
        FlowValue::Object(map) => encode_map(buf, map, escape_non_ascii),
    }
}

/// Encode an object as compact JSON text, its keys in their
/// order.
pub(crate) fn encode_map(buf: &mut Vec<u8>, map: &FlowObj, escape_non_ascii: bool) {
    encode_entries(
        buf,
        map.iter(),
        |buf, value| encode_value(buf, value, escape_non_ascii),
        escape_non_ascii,
    );
}

/// Encode `items` as a JSON array, each with `encode_item`.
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

/// Encode keys and values as a JSON object, each value with
/// `encode_value`.
pub(crate) fn encode_entries<'a, V>(
    buf: &mut Vec<u8>,
    entries: impl IntoIterator<Item = (&'a FlowStr, V)>,
    mut encode_value: impl FnMut(&mut Vec<u8>, V),
    escape_non_ascii: bool,
) {
    buf.push(b'{');
    for (index, (key, value)) in entries.into_iter().enumerate() {
        if index > 0 {
            buf.push(b',');
        }
        key.encode_json(buf, escape_non_ascii);
        buf.push(b':');
        encode_value(buf, value);
    }
    buf.push(b'}');
}

/// Bytes the buffer holds as text. Everything encoded here is
/// UTF-8.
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
        for escape_non_ascii in [false, true] {
            let reference = |text: &str| {
                let json = serde_json::to_string(text).unwrap();
                if escape_non_ascii && !text.is_ascii() {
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
                        encode_str(&mut out, &text, escape_non_ascii);
                        assert_eq!(into_string(out), reference(&text), "{text:?}");
                    }
                }
            }
            let dense: String = pieces.concat().repeat(9);
            let mut out = Vec::new();
            encode_str(&mut out, &dense, escape_non_ascii);
            assert_eq!(into_string(out), reference(&dense));
        }
    }

    #[test]
    fn values_are_written_compact_in_their_order() {
        let text = r#"{"b":[1,-2,1.0,1e+300,12345678901234567890123,null,true,false,{}],"a":"é\n","a key longer than inline 😀":"a value longer than inline é\n","":[]}"#;
        let value: FlowValue = serde_json::from_str(text).unwrap();
        assert_eq!(value.to_string(), text);
        assert_eq!(
            crate::bindings::json_text(&value),
            text.replace('é', r"\u00e9").replace('😀', r"\ud83d\ude00")
        );
    }
}
