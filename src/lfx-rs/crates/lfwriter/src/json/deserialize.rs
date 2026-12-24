//! JSON text → [`FlowValue`], through `serde_json`.

use std::fmt;

use serde::de::{DeserializeSeed, Deserializer, MapAccess, SeqAccess, Visitor};

use crate::json::{FlowObject, FlowString, FlowValue, Interner};
/// Parse one JSON value, sharing strings across the input.
///
/// # Errors
/// Returns the parser error for invalid JSON or trailing data.
pub fn from_str(text: &str) -> serde_json::Result<FlowValue> {
    let mut parser = serde_json::Deserializer::from_str(text);
    let value = FlowValueVisitor(&mut Builder::default()).deserialize(&mut parser)?;
    parser.end()?;
    Ok(value)
}

/// Reads a JSON string as a [`FlowString`] shared through a [`Interner`].
pub(crate) struct StringSeed<'a>(pub(crate) &'a mut Interner);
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
pub(crate) struct Builder {
    pub(crate) strings: Interner,
    pairs: Vec<(FlowString, FlowValue)>,
    items: Vec<FlowValue>,
}

/// Builds an [`FlowValue`] with a [`Builder`]. The values of one
/// input share a builder, so they share its string pool.
pub(crate) struct FlowValueVisitor<'b>(pub(crate) &'b mut Builder);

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

    #[test]
    fn json_text_reads_back_as_written() {
        let text = r#"{"x":[null,true,"é",{"k":-3}],"y":2.5}"#;
        assert_eq!(crate::json::to_string(&from_str(text).unwrap()), text);
    }

    #[test]
    fn parsing_accepts_trailing_space_but_rejects_a_second_value() {
        assert_eq!(from_str("1  ").unwrap(), FlowValue::from(1_i64));
        assert!(from_str("1 2").is_err());
    }

    #[test]
    fn repeated_keys_keep_their_position_and_take_the_last_value() {
        let value = from_str(r#"{"b":1,"a":2,"b":3}"#).unwrap();
        assert_eq!(crate::json::to_string(&value), r#"{"b":3,"a":2}"#);
    }

    #[test]
    fn objects_round_trip_after_promotion_to_a_map() {
        for size in [1_usize, 4, 8, 9, 32, 33, 40] {
            let map = (0..size)
                .map(|i| (format!("k{i}").into(), FlowValue::from(i)))
                .collect();
            let value = FlowValue::Object(map);
            assert_eq!(from_str(&crate::json::to_string(&value)).unwrap(), value);
        }
    }

    #[test]
    fn parsed_keys_and_values_share_text_within_one_input() {
        let value = from_str(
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
