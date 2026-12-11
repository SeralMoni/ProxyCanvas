from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

from flask import Blueprint, jsonify, request, send_file

import config
from services import reference_library
from services.reference_inputs import import_remote_reference_asset


references_bp = Blueprint("references", __name__)


@references_bp.route("/api/reference-images", methods=["POST"])
def upload_reference_image():
    try:
        if "file" in request.files:
            file = request.files["file"]
            data = file.read()
            asset = reference_library.save_reference_file(
                data,
                filename=file.filename or "reference.png",
                content_type=file.content_type or "image/png",
                new_entry=True,
            )
            return jsonify({"success": True, "data": asset.to_dict()})

        payload = request.get_json(silent=True) or {}
        url = str(payload.get("url") or "").strip() if isinstance(payload, dict) else ""
        if url.startswith(("http://", "https://")):
            asset = import_remote_reference_asset(url, timeout=60, name=payload.get("name"), new_entry=True)
            return jsonify({"success": True, "data": asset.to_dict()})

        return jsonify({"success": False, "error": {"message": "No file or URL provided"}}), 400
    except Exception as exc:
        return jsonify({"success": False, "error": {"message": str(exc)}}), 500


@references_bp.route("/api/reference-images", methods=["GET"])
def list_reference_images():
    try:
        limit = _clamp_int(request.args.get("limit"), default=120, minimum=1, maximum=500)
        offset = _clamp_int(request.args.get("offset"), default=0, minimum=0, maximum=1_000_000)
        before = request.args.get("before", type=int)
        refs = reference_library.list_references(limit=limit + 1, offset=offset, before=before)
        return jsonify({"success": True, "data": refs[:limit], "has_more": len(refs) > limit,
                        "total": reference_library.count_references()})
    except Exception as exc:
        return jsonify({"success": False, "error": {"message": str(exc)}}), 500


@references_bp.route("/api/reference-images/<ref_id>", methods=["GET"])
def serve_reference_image(ref_id: str):
    try:
        asset = reference_library.get_reference(ref_id)
        if not asset.path.exists():
            return jsonify({"success": False, "error": {"message": "Reference image not found"}}), 404
        return send_file(asset.path, mimetype=asset.content_type, max_age=60 * 60 * 24, conditional=True)
    except FileNotFoundError:
        return jsonify({"success": False, "error": {"message": "Reference image not found"}}), 404
    except Exception as exc:
        return jsonify({"success": False, "error": {"message": str(exc)}}), 500


@references_bp.route("/api/reference-images/<ref_id>/thumbnail", methods=["GET"])
def serve_reference_thumbnail(ref_id: str):
    try:
        width = _clamp_int(request.args.get("w"), default=512, minimum=128, maximum=1536)
        quality = _clamp_int(request.args.get("q"), default=82, minimum=45, maximum=92)
        path = reference_library.thumbnail_path(ref_id, width=width, quality=quality)
        return send_file(path, mimetype="image/webp", max_age=60 * 60 * 24 * 30, conditional=True)
    except FileNotFoundError:
        return jsonify({"success": False, "error": {"message": "Reference image not found"}}), 404
    except Exception as exc:
        return jsonify({"success": False, "error": {"message": str(exc)}}), 500


@references_bp.route("/api/reference-images/<ref_id>", methods=["DELETE"])
def delete_reference_image(ref_id: str):
    try:
        entry_id = request.args.get("entry_id", type=int)
        if "entry_id" in request.args and (entry_id is None or entry_id < 1):
            return jsonify({"success": False, "error": {"message": "Invalid reference entry"}}), 400
        reference_library.delete_reference(ref_id, entry_id=entry_id, in_use=_is_reference_used_by_active_job,
                                           used_in_history=_is_reference_used_in_history)
        return jsonify({"success": True})
    except reference_library.ReferenceInUseError as exc:
        return jsonify({"success": False, "error": {"message": str(exc)}}), 409
    except FileNotFoundError:
        return jsonify({"success": False, "error": {"message": "Reference image not found"}}), 404
    except Exception as exc:
        return jsonify({"success": False, "error": {"message": str(exc)}}), 500


def _clamp_int(value, *, default: int, minimum: int, maximum: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        parsed = default
    return max(minimum, min(maximum, parsed))


def _is_reference_used_by_active_job(ref_id: str) -> bool:
    return _has_reference(config.JOBS_DB_PATH, """
        SELECT input_images_json FROM jobs
        WHERE status IN ('queued', 'submitting', 'running', 'saving') AND instr(lower(input_images_json), ?) > 0
    """, ref_id)


def _is_reference_used_in_history(ref_id: str) -> bool:
    return _has_reference(config.JOBS_DB_PATH, """
        SELECT input_images_json FROM jobs WHERE instr(lower(input_images_json), ?) > 0
    """, ref_id) or _has_reference(config.GALLERY_DB_PATH, """
        SELECT extra_json FROM gallery_images WHERE instr(lower(extra_json), ?) > 0
    """, ref_id, field="inputImages")


def _has_reference(db_path: str, query: str, ref_id: str, *, field: str | None = None) -> bool:
    path = Path(db_path)
    if not path.exists():
        return False
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as connection:
        for (raw,) in connection.execute(query, (ref_id,)):
            try:
                data = json.loads(raw)
            except (TypeError, ValueError):
                # The candidate contains this ID, so keep the asset if its record is unreadable.
                return True
            images = data.get(field) if field and isinstance(data, dict) else data
            if _images_contain_ref(images, ref_id):
                return True
    return False


def _images_contain_ref(images, ref_id: str) -> bool:
    if not isinstance(images, list):
        return False
    for item in images:
        if isinstance(item, dict):
            if str(item.get("ref_id") or "").strip().lower() == ref_id:
                return True
            if any(reference_library.ref_id_from_url(item.get(key)) == ref_id for key in ("url", "public_url")):
                return True
        elif isinstance(item, str) and reference_library.ref_id_from_url(item) == ref_id:
            return True
    return False
