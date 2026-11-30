//! Defines [`FlowStr`]:
//! the rust string type
//! this crate uses. This
//! commonly represents strings
//! that are deserialized from flow jsons
//! (e.g., the keys in a json).

use std::borrow::Borrow;
use std::fmt;
use std::io::{self, Write};

use triomphe::{Arc, HeaderSlice};

/// Uses [`compact_str`] to store
/// strings with length <= 24 bytes
/// on the stack.
///
/// Stores larger strings
/// in a heap allocated
/// string slice containing
/// the following 3 subslices:
/// 1. the standard decoded and unescaped
///    UTF-8 rust string.
/// 2. a copy of the string
///    which escapes:
///     - the characters that json strings
///       can't have <`https://www.json.org/json-en.html`>.
///     - non-ASCII characters.
/// 3. a form which escapes:
///     - the characters that jsons can't have.
///
/// Re-serializing the string
/// uses the escaped form
/// directly (e.g., 2. as above
/// if it needs an ASCII string)
/// which speeds up serialization.
#[derive(Debug, Clone)]
pub enum FlowStr {
    /// when <= 24 bytes
    Inline(compact_str::CompactString),
    /// when > 24 bytes
    Long(Arc<HeaderSlice<[usize; 2], str>>),
}

/// Write `text` to `buf` as a quoted, escaped JSON string, with
/// non-ASCII characters also escaped if `ensure_ascii` is `true`.
fn write(buf: &mut Vec<u8>, text: &str, ensure_ascii: bool) {
    if ensure_ascii && !text.is_ascii() {
        let json = serde_json::to_string(text).expect("a string serializes");
        write_ascii(buf, &json).expect("writing to a Vec cannot fail");
    } else {
        serde_json::to_writer(buf, text).expect("writing to a Vec cannot fail");
    }
}

/// Write `fragment` to `dst` with each non-ASCII character as `\u` escapes.
fn write_ascii(dst: &mut Vec<u8>, fragment: &str) -> io::Result<()> {
    for ch in fragment.chars() {
        if ch.is_ascii() {
            dst.write_all(ch.encode_utf8(&mut [0; 4]).as_bytes())?;
        } else {
            for escape in ch.encode_utf16(&mut [0; 2]) {
                write!(dst, "\\u{escape:04x}")?;
            }
        }
    }
    Ok(())
}

/// The longest text held inline
pub(super) const INLINE: usize = std::mem::size_of::<String>();

/// The number of sections in [`FlowStr::Long`]'s string slice.
const BUF_COUNT: usize = 3;

/// The number of quotes needed to enclose two strings.
const QUOTE_COUNT: usize = 4;

impl PartialEq for FlowStr {
    fn eq(&self, other: &Self) -> bool {
        matches!((self, other), (Self::Long(a), Self::Long(b)) if Arc::ptr_eq(a, b))
            || self.as_str() == other.as_str()
    }
}
impl Eq for FlowStr {}
impl std::hash::Hash for FlowStr {
    fn hash<H: std::hash::Hasher>(&self, state: &mut H) {
        self.as_str().hash(state);
    }
}

impl FlowStr {
    /// The text, borrowed.
    #[must_use]
    pub fn as_str(&self) -> &str {
        match self {
            Self::Inline(text) => text.as_str(),
            Self::Long(text) => &text.slice[..text.header[0]],
        }
    }

    /// Write the text to `dst` as a quoted, escaped JSON string.
    pub(crate) fn write(&self, dst: &mut Vec<u8>) {
        match self {
            Self::Inline(text) => write(dst, text, false),
            Self::Long(text) => dst.extend_from_slice(&text.slice.as_bytes()[text.header[1]..]),
        }
    }

    /// [`Self::write`] with non-ASCII characters also escaped.
    pub(crate) fn write_ascii(&self, dst: &mut Vec<u8>) {
        match self {
            Self::Inline(text) => write(dst, text, true),
            Self::Long(text) => {
                dst.extend_from_slice(&text.slice.as_bytes()[text.header[0]..text.header[1]]);
            }
        }
    }
}

impl Default for FlowStr {
    fn default() -> Self {
        Self::Inline(compact_str::CompactString::default())
    }
}

impl std::ops::Deref for FlowStr {
    type Target = str;
    fn deref(&self) -> &str {
        self.as_str()
    }
}
impl Borrow<str> for FlowStr {
    fn borrow(&self) -> &str {
        self.as_str()
    }
}
impl AsRef<str> for FlowStr {
    fn as_ref(&self) -> &str {
        self.as_str()
    }
}
impl From<&str> for FlowStr {
    fn from(text: &str) -> Self {
        if text.len() <= INLINE {
            return Self::Inline(compact_str::CompactString::new(text));
        }

        let mut bytes = Vec::with_capacity(text.len() * BUF_COUNT + QUOTE_COUNT);
        bytes.extend_from_slice(text.as_bytes());
        write(&mut bytes, text, true);
        let utf8_start = bytes.len();
        write(&mut bytes, text, false);
        let contents = std::str::from_utf8(&bytes).expect("the text and escaped forms are UTF-8");
        Self::Long(Arc::from_header_and_str([text.len(), utf8_start], contents))
    }
}
impl From<String> for FlowStr {
    fn from(text: String) -> Self {
        Self::from(text.as_str())
    }
}
impl fmt::Display for FlowStr {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(self)
    }
}
impl PartialEq<str> for FlowStr {
    fn eq(&self, other: &str) -> bool {
        self.as_str() == other
    }
}
impl PartialEq<&str> for FlowStr {
    fn eq(&self, other: &&str) -> bool {
        self.as_str() == *other
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::json::FlowValue;
    use std::hash::BuildHasher;

    #[test]
    fn inline_cutoff_counts_utf8_bytes() {
        let text = format!("{}é", "x".repeat(INLINE - 2));
        let inline = FlowStr::from(text.as_str());
        assert!(matches!(inline, FlowStr::Inline(_)));
        assert_eq!(inline.as_str(), text);
        assert!(matches!(FlowStr::from(text + "!"), FlowStr::Long(_)));
    }

    #[test]
    fn shared_json_preserves_text_and_hashes() {
        let text = "code \"quoted\"\n\0œ 😀 ".repeat(2);
        let ascii = r#"code \"quoted\"\n\u0000\u0153 \ud83d\ude00 "#.repeat(2);
        let utf8 = r#"code \"quoted\"\n\u0000œ 😀 "#.repeat(2);
        let input = ascii.replace("code", r"\u0063ode").replace("d83d", "D83D");
        let FlowValue::String(a) = serde_json::from_str(&format!("\"{input}\"")).unwrap() else {
            panic!("expected a string");
        };
        let b = a.clone();
        assert_eq!(a.as_str(), text);
        assert_eq!(a, FlowStr::from(text.clone()));
        let hash = std::collections::hash_map::RandomState::new();
        assert_eq!(hash.hash_one(&a), hash.hash_one(text.as_str()));
        let thread = std::thread::spawn(move || {
            let value = FlowValue::String(b);
            (crate::bindings::json_text(&value), value.to_string())
        });
        assert_eq!(
            thread.join().unwrap(),
            (format!("\"{ascii}\""), format!("\"{utf8}\""))
        );
    }

    #[test]
    fn ascii_text_has_one_escaped_form() {
        let text = "\"".repeat(INLINE + 1);
        let flow_str = FlowStr::from(text.as_str());
        let FlowStr::Long(long) = &flow_str else {
            panic!("expected long text");
        };
        let expected = serde_json::to_string(&text).unwrap();
        assert_eq!(long.header, [text.len(), text.len() + expected.len()]);
        assert_eq!(&long.slice[text.len()..], expected.repeat(2));
        for write in [FlowStr::write, FlowStr::write_ascii] {
            let mut buf = Vec::new();
            write(&flow_str, &mut buf);
            assert_eq!(buf, expected.as_bytes());
        }
    }
}
