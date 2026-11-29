//! String encoding for UTF-8 and ASCII JSON.

use std::io::{self, Write};

use serde::Serialize;
use serde_json::ser::{CompactFormatter, Formatter};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum Format {
    /// Preserve JSON compatible characters.
    Utf8,
    /// Escape non-ASCII characters as well as required JSON escapes.
    Ascii,
}

impl Format {
    /// Append a quoted JSON string.
    pub(crate) fn encode_str(self, buf: &mut Vec<u8>, text: &str) {
        buf.reserve(text.len() + 2);
        text.serialize(&mut serde_json::Serializer::with_formatter(buf, self))
            .expect("writing JSON to a Vec cannot fail");
    }
}

impl Formatter for Format {
    fn write_string_fragment<W: Write + ?Sized>(
        &mut self,
        writer: &mut W,
        fragment: &str,
    ) -> io::Result<()> {
        if *self == Self::Utf8 || fragment.is_ascii() {
            return CompactFormatter.write_string_fragment(writer, fragment);
        }

        let bytes = fragment.as_bytes();
        let mut start = 0;
        for (index, character) in fragment.char_indices().filter(|(_, c)| !c.is_ascii()) {
            writer.write_all(&bytes[start..index])?;
            // A character above U+FFFF needs two UTF-16 escape sequences.
            for unit in character.encode_utf16(&mut [0; 2]) {
                write!(writer, "\\u{unit:04x}")?;
            }
            start = index + character.len_utf8();
        }
        writer.write_all(&bytes[start..])
    }
}
