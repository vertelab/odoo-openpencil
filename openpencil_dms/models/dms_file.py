# -*- coding: utf-8 -*-
# Copyright (C) 2026 Vertel Sverige AB
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
"""OpenPencil documents: the rules live here, the controller only routes.

A design is a ``dms.file`` named ``*.fig`` in the project's own DMS directory
(``project.dms_directory_id``, created by ``dms_project``). Nothing new is
stored: ``content`` is the ``.fig`` archive byte for byte, ``checksum`` is
DMS's own SHA-1 of it, and ``dms_version`` keeps the previous contents.

Four facts about that model shape the code below. They were verified against
this checkout of ``dms`` + ``dms_version`` (18.0), not assumed:

1. ``content`` is a computed Binary with an inverse. ``create()`` with a
   ``content`` value therefore does NOT run ``_inverse_content``: the record
   is born with ``checksum = False`` and ``size = 0.0``. Only a ``write()``
   computes them — which is why creating a document writes the empty content
   once. Without that, the client would have no checksum for its first
   ``If-Match``.
2. ``create()`` must be handed a ``content`` value at all: without it
   ``_create_model_attachment`` raises ``KeyError 'content'``.
3. ``dms_version``'s ``write()`` hook only keeps a version when the PREVIOUS
   content is non-empty. The empty content written at create is therefore not
   versioned: the first real save produces no version, the second produces
   version 1. That is the intended contract, not a bug to work around.
4. ``dms.file.content`` answers base64 *bytes*, and the inverse expects
   base64 — never raw bytes.
"""

import base64
import logging

from odoo import _, api, models

from .openpencil_error import OpenPencilError

_logger = logging.getLogger(__name__)

#: The file extension a design carries; `dms.file.extension` is computed from
#: the name, so a file is an OpenPencil document exactly when it is this.
OPENPENCIL_EXTENSION = "fig"

#: Context key read by `dms_version`'s `write()` hook to label the version's
#: `content_source`. Without it every version would claim to come from "form".
OPENPENCIL_SOURCE = "api"


def etag_value(header):
    """Return the bare checksum an ``If-Match`` header carries.

    HTTP clients send an entity tag quoted (``"da39a3ee…"``) and may weaken it
    (``W/"…"``); the stored ``dms.file.checksum`` is the bare hex digest. A
    value that is not quoted at all (``If-Match: da39a3ee…``) is accepted as
    it stands — it is what a hand-written curl ends up sending.
    """
    value = (header or "").strip()
    if value.startswith("W/") or value.startswith("w/"):
        value = value[2:].strip()
    if len(value) >= 2 and value[0] == value[-1] == '"':
        value = value[1:-1]
    return value


class DmsFile(models.Model):
    _inherit = "dms.file"

    # ------------------------------------------------------------------
    # Lookup — where a project's designs live
    # ------------------------------------------------------------------
    @api.model
    def _resolve_project_directory(self, project):
        """Return the ``dms.directory`` that holds the project's documents.

        `dms_project` creates it on ``project.create()`` and keeps it in
        ``dms_directory_id``. A project that has none exists only because the
        bridge has not finished its configuration (the mixin logs and moves
        on rather than blocking project creation), so this is a 404: the
        place the caller asked to write into is not there.
        """
        project.ensure_one()
        # `dms_directory_id` is stored, but read it sudo: which directory a
        # project owns is not a question about the caller's rights, and the
        # caller's rights are checked on the directory itself.
        directory = project.sudo().dms_directory_id
        if not directory:
            _logger.info(
                "openpencil: project %s has no DMS directory", project.id
            )
            raise OpenPencilError(404, "project_directory_missing")
        return directory

    @api.model
    def _openpencil_files_for_project(self, project):
        """Return the project's ``.fig`` files.

        The search runs as the current user, so the DMS rules decide what is
        in the answer: ``rule_file_computed_read`` restricts to files whose
        directory the user may read, and for the project's directory that is
        decided by `dms_project`'s ``inherit_access_from_parent_record``, i.e.
        by the project's own ``ir.rule``. No rule is duplicated here.
        """
        project.ensure_one()
        directory = self._resolve_project_directory(project)
        return self.search(
            [
                ("directory_id", "=", directory.id),
                ("res_model", "=", "project.project"),
                ("res_id", "=", project.id),
                ("extension", "=", OPENPENCIL_EXTENSION),
            ]
        )

    # ------------------------------------------------------------------
    # Create
    # ------------------------------------------------------------------
    @api.model
    def _openpencil_normalize_name(self, name):
        name = (name or "").strip()
        if not name:
            raise OpenPencilError(400, "invalid_name")
        suffix = ".%s" % OPENPENCIL_EXTENSION
        if not name.lower().endswith(suffix):
            name = "%s%s" % (name, suffix)
        return name

    @api.model
    def _openpencil_create_file(self, project, name):
        """Create an empty ``.fig`` in the project's directory.

        A duplicate name is refused here, as 409, before the insert: DMS's own
        ``_check_name`` constraint uses the same rule (a sibling in the same
        directory) but raises ``ValidationError``, which the controller could
        not tell apart from an invalid name.
        """
        project.ensure_one()
        directory = self._resolve_project_directory(project)
        name = self._openpencil_normalize_name(name)

        duplicate = (
            self.sudo()
            .with_context(active_test=False)
            .search(
                [("directory_id", "=", directory.id), ("name", "=", name)],
                limit=1,
            )
        )
        if duplicate:
            raise OpenPencilError(409, "name_exists")

        empty = base64.b64encode(b"")
        file_record = self.with_context(dms_source=OPENPENCIL_SOURCE).create(
            {
                "name": name,
                "directory_id": directory.id,
                # `res_model`/`res_id` on a dms.file are related to the
                # directory, so the project link follows from the directory.
                "content": empty,
            }
        )
        # See the module docstring, fact 1: `create()` leaves `checksum` False
        # and `size` 0. Writing the empty content once runs the inverse and
        # gives the record its real checksum (SHA-1 of the empty string),
        # which is the value the client's first `If-Match` has to match.
        # No version is created: the previous content is empty.
        file_record.write({"content": empty})
        return file_record

    # ------------------------------------------------------------------
    # Read
    # ------------------------------------------------------------------
    def _get_document_content(self, version=None):
        """Return the raw bytes of the current content or of one version.

        ``dms.file.content`` and ``dms.file.version._get_content()`` both
        answer base64; the controller serves bytes.
        """
        self.ensure_one()
        if version in (None, False, ""):
            return base64.b64decode(self.content or b"")

        try:
            number = int(version)
        except (TypeError, ValueError):
            raise OpenPencilError(400, "invalid_version") from None

        record = self.env["dms.file.version"].search(
            [("file_id", "=", self.id), ("version_number", "=", number)],
            limit=1,
        )
        if not record:
            raise OpenPencilError(404, "version_not_found")
        return base64.b64decode(record._get_content() or b"")

    # ------------------------------------------------------------------
    # Write
    # ------------------------------------------------------------------
    def _openpencil_max_size(self):
        """The configured upload limit, in bytes.

        Read from the same ``ir.config_parameter`` DMS's own ``_check_size``
        enforces, so the two can never disagree: a file over this limit gets
        a 413 from us instead of a ValidationError from the constraint.
        """
        self.ensure_one()
        return self._get_binary_max_size() * 1024 * 1024

    def _save_document(self, raw_bytes, if_match):
        """Write new bytes over the document, guarded by ``If-Match``.

        Returns the file's new checksum. ``dms_source='api'`` is what labels
        the version ``dms_version`` keeps of the *previous* content.
        """
        self.ensure_one()
        if not if_match:
            raise OpenPencilError(428, "precondition_required")

        expected = self.checksum or ""
        if etag_value(if_match) != expected:
            _logger.info(
                "openpencil: conflict on dms.file %s (client %r, stored %r)",
                self.id,
                if_match,
                expected,
            )
            raise OpenPencilError(409, "checksum_mismatch")

        if len(raw_bytes) > self._openpencil_max_size():
            raise OpenPencilError(413, "too_large")

        self.with_context(dms_source=OPENPENCIL_SOURCE).write(
            {"content": base64.b64encode(raw_bytes)}
        )
        return self.checksum or ""

    # ------------------------------------------------------------------
    # Authorization
    # ------------------------------------------------------------------
    def _openpencil_check_access(self, operation):
        """Raise unless the current user may perform ``operation``.

        The answer is Odoo's own: ``ir.model.access`` plus the DMS rules.
        For the project's directory the rules come from ``inherit_access_from_
        parent_record`` (``dms_project``), so "may I write this design?" is
        really "may I write the project?". No second rule is added here.

        A refused READ answers 404 — a "not found" does not disclose that a
        document exists. A refused WRITE answers 403, because the caller has
        already been allowed to see the document and "you may not change it"
        is the honest answer.
        """
        self.ensure_one()
        if self.has_access(operation):
            return
        if operation == "read":
            raise OpenPencilError(404, "not_found")
        raise OpenPencilError(403, "forbidden")

    # ------------------------------------------------------------------
    # Presentation
    # ------------------------------------------------------------------
    def _openpencil_payload(self):
        """The JSON shape a document is listed and returned as."""
        self.ensure_one()
        return {
            "id": self.id,
            "name": self.name,
            "checksum": self.checksum or "",
            "size": int(self.size or 0),
            "updated_at": (
                self.write_date.isoformat(sep=" ") if self.write_date else None
            ),
        }
