//! Flow values and their JSON representation.

pub mod deserialize;
pub mod serialize;

mod as_key;
mod flow_number;
mod flow_object;
mod flow_string;
mod flow_value;
mod intern;

pub use as_key::AsKey;
pub use flow_number::FlowNumber;
pub use flow_object::FlowObject;
use flow_object::KeyValuePair;
pub use flow_string::FlowString;
pub use flow_value::FlowValue;
pub use intern::Interner;
