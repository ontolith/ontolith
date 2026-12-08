"""Storage layer and backend abstractions."""

from ontolith.store.base import (
    DEFAULT_NAMESPACE,
    VECTOR_SCOPES,
    FingerprintedVectorBackend,
    StorageBackend,
)
from ontolith.store.redaction import (
    ErasureCounts,
    ProposalRedaction,
    RedactionBackend,
    RedactionPlan,
)

__all__ = [
    "StorageBackend",
    "FingerprintedVectorBackend",
    "RedactionBackend",
    "RedactionPlan",
    "ProposalRedaction",
    "ErasureCounts",
    "VECTOR_SCOPES",
    "DEFAULT_NAMESPACE",
]
