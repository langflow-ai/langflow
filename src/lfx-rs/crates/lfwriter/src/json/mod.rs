//! The JSON value the engine holds, and its text.

pub(crate) mod deserialize;
pub(crate) mod pointer;
pub(crate) mod serialize;

pub use deserialize::from_str;
pub use serialize::to_string;

pub use crate::types::{FlowNumber, FlowObject, FlowString, FlowValue, Interner};
#[cfg(feature = "bindings")]
pub(crate) use deserialize::{Builder, FlowValueVisitor};
