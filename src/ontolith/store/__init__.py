"""Storage layer and backend abstractions."""

from ontolith.store.base import (
    DEFAULT_NAMESPACE,
    VECTOR_SCOPES,
    BulkEntityBackend,
    FingerprintedVectorBackend,
    StorageBackend,
    VectorDeleteBackend,
)
from ontolith.store.redaction import (
    ErasureCounts,
    ProposalRedaction,
    RedactionBackend,
    RedactionPlan,
)

__all__ = [
    "StorageBackend",
    "BulkEntityBackend",
    "FingerprintedVectorBackend",
    "VectorDeleteBackend",
    "RedactionBackend",
    "RedactionPlan",
    "ProposalRedaction",
    "ErasureCounts",
    "VECTOR_SCOPES",
    "DEFAULT_NAMESPACE",
]
