"""Document upload validation, storage, and Flask blueprint (SCRUM-18).

Designed to be registered cleanly into ``app.py`` during integration (SCRUM-29)
without modifying shared files or duplicating routes owned by Developers 1-4.
"""

from __future__ import annotations

from contextlib import contextmanager
import logging
from pathlib import Path
import sqlite3
import uuid

from flask import Blueprint, current_app, jsonify, redirect, request
from werkzeug.datastructures import FileStorage
from werkzeug.utils import secure_filename

import database
from auth import current_user_id
from document_metadata import DocumentMetadataError, validate_document_type

ROOT = Path(__file__).resolve().parent
DEFAULT_UPLOAD_FOLDER = ROOT / "uploads"
DEFAULT_MAX_BYTES = 5 * 1024 * 1024  # Matches app.py MAX_CONTENT_LENGTH (5 MB)

EXTENSION_MIME_MAP = {
    "pdf": "application/pdf",
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "webp": "image/webp",
}
ALLOWED_EXTENSIONS = frozenset(EXTENSION_MIME_MAP.keys())

document_upload_bp = Blueprint("document_upload", __name__)


class DocumentUploadError(ValueError):
    """Validation or lookup error raised when handling an uploaded document."""

    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.status_code = status_code


def submitted_document_type(default: str) -> str:
    values = request.form.getlist("document_type")
    if not values:
        return default
    if len(values) != 1:
        raise DocumentUploadError("Choose one document type.")
    try:
        return validate_document_type(values[0])
    except DocumentMetadataError as exc:
        raise DocumentUploadError(str(exc)) from exc


def _resolve_upload_folder(upload_folder: str | Path | None = None) -> Path:
    if upload_folder is not None:
        return Path(upload_folder)
    try:
        configured = current_app.config.get("UPLOAD_FOLDER")
        if configured:
            return Path(configured)
    except RuntimeError:
        pass
    return DEFAULT_UPLOAD_FOLDER


def _resolve_max_bytes(max_bytes: int | None = None) -> int:
    if max_bytes is not None:
        return max_bytes
    try:
        configured = current_app.config.get("MAX_CONTENT_LENGTH")
        if isinstance(configured, int) and configured > 0:
            return configured
    except RuntimeError:
        pass
    return DEFAULT_MAX_BYTES


def format_size_limit(limit: int) -> str:
    """Return a human-readable file size limit string."""
    if limit % (1024 * 1024) == 0:
        return f"{limit // (1024 * 1024)} MB"
    return f"{limit} bytes"


def wants_json_response() -> bool:
    """True when the caller explicitly prefers a JSON response over HTML."""
    return (
        request.accept_mimetypes.best == "application/json"
        or request.args.get("format") == "json"
    )


def _extract_extension(filename: str) -> str:
    if "." not in filename:
        return ""
    return filename.rsplit(".", 1)[1].lower()


def _resolve_mime_type(ext: str, reported_mime: str | None) -> str:
    expected_mime = EXTENSION_MIME_MAP[ext]
    cleaned = (reported_mime or "").split(";", 1)[0].strip().lower()
    if not cleaned or cleaned == "application/octet-stream":
        return expected_mime
    if ext in {"jpg", "jpeg"} and cleaned in {"image/jpeg", "image/jpg"}:
        return "image/jpeg"
    if cleaned != expected_mime:
        raise DocumentUploadError(
            f"Unsupported or mismatched MIME type '{cleaned}' for .{ext} file.",
            status_code=415,
        )
    return expected_mime


def _measure_stream_size(file_storage: FileStorage) -> int:
    stream = file_storage.stream
    current_pos = stream.tell()
    stream.seek(0, 2)
    size = stream.tell()
    stream.seek(current_pos)
    return size


@contextmanager
def store_document_file(
    file_storage: FileStorage | None,
    upload_folder: str | Path | None = None,
    max_bytes: int | None = None,
):
    """Keep the new file only if writing it and committing its metadata succeed."""
    if file_storage is None or not file_storage.filename:
        raise DocumentUploadError("No document file was provided.", status_code=400)

    safe_original = secure_filename(file_storage.filename)
    if not safe_original:
        raise DocumentUploadError("Invalid document filename.", status_code=400)

    ext = _extract_extension(safe_original)
    if ext not in ALLOWED_EXTENSIONS:
        allowed = ", ".join(sorted(ALLOWED_EXTENSIONS))
        raise DocumentUploadError(
            f"Unsupported file type. Allowed types: {allowed}.",
            status_code=415,
        )

    mime_type = _resolve_mime_type(ext, file_storage.mimetype)

    size_bytes = _measure_stream_size(file_storage)
    if size_bytes == 0:
        raise DocumentUploadError("Uploaded document file is empty.", status_code=400)

    limit = _resolve_max_bytes(max_bytes)
    if size_bytes > limit:
        raise DocumentUploadError(
            f"Document is too large. Maximum allowed file size is {format_size_limit(limit)}.",
            status_code=413,
        )

    target_dir = _resolve_upload_folder(upload_folder)
    target_dir.mkdir(parents=True, exist_ok=True)

    stored_filename = f"{uuid.uuid4().hex}.{ext}"
    destination = target_dir / stored_filename
    # Exclusive creation keeps cleanup from ever targeting a pre-existing file.
    output = destination.open("xb")
    try:
        with output:
            file_storage.stream.seek(0)
            file_storage.save(output)
        yield {
            "original_filename": safe_original,
            "stored_filename": stored_filename,
            "mime_type": mime_type,
        }
    except Exception:
        try:
            destination.unlink(missing_ok=True)
        except OSError:
            logging.getLogger(__name__).exception("Could not remove incomplete document %s", stored_filename)
        raise


def save_uploaded_document(
    purchase_id: int,
    file_storage: FileStorage | None,
    upload_folder: str | Path | None = None,
    max_bytes: int | None = None,
    *,
    user_id: int | None = None,
    document_type: str = "Other",
) -> dict:
    """Validate an uploaded receipt/warranty file, save it to disk, and log it in SQLite."""
    if user_id is not None:
        with store_document_file(file_storage, upload_folder, max_bytes) as metadata:
            metadata["document_type"] = document_type
            document = database.create_document_for_user(purchase_id, user_id, metadata)
            if document is None:
                # Raising inside the context removes just this request's new file.
                raise DocumentUploadError("Purchase not found.", status_code=404)
            return document

    # The standalone blueprint can still work with its original unowned records.
    purchase = database.get_purchase(purchase_id)
    if purchase is None or purchase["user_id"] is not None or purchase["deleted_at"] is not None:
        raise DocumentUploadError("Purchase not found.", status_code=404)

    with store_document_file(file_storage, upload_folder, max_bytes) as metadata:
        doc_id = database.create_document({
            **metadata, "purchase_id": purchase_id, "document_type": document_type,
        })

    document = database.get_document(doc_id)
    assert document is not None
    return document


@document_upload_bp.post("/items/<int:purchase_id>/documents")
def upload_document(purchase_id: int):
    """Handle multipart document upload for a specific purchase."""
    uploaded_file = request.files.get("document") or request.files.get("file")
    try:
        document = save_uploaded_document(
            purchase_id, uploaded_file, user_id=current_user_id(),
            document_type=submitted_document_type("Other"),
        )
    except DocumentUploadError as exc:
        return _upload_error(purchase_id, str(exc), exc.status_code)
    except (OSError, sqlite3.Error):
        current_app.logger.error("Failed to save document for purchase %s", purchase_id)
        return _upload_error(purchase_id, "Could not save the document. Please try again.", 503)

    if wants_json_response():
        return jsonify(document), 201
    return redirect(f"/items/{purchase_id}", code=303)


def _upload_error(purchase_id, message, status):
    renderer = current_app.config.get("RENDER_ITEM_UPLOAD_ERROR")
    if not wants_json_response() and callable(renderer):
        return renderer(purchase_id, upload_error=message, status=status)
    return jsonify({"error": message}), status
