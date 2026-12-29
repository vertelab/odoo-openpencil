# -*- coding: utf-8 -*-
# Copyright (C) 2026 Vertel Sverige AB
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
"""The HTTP surface OpenPencil talks to.

Five routes, all under ``/openpencil/``:

    GET  /openpencil/documents?project=<id>        JSON list of the project's designs
    POST /openpencil/documents                     create a new empty .fig
    GET  /openpencil/document/<id>.fig             the current bytes (or ?version=N)
    PUT  /openpencil/document/<id>.fig             save, guarded by If-Match
    GET  /openpencil/share/<id>.fig?token=<token>  a token-shared read link

The first four authenticate with ``auth="bearer"``: an API key
(``Authorization: Bearer …``) makes the request run as the key's owner, so
the same ``ir.rule`` and ``dms.access.group`` decide as in the web client.
That is also what Odoo's bearer method does for a browser session without the
header (it demands the ``Sec-*`` headers a cross-site request cannot forge),
so no second authentication path is written here.

Authorization is **not** in this file either: the decisions live on
``dms.file`` (``_openpencil_check_access``, ``_save_document``, …) where they
can be tested without an HTTP client. What is left here is the shape of the
request and the shape of the answer.
"""

from odoo import http
from odoo.http import content_disposition, request

from ..models.dms_file import OPENPENCIL_EXTENSION
from ..models.openpencil_error import OpenPencilError

#: What the browser editor's link parser accepts, and what a .fig archive is.
FIG_MIMETYPE = "application/octet-stream"


def _error_response(error):
    """Turn a model-layer refusal into the JSON answer for it."""
    return request.make_json_response(
        {"error": error.code}, status=error.status
    )


def _get_design(doc_id):
    """Return the ``dms.file`` named by ``doc_id``, or raise 404.

    Existence and extension are read with sudo so that a document the caller
    may not see is indistinguishable from one that does not exist. Reading
    them as the caller would raise ``AccessError`` first (the rules filter
    the record away, not just the bytes), which Odoo turns into a 403 — and
    that would tell an outsider that a document with this id is there. The
    rights are checked afterwards, by the model, and answer 404 for a
    refused read.
    """
    dms_file = request.env["dms.file"].browse(doc_id)
    if not dms_file.sudo().exists():
        raise OpenPencilError(404, "not_found")
    if (dms_file.sudo().extension or "").lower() != OPENPENCIL_EXTENSION:
        # The id names a DMS file, just not a design: asked for at a .fig
        # path, that is still "no such document".
        raise OpenPencilError(404, "not_found")
    return dms_file


def _get_project(project_id):
    """Return the ``project.project`` named by ``project_id``, or raise 404."""
    try:
        project = request.env["project.project"].browse(int(project_id))
    except (TypeError, ValueError):
        raise OpenPencilError(400, "invalid_project") from None
    if not project.sudo().exists() or not project.has_access("read"):
        raise OpenPencilError(404, "project_not_found")
    return project


def _get_shared_design(doc_id, token):
    """Return the ``dms.file`` named by ``doc_id`` for a token-shared read.

    The caller is the public user (no session), so every read here runs as
    sudo — including ``extension``, which is computed from the directory and
    would otherwise hit an ACL the public user does not have. The token is
    the authorization: DMS's own ``check_access_token`` accepts the record's
    ``access_token`` or an ancestor directory's.
    """
    dms_file = request.env["dms.file"].sudo().browse(doc_id)
    if not dms_file.exists():
        raise OpenPencilError(404, "not_found")
    if (dms_file.extension or "").lower() != OPENPENCIL_EXTENSION:
        raise OpenPencilError(404, "not_found")
    if not token or not dms_file.check_access_token(token):
        raise OpenPencilError(404, "not_found")
    return dms_file


def _get_design_for_read(doc_id):
    dms_file = _get_design(doc_id)
    dms_file._openpencil_check_access("read")
    return dms_file


def _get_design_for_write(doc_id):
    dms_file = _get_design(doc_id)
    dms_file._openpencil_check_access("read")
    dms_file._openpencil_check_access("write")
    return dms_file


def _json_body():
    """The request body as a dict; 400 when it is not JSON."""
    raw = request.httprequest.get_data(cache=True) or b""
    if not raw:
        return {}
    try:
        body = request.get_json_data()
    except ValueError:
        raise OpenPencilError(400, "invalid_body") from None
    if not isinstance(body, dict):
        raise OpenPencilError(400, "invalid_body")
    return body


class OpenPencilController(http.Controller):
    # ------------------------------------------------------------------
    # List
    # ------------------------------------------------------------------
    @http.route(
        "/openpencil/documents",
        auth="bearer",
        type="http",
        methods=["GET"],
        csrf=False,
    )
    def list_documents(self, project=None, **kwargs):
        try:
            project_record = _get_project(project)
            files = request.env["dms.file"]._openpencil_files_for_project(
                project_record
            )
            return request.make_json_response(
                {
                    "project_id": project_record.id,
                    "documents": [f._openpencil_payload() for f in files],
                }
            )
        except OpenPencilError as error:
            return _error_response(error)

    # ------------------------------------------------------------------
    # Create
    # ------------------------------------------------------------------
    @http.route(
        "/openpencil/documents",
        auth="bearer",
        type="http",
        methods=["POST"],
        csrf=False,
    )
    def create_document(self, **kwargs):
        try:
            body = _json_body()
            project_record = _get_project(body.get("project_id"))
            dms_file = request.env["dms.file"]._openpencil_create_file(
                project_record, body.get("name")
            )
            payload = dms_file._openpencil_payload()
            payload["project_id"] = project_record.id
            return request.make_json_response(
                payload,
                status=201,
                headers={"ETag": '"%s"' % payload["checksum"]},
            )
        except OpenPencilError as error:
            return _error_response(error)

    # ------------------------------------------------------------------
    # Read
    # ------------------------------------------------------------------
    @http.route(
        "/openpencil/document/<int:doc_id>.fig",
        auth="bearer",
        type="http",
        methods=["GET"],
        csrf=False,
    )
    def get_document(self, doc_id, version=None, **kwargs):
        try:
            dms_file = _get_design_for_read(doc_id)
            content = dms_file._get_document_content(version=version)
            return request.make_response(
                content,
                headers=[
                    ("Content-Type", FIG_MIMETYPE),
                    ("Content-Length", str(len(content))),
                    ("Content-Disposition", content_disposition(dms_file.name)),
                    ("ETag", '"%s"' % (dms_file.checksum or "")),
                ],
            )
        except OpenPencilError as error:
            return _error_response(error)

    # ------------------------------------------------------------------
    # Save
    # ------------------------------------------------------------------
    @http.route(
        "/openpencil/document/<int:doc_id>.fig",
        auth="bearer",
        type="http",
        methods=["PUT"],
        csrf=False,
    )
    def save_document(self, doc_id, **kwargs):
        try:
            dms_file = _get_design_for_write(doc_id)
            # Raw bytes, never JSON: a .fig is a zip archive. The body is
            # already cached by `ir.http._pre_dispatch` (see
            # models/ir_http.py), so a form-ish Content-Type cannot have
            # emptied it.
            raw = request.httprequest.get_data(cache=True) or b""
            checksum = dms_file._save_document(
                raw, request.httprequest.headers.get("If-Match")
            )
            return request.make_response(
                b"",
                headers=[("ETag", '"%s"' % checksum)],
                status=204,
            )
        except OpenPencilError as error:
            return _error_response(error)

    # ------------------------------------------------------------------
    # Token-shared read
    # ------------------------------------------------------------------
    @http.route(
        "/openpencil/share/<int:doc_id>.fig",
        auth="public",
        type="http",
        methods=["GET"],
        csrf=False,
    )
    def share_document(self, doc_id, token=None, version=None, **kwargs):
        """Serve a design to someone holding the record's access token.

        The token is ``portal.mixin``'s ``access_token`` on the ``dms.file``
        or on an ancestor ``dms.directory`` — DMS's own
        ``check_access_token`` decides that, including the ancestor walk. No
        session is needed, which is what a browser link with
        ``credentials: 'omit'`` requires.
        """
        try:
            dms_file = _get_shared_design(doc_id, token)
            content = dms_file._get_document_content(version=version)
            return request.make_response(
                content,
                headers=[
                    ("Content-Type", FIG_MIMETYPE),
                    ("Content-Length", str(len(content))),
                    ("Content-Disposition", content_disposition(dms_file.name)),
                ],
            )
        except OpenPencilError as error:
            return _error_response(error)
