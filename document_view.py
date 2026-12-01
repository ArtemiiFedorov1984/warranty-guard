"""Document listing, safe file viewing, and download blueprint (SCRUM-19).

Designed to be registered cleanly into ``app.py`` during integration (SCRUM-29)
without modifying shared files or duplicating routes owned by Developers 1-4.
"""

from __future__ import annotations

from pathlib import Path

from flask import Blueprint, current_app, jsonify, render_template, request, send_from_directory

import database

ROOT = Path(__file__).resolve().parent

document_view_bp = Blueprint("document_view", __name__, template_folder="templates")


class DocumentNotFoundError(LookupError):
    """Raised when a requested purchase, document record, or stored file is missing."""

    status_code = 404


def _resolve_upload_folder(upload_folder: str | Path | None = None) -> Path:
    if upload_folder is not None:
        return Path(upload_folder)
    try:
        configured = current_app.config.get("UPLOAD_FOLDER")
        if configured:
            return Path(configured)
    except RuntimeError:
        pass
    return ROOT / "uploads"


def list_purchase_documents(purchase_id: int) -> list[dict]:
    """Return attached document metadata for a purchase, or raise 404 if unknown."""
    if database.get_purchase(purchase_id) is None:
        raise DocumentNotFoundError("Purchase not found.")
    return database.list_documents(purchase_id)


def resolve_document_file(
    doc_id: int,
    upload_folder: str | Path | None = None,
) -> tuple[dict, Path, str]:
    """Locate a document record and verify its file safely exists inside upload storage."""
    doc = database.get_document(doc_id)
    if doc is None:
        raise DocumentNotFoundError("Document not found.")

    upload_dir = _resolve_upload_folder(upload_folder).resolve()
    stored_filename = doc["stored_filename"]
    candidate = (upload_dir / stored_filename).resolve()

    if not candidate.is_relative_to(upload_dir) or not candidate.is_file():
        raise DocumentNotFoundError("Document file is missing from storage.")

    return doc, upload_dir, stored_filename


@document_view_bp.get("/items/<int:purchase_id>/documents")
def list_documents_for_item(purchase_id: int):
    """List documents attached to a purchase as JSON or an HTML fragment."""
    try:
        docs = list_purchase_documents(purchase_id)
    except DocumentNotFoundError as exc:
        return jsonify({"error": str(exc)}), exc.status_code

    if request.args.get("format") == "html":
        return render_template("_documents_list.html", documents=docs, purchase_id=purchase_id)
    return jsonify({"purchase_id": purchase_id, "documents": docs}), 200


@document_view_bp.get("/documents/<int:doc_id>")
def view_document(doc_id: int):
    """Serve a stored receipt/warranty file inline or as an attachment (?download=1)."""
    try:
        doc, upload_dir, stored_filename = resolve_document_file(doc_id)
    except DocumentNotFoundError as exc:
        return jsonify({"error": str(exc)}), exc.status_code

    as_attachment = request.args.get("download") in {"1", "true", "yes"}
    response = send_from_directory(
        directory=upload_dir,
        path=stored_filename,
        mimetype=doc.get("mime_type") or None,
        as_attachment=as_attachment,
        download_name=doc["original_filename"],
    )
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response
