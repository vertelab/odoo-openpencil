# -*- coding: utf-8 -*-
# Copyright (C) 2026 Vertel Sverige AB
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
"""HTTP-level contract: routing, bearer authentication, status codes.

Notes for whoever edits this file:

* ``url_open()`` in Odoo 18 speaks GET, POST and HEAD only, so PUT and the
  header-carrying calls go through ``self.opener.request(…)``.
* The API key is generated with ``res.users.apikeys._generate`` and sent as
  ``Authorization: Bearer …``. ``auth="bearer"`` accepts a *session* too, but
  only together with the ``Sec-Fetch-*`` headers a browser sends — the opener
  sends none, which is why the tests use a real key.
* A key has a scope; ``scope='rpc'`` is the value Odoo's bearer method asks
  for (and a NULL scope matches any request).
"""

import base64
import uuid

from odoo.tests import tagged
from odoo.tests.common import HttpCase


@tagged("post_install", "-at_install")
class TestOpenPencilHttp(HttpCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env = cls.env(context=dict(cls.env.context, tracking_disable=True))
        cls.files = cls.env["dms.file"]
        cls.projects = cls.env["project.project"]

        cls.user = cls.env["res.users"].create(
            {
                "name": "OpenPencil API",
                "login": "op_api_%s" % uuid.uuid4().hex[:8],
                "groups_id": [
                    (
                        6,
                        0,
                        [
                            cls.env.ref("base.group_user").id,
                            cls.env.ref("project.group_project_user").id,
                            cls.env.ref("project.group_project_manager").id,
                            cls.env.ref("dms.group_dms_user").id,
                        ],
                    )
                ],
            }
        )
        cls.apikey = (
            cls.env["res.users.apikeys"]
            .with_user(cls.user)
            .sudo()
            ._generate("rpc", "openpencil test", None)
        )

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def _url(self, path):
        return self.base_url() + path

    def _request(self, method, path, data=None, headers=None):
        return self.opener.request(
            method,
            self._url(path),
            data=data,
            headers=headers or {},
            allow_redirects=False,
            timeout=20,
        )

    def _auth_headers(self, extra=None):
        headers = {"Authorization": "Bearer %s" % self.apikey}
        headers.update(extra or {})
        return headers

    def _project_and_design(self, name="knapp.fig", user=None):
        project = self.projects.with_user(user or self.user).create(
            {"name": "OP %s" % uuid.uuid4().hex[:8]}
        )
        file_record = (
            self.files.with_user(user or self.user)._openpencil_create_file(project, name)
        )
        return project, file_record

    # ------------------------------------------------------------------
    # List
    # ------------------------------------------------------------------
    def test_list_documents_with_bearer(self):
        project, file_record = self._project_and_design()
        response = self._request(
            "GET",
            "/openpencil/documents?project=%s" % project.id,
            headers=self._auth_headers(),
        )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        ids = [d["id"] for d in payload["documents"]]
        self.assertIn(file_record.id, ids)
        item = next(d for d in payload["documents"] if d["id"] == file_record.id)
        self.assertEqual(item["name"], "knapp.fig")
        self.assertTrue(item["checksum"])
        self.assertIn("size", item)
        self.assertIn("updated_at", item)

    def test_list_without_credentials_is_unauthorized(self):
        project, _ = self._project_and_design()
        response = self._request("GET", "/openpencil/documents?project=%s" % project.id)
        self.assertEqual(response.status_code, 401)

    # ------------------------------------------------------------------
    # Create
    # ------------------------------------------------------------------
    def test_create_document(self):
        project = self.projects.with_user(self.user).create(
            {"name": "OP %s" % uuid.uuid4().hex[:8]}
        )
        response = self._request(
            "POST",
            "/openpencil/documents",
            data='{"project_id": %d, "name": "ny-design"}' % project.id,
            headers=self._auth_headers({"Content-Type": "application/json"}),
        )
        self.assertEqual(response.status_code, 201)
        payload = response.json()
        self.assertEqual(payload["name"], "ny-design.fig")
        self.assertTrue(payload["checksum"])
        created = self.files.browse(payload["id"])
        self.assertEqual(created.directory_id, project.dms_directory_id)

    def test_create_duplicate_is_a_conflict(self):
        project, file_record = self._project_and_design()
        response = self._request(
            "POST",
            "/openpencil/documents",
            data='{"project_id": %d, "name": "%s"}' % (project.id, file_record.name),
            headers=self._auth_headers({"Content-Type": "application/json"}),
        )
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["error"], "name_exists")

    # ------------------------------------------------------------------
    # Read
    # ------------------------------------------------------------------
    def test_get_document_returns_the_bytes(self):
        project, file_record = self._project_and_design()
        raw = b"PK\x03\x04http-read"
        file_record._save_document(raw, file_record.checksum)

        response = self._request(
            "GET",
            "/openpencil/document/%d.fig" % file_record.id,
            headers=self._auth_headers(),
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, raw)
        self.assertEqual(
            response.headers.get("Content-Type"), "application/octet-stream"
        )

    def test_get_named_version(self):
        project, file_record = self._project_and_design()
        file_record._save_document(b"first", file_record.checksum)
        file_record.invalidate_recordset()
        file_record._save_document(b"second", file_record.checksum)
        file_record._save_document(b"third", file_record.checksum)

        response = self._request(
            "GET",
            "/openpencil/document/%d.fig?version=1" % file_record.id,
            headers=self._auth_headers(),
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"first")

    def test_get_unknown_document_is_not_found(self):
        response = self._request(
            "GET", "/openpencil/document/99999999.fig", headers=self._auth_headers()
        )
        self.assertEqual(response.status_code, 404)

    # ------------------------------------------------------------------
    # Save
    # ------------------------------------------------------------------
    def test_put_saves_the_bytes_and_returns_the_new_etag(self):
        project, file_record = self._project_and_design()
        payload = b"PK\x03\x04from-a-workstation"

        response = self._request(
            "PUT",
            "/openpencil/document/%d.fig" % file_record.id,
            data=payload,
            headers=self._auth_headers(
                {
                    "Content-Type": "application/octet-stream",
                    "If-Match": '"%s"' % file_record.checksum,
                }
            ),
        )
        self.assertEqual(response.status_code, 204)
        self.assertTrue(response.headers.get("ETag"))

        file_record.invalidate_recordset()
        self.assertEqual(base64.b64decode(file_record.content), payload)

    def test_put_with_a_form_content_type_keeps_the_body(self):
        """`curl --data-binary @deck.fig` sends a form Content-Type by default.

        Without the body snapshot in `models/ir_http.py` Werkzeug would parse
        the bytes into form fields and the save would write zero bytes with a
        204 response.
        """
        project, file_record = self._project_and_design()
        payload = b"PK\x03\x04form-ish-payload-with-key=value-in-it"

        response = self._request(
            "PUT",
            "/openpencil/document/%d.fig" % file_record.id,
            data=payload,
            headers=self._auth_headers(
                {
                    "Content-Type": "application/x-www-form-urlencoded",
                    "If-Match": '"%s"' % file_record.checksum,
                }
            ),
        )
        self.assertEqual(response.status_code, 204)

        file_record.invalidate_recordset()
        self.assertEqual(base64.b64decode(file_record.content), payload)

    def test_put_without_if_match_is_precondition_required(self):
        project, file_record = self._project_and_design()
        response = self._request(
            "PUT",
            "/openpencil/document/%d.fig" % file_record.id,
            data=b"x",
            headers=self._auth_headers({"Content-Type": "application/octet-stream"}),
        )
        self.assertEqual(response.status_code, 428)

    def test_put_with_stale_if_match_is_a_conflict(self):
        project, file_record = self._project_and_design()
        response = self._request(
            "PUT",
            "/openpencil/document/%d.fig" % file_record.id,
            data=b"x",
            headers=self._auth_headers(
                {
                    "Content-Type": "application/octet-stream",
                    "If-Match": '"%s"' % ("0" * 40),
                }
            ),
        )
        self.assertEqual(response.status_code, 409)

    def test_second_put_with_the_same_if_match_is_a_conflict(self):
        project, file_record = self._project_and_design()
        etag = '"%s"' % file_record.checksum
        headers = self._auth_headers(
            {"Content-Type": "application/octet-stream", "If-Match": etag}
        )
        first = self._request(
            "PUT", "/openpencil/document/%d.fig" % file_record.id, b"one", headers
        )
        second = self._request(
            "PUT", "/openpencil/document/%d.fig" % file_record.id, b"two", headers
        )
        self.assertEqual(first.status_code, 204)
        self.assertEqual(second.status_code, 409)

        file_record.invalidate_recordset()
        self.assertEqual(base64.b64decode(file_record.content), b"one")

    # ------------------------------------------------------------------
    # Token-shared read
    # ------------------------------------------------------------------
    def test_share_link_serves_the_bytes_without_a_session(self):
        project, file_record = self._project_and_design()
        raw = b"PK\x03\x04shared"
        file_record._save_document(raw, file_record.checksum)
        token = file_record._portal_ensure_token()

        response = self._request(
            "GET",
            "/openpencil/share/%d.fig?token=%s" % (file_record.id, token),
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, raw)

    def test_share_link_without_token_is_not_found(self):
        project, file_record = self._project_and_design()
        response = self._request("GET", "/openpencil/share/%d.fig" % file_record.id)
        self.assertEqual(response.status_code, 404)

    # ------------------------------------------------------------------
    # Authentication and authorization
    # ------------------------------------------------------------------
    def test_invalid_api_key_is_unauthorized(self):
        project, file_record = self._project_and_design()
        response = self._request(
            "GET",
            "/openpencil/document/%d.fig" % file_record.id,
            headers={"Authorization": "Bearer not-a-real-key"},
        )
        self.assertEqual(response.status_code, 401)

    def test_a_stranger_cannot_read_the_design(self):
        """A followers-only project's design is 404 to an outsider.

        The outsider has the DMS and project groups, and a valid API key —
        what stops them is the project's own `ir.rule`, inherited by the
        directory (dms_project).
        """
        project, file_record = self._project_and_design()
        project.privacy_visibility = "followers"

        outsider = self.env["res.users"].create(
            {
                "name": "Outsider",
                "login": "op_out_%s" % uuid.uuid4().hex[:8],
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
        outsider_key = (
            self.env["res.users.apikeys"]
            .with_user(outsider)
            .sudo()
            ._generate("rpc", "outsider", None)
        )
        response = self._request(
            "GET",
            "/openpencil/document/%d.fig" % file_record.id,
            headers={"Authorization": "Bearer %s" % outsider_key},
        )
        self.assertEqual(response.status_code, 404)
        self.assertNotIn(b"PK", response.content, "never the bytes")

    def test_a_stranger_cannot_save_the_design(self):
        project, file_record = self._project_and_design()
        project.privacy_visibility = "followers"
        outsider = self.env["res.users"].create(
            {
                "name": "Outsider2",
                "login": "op_out2_%s" % uuid.uuid4().hex[:8],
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
        outsider_key = (
            self.env["res.users.apikeys"]
            .with_user(outsider)
            .sudo()
            ._generate("rpc", "outsider2", None)
        )
        response = self._request(
            "PUT",
            "/openpencil/document/%d.fig" % file_record.id,
            data=b"hijack",
            headers={
                "Authorization": "Bearer %s" % outsider_key,
                "Content-Type": "application/octet-stream",
                "If-Match": '"%s"' % file_record.checksum,
            },
        )
        self.assertIn(response.status_code, (403, 404))

        file_record.invalidate_recordset()
        self.assertEqual(base64.b64decode(file_record.content), b"")
