//! Defines [`FlowStr`]:
//! the rust string type
//! this crate uses. This
//! commonly represents strings
//! that are deserialized from flow jsons
//! (e.g., the keys in a json).


use std::borrow::Borrow;
use std::fmt;

use ahash::RandomState as State;
use hashbrown::HashSet;
use serde::de::{DeserializeSeed, Deserializer, Visitor};
use triomphe::{Arc, HeaderSlice};

use crate::json::serialize::encode_str;

/// Uses [`compact_str`] to store
/// strings with length <= 24 bytes
/// on the stack. Stores larger
/// strings in a single inline
/// heap allocated string slice
/// containing both the
/// decoded and unescaped utf-8
/// form of the string, and
/// the original encoded and escaped
/// form encountered during deserialization.
/// By storing the latter, re-serialization
/// can use it directly and thus skip
/// re-encoding the rust representation.
/// Further, strings can be cached
/// in the [`StringPool`] so that
/// deserialization of json strings
/// can skip creating new [`FlowStr`]s
/// when the contents match
/// an already-allocated [`FlowStr`].
#[derive(Debug, Clone)]
pub enum FlowStr {
    /// Short text stored inline.
    Inline(compact_str::CompactString),
    /// Original text, UTF-8 JSON, and optional ASCII JSON in one allocation.
    /// The header holds the end offsets of the first two sections.
    Shared(Arc<HeaderSlice<[usize; 2], str>>),
}

/// The longest text held inline: what `CompactString` holds
/// without allocating.
const INLINE: usize = std::mem::size_of::<String>();

impl PartialEq for FlowStr {
    fn eq(&self, other: &Self) -> bool {
        matches!((self, other), (Self::Shared(a), Self::Shared(b)) if Arc::ptr_eq(a, b))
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
            Self::Shared(text) => &text.slice[..text.header[0]],
        }
    }

    /// Append a quoted JSON string, reusing the shared bytes when available.
    pub(crate) fn encode_json(&self, buf: &mut Vec<u8>, escape_non_ascii: bool) {
        match self {
            Self::Inline(text) => encode_str(buf, text.as_str(), escape_non_ascii),
            Self::Shared(text) => {
                let [text_end, utf8_end] = text.header;
                let bytes = text.slice.as_bytes();
                let json = if escape_non_ascii && utf8_end < bytes.len() {
                    &bytes[utf8_end..]
                } else {
                    &bytes[text_end..utf8_end]
                };
                buf.extend_from_slice(json);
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

        let mut bytes = Vec::with_capacity(text.len() * 2 + 2);
        bytes.extend_from_slice(text.as_bytes());
        encode_str(&mut bytes, text, false);
        let utf8_end = bytes.len();
        if !text.is_ascii() {
            encode_str(&mut bytes, text, true);
        }
        let contents = std::str::from_utf8(&bytes).expect("the text and JSON are valid UTF-8");
        Self::Shared(Arc::from_header_and_str([text.len(), utf8_end], contents))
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

/// Text shared within one input. Separate inputs never share
/// text.
#[derive(Debug, Default)]
pub struct StringPool {
    // Small inputs fit here, with no hash table to allocate.
    small: [Option<FlowStr>; 16],
    large: Option<HashSet<FlowStr, State>>,
}

impl StringPool {
    /// Reuse equal text, or allocate its first copy.
    pub fn intern(&mut self, text: &str) -> FlowStr {
        // Short text is inline: a copy costs no more than a
        // shared reference.
        if text.len() <= INLINE {
            return FlowStr::from(text);
        }
        if let Some(strings) = &mut self.large {
            return strings
                .get_or_insert_with(text, |text| FlowStr::from(text))
                .clone();
        }
        for entry in &mut self.small {
            match entry {
                Some(shared) if shared.as_str() == text => return shared.clone(),
                None => return entry.insert(FlowStr::from(text)).clone(),
                Some(_) => {}
            }
        }
        let mut strings = HashSet::with_capacity_and_hasher(self.small.len() * 2, State::default());
        strings.extend(self.small.iter_mut().filter_map(Option::take));
        self.large = Some(strings);
        self.intern(text)
    }
}

pub(crate) struct StringSeed<'a>(pub(crate) &'a mut StringPool);
impl<'de> DeserializeSeed<'de> for StringSeed<'_> {
    type Value = FlowStr;
    fn deserialize<D: Deserializer<'de>>(self, deserializer: D) -> Result<FlowStr, D::Error> {
        deserializer.deserialize_str(self)
    }
}
impl Visitor<'_> for StringSeed<'_> {
    type Value = FlowStr;
    fn expecting(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str("a string")
    }
    fn visit_str<E>(self, text: &str) -> Result<FlowStr, E> {
        Ok(self.0.intern(text))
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
        assert!(matches!(FlowStr::from(text + "!"), FlowStr::Shared(_)));
    }

    #[test]
    fn a_pool_keeps_shared_text_when_it_grows_beyond_small_inputs() {
        let text = "first text, longer than inline text";
        let mut pool = StringPool::default();
        let first = pool.intern(text);
        for i in 0..32 {
            pool.intern(&format!("key-{i}, longer than inline text"));
        }
        let again = pool.intern(text);
        drop(pool);
        assert!(std::ptr::eq(first.as_str(), again.as_str()));
        assert_eq!(again.as_str(), text);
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
    fn json_reuses_one_quoted_string_for_ascii_text() {
        let text = "\"".repeat(INLINE + 1);
        let flow_str = FlowStr::from(text.as_str());
        let FlowStr::Shared(shared) = &flow_str else {
            panic!("expected shared text");
        };
        let expected = serde_json::to_string(&text).unwrap();
        assert_eq!(shared.header, [text.len(), shared.slice.len()]);
        assert_eq!(&shared.slice[text.len()..], expected);
        for escape_non_ascii in [false, true] {
            let mut buf = Vec::new();
            flow_str.encode_json(&mut buf, escape_non_ascii);
            assert_eq!(buf, expected.as_bytes());
        }
    }

    #[test]
    fn parsed_keys_and_values_share_text_within_one_input() {
        let value: FlowValue = serde_json::from_str(
            r#"[{"repeated key, longer than inline text":"shared text, longer than inline"},{"repeated key, longer than inline text":"sh\u0061red text, longer than inline"}]"#,
        ).unwrap();
        let a = value[0].as_object().unwrap();
        let b = value[1].as_object().unwrap();
        let (ka, va) = a.iter().next().unwrap();
        let (kb, vb) = b.iter().next().unwrap();
        let key = ka.as_str();
        let original = va.as_str().unwrap();
        assert!(std::ptr::eq(key, kb.as_str()));
        assert!(std::ptr::eq(original, vb.as_str().unwrap()));
        let mut copied = value.clone();
        copied[0][key] = FlowValue::from("changed");
        assert_eq!(value[0][key].as_str(), Some(original));
        assert!(std::ptr::eq(original, copied[1][key].as_str().unwrap()));
    }
}
