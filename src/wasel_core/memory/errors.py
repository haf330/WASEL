"""Storage failures every store raises and every workflow may catch, whatever the database."""


class MemoryFailure(RuntimeError):
    code = "memory_failure"


class MemoryUnavailable(MemoryFailure):
    code = "temporarily_unavailable"


class InvalidMemory(MemoryFailure):
    code = "invalid_stored_data"


class MemoryConflict(MemoryFailure):
    code = "conflict"


class MemoryNotFound(MemoryFailure):
    code = "not_found"


class UnknownCommit(MemoryFailure):
    code = "unknown"
