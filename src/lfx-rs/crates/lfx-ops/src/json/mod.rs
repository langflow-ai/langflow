//! The JSON value the engine holds, and its text.

pub(crate) mod deserialize;
pub(crate) mod pointer;
pub(crate) mod serialize;

pub use crate::types::{FlowObj, FlowStr, FlowValue, FlowValueIndex, Interner, NotANumber, Number};
#[cfg(feature = "bindings")]
pub(crate) use deserialize::{Builder, FlowValueVisitor};
