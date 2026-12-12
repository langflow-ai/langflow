from lfx.exceptions import component as _component

from langflow.schema.properties import Source

ComponentBuildError = _component.ComponentBuildError


class StreamingError(Exception):
    def __init__(self, cause: Exception, source: Source):
        self.cause = cause
        self.source = source
        super().__init__(cause)
