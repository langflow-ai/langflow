//! JSON text → [`FlowValue`], through `serde_json`.

use std::fmt;

use serde::de::{Deserialize, DeserializeSeed, Deserializer, MapAccess, SeqAccess, Visitor};

use super::KeyValuePair;
use super::{FlowObject, FlowString, FlowValue, Interner};

impl<'de> Deserialize<'de> for FlowValue {
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<FlowValue, D::Error> {
        let mut builder = Builder::default();
        deserializer.deserialize_any(FlowValueVisitor(&mut builder))
    }
}

/// Reads a JSON string as a [`FlowString`] shared through an [`Interner`].
#[derive(Debug)]
pub struct StringSeed<'a>(pub &'a mut Interner);
impl<'de> DeserializeSeed<'de> for StringSeed<'_> {
    type Value = FlowString;
    fn deserialize<D: Deserializer<'de>>(self, deserializer: D) -> Result<FlowString, D::Error> {
        deserializer.deserialize_str(self)
    }
}
impl Visitor<'_> for StringSeed<'_> {
    type Value = FlowString;
    fn expecting(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str("a string")
    }
    fn visit_str<E>(self, text: &str) -> Result<FlowString, E> {
        Ok(self.0.intern(text))
    }
}

/// The stacks of members and items that a parse holds for open
/// objects and arrays. Closing either moves its members or
/// items into the finished value.
#[derive(Debug, Default)]
pub struct Builder {
    /// Interned keys and string values shared by this input.
    pub strings: Interner,
    pairs: Vec<KeyValuePair>,
    items: Vec<FlowValue>,
}

/// Builds a [`FlowValue`] with a [`Builder`]. The values of one
/// input share a builder, so they share its string pool.
#[derive(Debug)]
pub struct FlowValueVisitor<'b>(pub &'b mut Builder);

impl<'de> DeserializeSeed<'de> for FlowValueVisitor<'_> {
    type Value = FlowValue;

    fn deserialize<D: Deserializer<'de>>(self, deserializer: D) -> Result<FlowValue, D::Error> {
        deserializer.deserialize_any(self)
    }
}

impl<'de> Visitor<'de> for FlowValueVisitor<'_> {
    type Value = FlowValue;

    fn expecting(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str("a JSON value")
    }

    fn visit_bool<E>(self, flag: bool) -> Result<FlowValue, E> {
        Ok(FlowValue::Bool(flag))
    }

    fn visit_i64<E>(self, int: i64) -> Result<FlowValue, E> {
        Ok(FlowValue::Number(int.into()))
    }

    fn visit_u64<E>(self, int: u64) -> Result<FlowValue, E> {
        Ok(FlowValue::Number(int.into()))
    }

    fn visit_f64<E>(self, float: f64) -> Result<FlowValue, E> {
        Ok(FlowValue::from(float))
    }

    fn visit_str<E>(self, text: &str) -> Result<FlowValue, E> {
        Ok(FlowValue::String(self.0.strings.intern(text)))
    }

    fn visit_string<E>(self, text: String) -> Result<FlowValue, E> {
        Ok(FlowValue::String(self.0.strings.intern(&text)))
    }

    fn visit_unit<E>(self) -> Result<FlowValue, E> {
        Ok(FlowValue::Null)
    }

    fn visit_none<E>(self) -> Result<FlowValue, E> {
        Ok(FlowValue::Null)
    }

    fn visit_some<D: Deserializer<'de>>(self, deserializer: D) -> Result<FlowValue, D::Error> {
        deserializer.deserialize_any(self)
    }

    fn visit_seq<A: SeqAccess<'de>>(self, mut seq: A) -> Result<FlowValue, A::Error> {
        let builder = self.0;
        let start = builder.items.len();
        while let Some(item) = seq.next_element_seed(FlowValueVisitor(&mut *builder))? {
            builder.items.push(item);
        }
        Ok(builder.items.drain(start..).collect())
    }

    fn visit_map<A: MapAccess<'de>>(self, mut access: A) -> Result<FlowValue, A::Error> {
        let builder = self.0;
        let start = builder.pairs.len();
        while let Some(key) = access.next_key_seed(StringSeed(&mut builder.strings))? {
            let value = access.next_value_seed(FlowValueVisitor(&mut *builder))?;
            builder.pairs.push((key, value));
        }
        Ok(FlowValue::Object(FlowObject::from_pairs(
            builder.pairs.drain(start..),
        )))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn parse(text: &str) -> FlowValue {
        serde_json::from_str(text).unwrap()
    }

    #[test]
    fn json_text_reads_back_as_written() {
        let text = r#"{"x":[null,true,"é",{"k":-3}],"y":2.5}"#;
        assert_eq!(parse(text).to_string(), text);
    }

    #[test]
    fn parsed_keys_and_values_share_text_within_one_input() {
        let value: FlowValue = serde_json::from_str(
            r#"[{"repeated key, longer than inline text":"shared text, longer than inline"},{"repeated key, longer than inline text":"sh\u0061red text, longer than inline"}]"#,
        ).unwrap();
        let items = value.as_array().unwrap();
        let a = items[0].as_object().unwrap();
        let b = items[1].as_object().unwrap();
        let (ka, va) = a.iter().next().unwrap();
        let (kb, vb) = b.iter().next().unwrap();
        let key = ka.as_str();
        let original = va.as_str().unwrap();
        assert!(std::ptr::eq(key, kb.as_str()));
        assert!(std::ptr::eq(original, vb.as_str().unwrap()));
        let mut copied = value.clone();
        let copied = copied.as_array_mut().unwrap();
        copied[0]
            .as_object_mut()
            .unwrap()
            .insert(key.into(), FlowValue::from("changed"));
        assert_eq!(a[key].as_str(), Some(original));
        assert!(std::ptr::eq(
            original,
            copied[1].as_object().unwrap()[key].as_str().unwrap()
        ));
    }
}
