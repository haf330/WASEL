"""Company-independent values shared by domain contracts."""

from enum import StrEnum


class Currency(StrEnum):
    USD = "USD"
    LBP = "LBP"


class ParcelService(StrEnum):
    NORMAL = "normal"
    BULKY_HEAVY = "bulky_heavy"
    UNKNOWN = "unknown"


class EntryMode(StrEnum):
    MERCHANT = "merchant"
    DATA_ENTRY = "data_entry"


class SourceChannel(StrEnum):
    WHATSAPP = "whatsapp"
    PORTAL = "portal"
    WAREHOUSE_ENTRY = "warehouse_entry"


class DefaultSource(StrEnum):
    MERCHANT = "merchant"
    COMPANY = "company"


class AccountContextStatus(StrEnum):
    READY = "ready"
    MERCHANT_SELECTION_REQUIRED = "merchant_selection_required"
    UNRECOGNIZED_SENDER = "unrecognized_sender"
    ACCESS_DENIED = "access_denied"
    TEMPORARILY_UNAVAILABLE = "temporarily_unavailable"
    INVALID_COMPANY_DATA = "invalid_company_data"


class GeoResolutionStatus(StrEnum):
    RESOLVED = "resolved"
    UNRESOLVED = "unresolved"
    FAILED = "failed"


class GeoResolutionReason(StrEnum):
    EVALUATION_INCOMPLETE = "evaluation_incomplete"
    INSUFFICIENT_ADDRESS = "insufficient_address"
    AMBIGUOUS_DESTINATION = "ambiguous_destination"
    CONFLICTING_EVIDENCE = "conflicting_evidence"
    MISSING_MAPPING = "missing_mapping"
    OUTSIDE_COVERAGE = "outside_coverage"
    PROVIDER_UNAVAILABLE = "provider_unavailable"
    LOOKUP_ERROR = "lookup_error"


class SubmissionStatus(StrEnum):
    NOT_ATTEMPTED = "not_attempted"
    PENDING = "pending"
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    FAILED = "failed"
    UNKNOWN = "unknown"


class CompanyOrderRejectionKind(StrEnum):
    INVALID_INPUT = "invalid_input"
    ACCESS_DENIED = "access_denied"


class CompanyOrderLookupStatus(StrEnum):
    FOUND = "found"
    NOT_CREATED = "not_created"
    INCONCLUSIVE = "inconclusive"
    ACCESS_DENIED = "access_denied"
    TEMPORARILY_UNAVAILABLE = "temporarily_unavailable"
    INVALID_COMPANY_DATA = "invalid_company_data"


class CompanyValidationSeverity(StrEnum):
    ERROR = "error"
    WARNING = "warning"


class CompanyValidationStatus(StrEnum):
    COMPLETED = "completed"
    INCOMPLETE = "incomplete"
    ACCESS_DENIED = "access_denied"
    TEMPORARILY_UNAVAILABLE = "temporarily_unavailable"
    INVALID_COMPANY_DATA = "invalid_company_data"


class GeoEvidenceStatus(StrEnum):
    COMPLETED = "completed"
    INCOMPLETE = "incomplete"
    UNSUPPORTED_INPUT = "unsupported_input"
    TEMPORARILY_UNAVAILABLE = "temporarily_unavailable"
    INVALID_PROVIDER_DATA = "invalid_provider_data"


class OrderCaseLoadStatus(StrEnum):
    FOUND = "found"
    NOT_FOUND = "not_found"
    TEMPORARILY_UNAVAILABLE = "temporarily_unavailable"
    INVALID_STORED_DATA = "invalid_stored_data"


class OrderCaseWriteStatus(StrEnum):
    SAVED = "saved"
    ALREADY_EXISTS = "already_exists"
    NOT_FOUND = "not_found"
    REVISION_CONFLICT = "revision_conflict"
    TEMPORARILY_UNAVAILABLE = "temporarily_unavailable"
    INVALID_STORED_DATA = "invalid_stored_data"
    UNKNOWN = "unknown"
