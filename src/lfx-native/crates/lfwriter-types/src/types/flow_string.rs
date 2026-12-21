//! Defines [`FlowString`]:
//! the rust string type
//! this crate uses. This
//! commonly represents strings
//! that are deserialized from flow jsons
//! (e.g., the keys in a json).

use std::borrow::Borrow;
use std::fmt;
use std::io::{self, Write};

use triomphe::{Arc, HeaderSlice};

/// The longest text held inline
pub(super) const INLINE: usize = std::mem::size_of::<String>();

/// The number of sections in [`FlowString::Long`]'s string slice.
const BUF_COUNT: usize = 3;

/// The number of quotes needed to enclose two strings.
const QUOTE_COUNT: usize = 4;

/// Uses [`compact_str`] to store
/// strings with length <= 24 bytes
/// on the stack.
/// Stores larger strings
/// in a heap allocated
/// string slice.
#[derive(Debug, Clone)]
pub enum FlowString {
    /// when <= 24 bytes
    Inline(compact_str::CompactString),
    /// when > 24 bytes
    Long(LongStr),
}
/// The long (>24 bytes) string.
/// Contains the following 3 subslices:
/// 1. the standard decoded and unescaped
///    UTF-8 rust string.
/// 2. a copy of the string
///    which escapes:
///     - non-json string characters <`https://www.json.org/json-en.html`>.
///     - non-ASCII characters.
/// 3. a copy which escapes:
///     - non-json string characters.
///
/// Re-serializing the string
/// uses the escaped form
/// directly (e.g., 2. as above
/// if it needs an ASCII string)
/// which speeds up serialization.
#[derive(Debug, Clone)]
pub struct LongStr(Arc<HeaderSlice<[usize; 2], str>>);
impl LongStr {
    fn from(header: &[usize; 2], s: &str) -> Self {
        Self(Arc::from_header_and_str(*header, s))
    }

    fn as_str(&self) -> &str {
        &self.0.slice[..self.0.header[0]]
    }

    fn as_ascii_bytes(&self) -> &[u8] {
        &self.0.slice.as_bytes()[self.0.header[0]..self.0.header[1]]
    }

    fn as_json_bytes(&self) -> &[u8] {
        &self.0.slice.as_bytes()[self.0.header[1]..]
    }
}

/// Write `text` to `buf` as a quoted, escaped JSON string.
fn write(buf: &mut Vec<u8>, text: &str) {
    serde_json::to_writer(buf, text).expect("write char bytes");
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
/// write the bytes of fragment
/// with both non-json and
/// non-ASCII characters escaped
fn write_ascii_json(dst: &mut Vec<u8>, fragment: &str) -> io::Result<()> {
    write_ascii(dst, &serde_json::to_string(fragment)?)
}

//
// ----------------- impls -------------------
//

impl PartialEq for FlowString {
    fn eq(&self, other: &Self) -> bool {
        matches!((self, other), (Self::Long(a), Self::Long(b)) if Arc::ptr_eq(&a.0, &b.0))
            || self.as_str() == other.as_str()
    }
}
impl Eq for FlowString {}
impl std::hash::Hash for FlowString {
    fn hash<H: std::hash::Hasher>(&self, state: &mut H) {
        self.as_str().hash(state);
    }
}

impl FlowString {
    /// The text, borrowed.
    #[must_use]
    pub fn as_str(&self) -> &str {
        match self {
            Self::Inline(text) => text.as_str(),
            Self::Long(text) => text.as_str(),
        }
    }

    /// Write the text to `dst` as a quoted, escaped JSON string.
    pub fn write(&self, dst: &mut Vec<u8>) {
        match self {
            Self::Inline(text) => write(dst, text),
            Self::Long(text) => dst.extend_from_slice(text.as_json_bytes()),
        }
    }

    /// [`Self::write`] with non-ASCII characters also escaped.
    ///
    /// # Panics
    /// Panics if encoding a string into a byte vector fails.
    pub fn write_ascii(&self, dst: &mut Vec<u8>) {
        match self {
            Self::Inline(text) => {
                write_ascii_json(dst, text).expect("writing to a Vec cannot fail");
            }
            Self::Long(text) => {
                dst.extend_from_slice(text.as_ascii_bytes());
            }
        }
    }
}

impl Default for FlowString {
    fn default() -> Self {
        Self::Inline(compact_str::CompactString::default())
    }
}

impl std::ops::Deref for FlowString {
    type Target = str;
    fn deref(&self) -> &str {
        self.as_str()
    }
}
impl Borrow<str> for FlowString {
    fn borrow(&self) -> &str {
        self.as_str()
    }
}
impl AsRef<str> for FlowString {
    fn as_ref(&self) -> &str {
        self.as_str()
    }
}
impl From<&str> for FlowString {
    fn from(text: &str) -> Self {
        if text.len() <= INLINE {
            return Self::Inline(compact_str::CompactString::new(text));
        }

        let mut bytes = Vec::with_capacity(text.len() * BUF_COUNT + QUOTE_COUNT);
        // section 1. decoded and unescaped
        bytes.extend_from_slice(text.as_bytes());

        let json = serde_json::to_string(text).expect("a string serializes");
        // section 2. escape non-ascii and non-json chars
        write_ascii(&mut bytes, &json).expect("write char bytes");

        let utf8_start = bytes.len();
        // section 3. escape non-json chars
        bytes.extend_from_slice(json.as_bytes());

        let slice = std::str::from_utf8(&bytes).expect("the text and escaped forms are UTF-8");

        Self::Long(LongStr::from(&[text.len(), utf8_start], slice))
    }
}
impl From<String> for FlowString {
    fn from(text: String) -> Self {
        Self::from(text.as_str())
    }
}
impl fmt::Display for FlowString {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(self)
    }
}
impl PartialEq<str> for FlowString {
    fn eq(&self, other: &str) -> bool {
        self.as_str() == other
    }
}
impl PartialEq<&str> for FlowString {
    fn eq(&self, other: &&str) -> bool {
        self.as_str() == *other
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::types::FlowValue;
    use std::hash::BuildHasher;

    #[test]
    fn inline_cutoff_counts_utf8_bytes() {
        let text = format!("{}é", "x".repeat(INLINE - 2));
        let inline = FlowString::from(text.as_str());
        assert!(matches!(inline, FlowString::Inline(_)));
        assert_eq!(inline.as_str(), text);
        assert!(matches!(FlowString::from(text + "!"), FlowString::Long(_)));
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
        assert_eq!(a, FlowString::from(text.clone()));
        let hash = std::collections::hash_map::RandomState::new();
        assert_eq!(hash.hash_one(&a), hash.hash_one(text.as_str()));
        let thread = std::thread::spawn(move || {
            let value = FlowValue::String(b);
            (
                crate::types::serialize::json_text(&value),
                value.to_string(),
            )
        });
        assert_eq!(
            thread.join().unwrap(),
            (format!("\"{ascii}\""), format!("\"{utf8}\""))
        );
    }

    #[test]
    fn ascii_text_has_one_escaped_form() {
        let text = "\"".repeat(INLINE + 1);
        let flow_str = FlowString::from(text.as_str());
        let FlowString::Long(long) = &flow_str else {
            panic!("expected long text");
        };
        let expected = serde_json::to_string(&text).unwrap();
        assert_eq!(long.0.header, [text.len(), text.len() + expected.len()]);
        assert_eq!(&long.0.slice[text.len()..], expected.repeat(2));
        for write in [FlowString::write, FlowString::write_ascii] {
            let mut buf = Vec::new();
            write(&flow_str, &mut buf);
            assert_eq!(buf, expected.as_bytes());
        }
    }
}
