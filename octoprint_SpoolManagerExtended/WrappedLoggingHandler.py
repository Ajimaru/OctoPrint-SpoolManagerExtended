"""Logging handler that forwards records to another logger (SQL logging)."""

from logging import StreamHandler


# Used for SQL-Logging
class WrappedLoggingHandler(StreamHandler):
    """Stream handler that logs every record as debug message to a wrapped logger."""

    def __init__(self, wrappedLogger):
        StreamHandler.__init__(self)
        self.wrappedLogger = wrappedLogger

    def emit(self, record):
        """Log the formatted record to the wrapped logger at debug level."""
        msg = self.format(record)
        self.wrappedLogger.debug(msg)  # this is it!!!!

    # self.wrappedLogger.handle(record)
