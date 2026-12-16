"""Display metadata only. Storage and response filenames never use these labels."""

import os
import unicodedata


DOCUMENT_TYPES = ("Receipt", "Warranty Certificate", "Invoice", "Manual", "Other")
MAX_STEM_LENGTH = 120


class DocumentMetadataError(ValueError):
    """A user-facing validation error."""


def validate_document_type(value: str) -> str:
    if value not in DOCUMENT_TYPES:
        raise DocumentMetadataError("Choose a valid document type.")
    return value


def document_name_parts(document) -> tuple[str, str]:
    """The suffix always comes from the original name, including its case."""
    original, suffix = os.path.splitext(document["original_filename"])
    label = document["display_name"]
    return (label.removesuffix(suffix) if label else original), suffix


def validated_display_name(document, stem: str) -> str | None:
    if any(unicodedata.category(c) in {"Cc", "Cf", "Zl", "Zp"} for c in stem):
        raise DocumentMetadataError("Document names cannot contain control characters.")
    stem = stem.strip()
    if not stem or stem in {".", ".."} or any(c in stem for c in "/\\:"):
        raise DocumentMetadataError("Enter a document name without a path.")
    current, suffix = document_name_parts(document)
    # A legacy filename may exceed today's limit. Keep type-only edits possible.
    if len(stem) > MAX_STEM_LENGTH and stem != current:
        raise DocumentMetadataError(f"Use at most {MAX_STEM_LENGTH} characters before the extension.")
    name = stem + suffix
    return None if name == document["original_filename"] else name
