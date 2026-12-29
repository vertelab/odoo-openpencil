# -*- coding: utf-8 -*-
# Copyright (C) 2026 Vertel Sverige AB
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
{
    "name": "OpenPencil Documents",
    "summary": "OpenPencil .fig designs in the project's DMS folder",
    "version": "18.0.1.0.0",
    "category": "Productivity/Documents",
    "author": "Vertel Sverige AB",
    "website": "https://vertel.se",
    "license": "AGPL-3",
    "depends": ["project", "dms", "dms_project", "dms_version"],
    "data": [],
    "installable": True,
    "application": False,
    "description": """
OpenPencil Documents
====================

A design is a `dms.file` named `*.fig` in the project's own DMS folder
(`project.dms_directory_id`, created by `dms_project`). Nothing else is stored:
no second document model, no version table, no sidecar files for the images
(the `.fig` archive is self-contained).

Four routes under `/openpencil/` serve the OpenPencil workstation:

    GET  /openpencil/document/<id>.fig           current content
    GET  /openpencil/document/<id>.fig?version=N a named dms.file.version
    PUT  /openpencil/document/<id>.fig           save (If-Match required)
    GET  /openpencil/documents?project=<id>      JSON list
    POST /openpencil/documents                   create an empty .fig

A fifth, public route serves a token-shared read link:

    GET  /openpencil/share/<id>.fig?token=<access_token>

Authorization is Odoo's own: `auth="bearer"` (an API key, `scope='rpc'`) makes
the request run as the key's owner, so the same `ir.rule` and `dms.access.group`
decide as in the web client.
""",
}
