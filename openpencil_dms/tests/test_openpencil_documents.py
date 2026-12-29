# -*- coding: utf-8 -*-
# Copyright (C) 2026 Vertel Sverige AB
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
"""Model-level contract for OpenPencil documents.

The tests cover the rules in ``models/dms_file.py`` — where a design lives,
how it is created, read, versioned and guarded on write. They do not go
through HTTP; ``test_openpencil_http`` covers routing and authentication.

Each test builds its own project instead of importing a helper from another
module: `dms_project` is a dependency, not a fixture library.
"""

import base64
import uuid

from odoo.tests import tagged

from odoo.addons.base.tests.common import BaseCommon

from ..models.openpencil_error import OpenPencilError


@tagged("post_install", "-at_install")
class TestOpenPencilDocuments(BaseCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env = cls.env(context=dict(cls.env.context, tracking_disable=True))
        cls.files = cls.env["dms.file"]
        cls.projects = cls.env["project.project"]
        cls.config = cls.env["ir.config_parameter"].sudo()

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    @classmethod
    def _project(cls, name=None, **kwargs):
        return cls.projects.create({"name": name or uuid.uuid4().hex[:12], **kwargs})

    @staticmethod
    def _assert_openpencil_error(test, ctx, status, code):
        test.assertEqual(ctx.exception.status, status)
        test.assertEqual(ctx.exception.code, code)

    # ------------------------------------------------------------------
    # Storage: the document is a dms.file in the project's directory
    # ------------------------------------------------------------------
    def test_created_design_is_a_fig_in_the_project_directory(self):
        project = self._project()
        file_record = self.files._openpencil_create_file(project, "knapp")

        self.assertEqual(file_record.name, "knapp.fig")
        self.assertEqual(file_record.extension, "fig")
        self.assertEqual(file_record.directory_id, project.dms_directory_id)
        self.assertEqual(file_record.res_model, "project.project")
        self.assertEqual(file_record.res_id, project.id)

    def test_created_design_has_a_real_checksum(self):
        """The first If-Match needs a checksum to match.

        `create()` alone leaves `checksum` False (the inverse does not run),
        so the create path writes the empty content once.
        """
        file_record = self.files._openpencil_create_file(self._project(), "knapp")
        self.assertTrue(file_record.checksum, "checksum must be set at create")

    def test_created_design_is_listed_for_its_project(self):
        project = self._project()
        file_record = self.files._openpencil_create_file(project, "knapp")
        self.files._openpencil_create_file(project, "karta")

        listed = self.files._openpencil_files_for_project(project)
        self.assertIn(file_record, listed)
        self.assertEqual(len(listed), 2)

    def test_only_fig_files_are_listed(self):
        project = self._project()
        self.files.create(
            {
                "name": "anteckningar.txt",
                "directory_id": project.dms_directory_id.id,
                "content": base64.b64encode(b"text"),
            }
        )
        self.files._openpencil_create_file(project, "knapp")

        listed = self.files._openpencil_files_for_project(project)
        self.assertEqual([f.extension for f in listed], ["fig"])

    def test_duplicate_name_in_the_same_directory_is_refused(self):
        project = self._project()
        self.files._openpencil_create_file(project, "knapp.fig")

        with self.assertRaises(OpenPencilError) as ctx:
            self.files._openpencil_create_file(project, "knapp")
        self._assert_openpencil_error(self, ctx, 409, "name_exists")

    def test_project_without_directory_is_refused(self):
        project = self._project()
        project.dms_directory_id.sudo().unlink()

        with self.assertRaises(OpenPencilError) as ctx:
            self.files._resolve_project_directory(project)
        self._assert_openpencil_error(self, ctx, 404, "project_directory_missing")

    # ------------------------------------------------------------------
    # Read
    # ------------------------------------------------------------------
    def test_read_returns_the_stored_bytes(self):
        file_record = self.files._openpencil_create_file(self._project(), "knapp")
        raw = b"PK\x03\x04the-archive"
        file_record._save_document(raw, file_record.checksum)

        self.assertEqual(file_record._get_document_content(), raw)

    def test_saved_content_is_byte_identical_and_adds_no_sidecar(self):
        project = self._project()
        file_record = self.files._openpencil_create_file(project, "knapp")
        raw = b"PK\x03\x04-archive-with-images-inside"

        file_record._save_document(raw, file_record.checksum)

        self.assertEqual(base64.b64decode(file_record.content), raw)
        self.assertEqual(file_record.size, len(raw))
        self.assertEqual(
            self.files.search_count([("directory_id", "=", file_record.directory_id.id)]),
            1,
            "no sidecar dms.file may be created for archive members",
        )

    # ------------------------------------------------------------------
    # Write guard
    # ------------------------------------------------------------------
    def test_missing_if_match_is_refused_without_writing(self):
        file_record = self.files._openpencil_create_file(self._project(), "knapp")
        before = file_record.checksum

        with self.assertRaises(OpenPencilError) as ctx:
            file_record._save_document(b"new", None)
        self._assert_openpencil_error(self, ctx, 428, "precondition_required")

        file_record.invalidate_recordset()
        self.assertEqual(file_record.checksum, before)

    def test_stale_if_match_is_refused_and_no_version_is_created(self):
        file_record = self.files._openpencil_create_file(self._project(), "knapp")
        file_record._save_document(b"first", file_record.checksum)
        before = file_record.checksum
        versions_before = file_record.version_count

        with self.assertRaises(OpenPencilError) as ctx:
            file_record._save_document(b"second", "0" * 40)
        self._assert_openpencil_error(self, ctx, 409, "checksum_mismatch")

        file_record.invalidate_recordset()
        self.assertEqual(
            base64.b64decode(file_record.content),
            b"first",
            "a refused save must leave the stored content alone",
        )
        self.assertEqual(file_record.checksum, before)
        self.assertEqual(file_record.version_count, versions_before)

    def test_quoted_and_weak_etags_are_accepted(self):
        file_record = self.files._openpencil_create_file(self._project(), "knapp")
        checksum = file_record.checksum

        file_record._save_document(b"quoted", '"%s"' % checksum)
        file_record.invalidate_recordset()
        file_record._save_document(b"weak", 'W/"%s"' % file_record.checksum)

        self.assertEqual(base64.b64decode(file_record.content), b"weak")

    def test_file_over_the_configured_limit_is_refused(self):
        file_record = self.files._openpencil_create_file(self._project(), "knapp")
        self.config.set_param("dms.binary_max_size", 0)

        with self.assertRaises(OpenPencilError) as ctx:
            file_record._save_document(b"x", file_record.checksum)
        self._assert_openpencil_error(self, ctx, 413, "too_large")

        file_record.invalidate_recordset()
        self.assertEqual(
            base64.b64decode(file_record.content), b"", "nothing may be written"
        )

    # ------------------------------------------------------------------
    # Versioning through dms_version
    # ------------------------------------------------------------------
    def test_first_save_creates_no_version_and_the_second_does(self):
        file_record = self.files._openpencil_create_file(self._project(), "knapp")

        file_record._save_document(b"first", file_record.checksum)
        file_record.invalidate_recordset()
        self.assertEqual(
            file_record.version_count,
            0,
            "there was no previous content to keep before the first save",
        )

        file_record._save_document(b"second", file_record.checksum)
        file_record.invalidate_recordset()
        self.assertEqual(file_record.version_count, 1)
        self.assertEqual(file_record.version_ids.content_source, "api")
        self.assertEqual(file_record.version_ids.size, len(b"first"))

    def test_previous_content_is_readable_as_a_version(self):
        file_record = self.files._openpencil_create_file(self._project(), "knapp")
        file_record._save_document(b"first", file_record.checksum)
        file_record.invalidate_recordset()
        file_record._save_document(b"second", file_record.checksum)
        file_record.invalidate_recordset()
        file_record._save_document(b"third", file_record.checksum)

        self.assertEqual(file_record._get_document_content(version=1), b"first")
        self.assertEqual(file_record._get_document_content(), b"third")

    def test_unknown_version_is_not_found(self):
        file_record = self.files._openpencil_create_file(self._project(), "knapp")

        with self.assertRaises(OpenPencilError) as ctx:
            file_record._get_document_content(version=99)
        self._assert_openpencil_error(self, ctx, 404, "version_not_found")

    def test_unparsable_version_is_a_bad_request(self):
        file_record = self.files._openpencil_create_file(self._project(), "knapp")

        with self.assertRaises(OpenPencilError) as ctx:
            file_record._get_document_content(version="nope")
        self._assert_openpencil_error(self, ctx, 400, "invalid_version")

    # ------------------------------------------------------------------
    # Authorization = Odoo's own
    # ------------------------------------------------------------------
    def test_reader_without_access_gets_not_found(self):
        project = self._project(privacy_visibility="followers")
        file_record = self.files._openpencil_create_file(project, "knapp")
        stranger = self.env["res.users"].create(
            {
                "name": "Stranger",
                "login": "op_stranger_%s" % uuid.uuid4().hex[:8],
                "groups_id": [
                    (
                        6,
                        0,
                        [
                            self.env.ref("base.group_user").id,
                            self.env.ref("project.group_project_user").id,
                            self.env.ref("dms.group_dms_user").id,
                        ],
                    )
                ],
            }
        )

        visible = file_record.with_user(stranger)
        self.assertFalse(
            visible.has_access("read"),
            "a followers-only project's design must not be readable by a stranger",
        )
        with self.assertRaises(OpenPencilError) as ctx:
            visible._openpencil_check_access("read")
        self._assert_openpencil_error(self, ctx, 404, "not_found")

    def test_writer_without_access_gets_forbidden(self):
        project = self._project(privacy_visibility="followers")
        file_record = self.files._openpencil_create_file(project, "knapp")
        stranger = self.env["res.users"].create(
            {
                "name": "Stranger2",
                "login": "op_stranger2_%s" % uuid.uuid4().hex[:8],
                "groups_id": [
                    (
                        6,
                        0,
                        [
                            self.env.ref("base.group_user").id,
                            self.env.ref("project.group_project_user").id,
                            self.env.ref("dms.group_dms_user").id,
                        ],
                    )
                ],
            }
        )

        with self.assertRaises(OpenPencilError) as ctx:
            file_record.with_user(stranger)._openpencil_check_access("write")
        self._assert_openpencil_error(self, ctx, 403, "forbidden")
