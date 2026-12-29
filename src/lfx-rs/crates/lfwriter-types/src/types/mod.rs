//! Values in a flow graph.

mod flow_number;
mod flow_object;
mod flow_string;
mod flow_value;
mod intern;

pub use flow_number::FlowNumber;
pub use flow_object::FlowObject;
pub use flow_string::FlowString;
pub use flow_value::FlowArray;
pub use flow_value::FlowValue;
pub use intern::Interner;
