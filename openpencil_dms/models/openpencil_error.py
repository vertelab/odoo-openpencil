# -*- coding: utf-8 -*-
# Copyright (C) 2026 Vertel Sverige AB
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
"""The one exception type the OpenPencil document service raises.

The model layer raises it; the controller turns ``status`` into the HTTP status
of the response and ``code`` into a short machine-readable string in the JSON
body. Keeping the status next to the rule that produced it means the controller
carries no policy of its own — and the tests can assert on the rule without an
HTTP client.
"""


class OpenPencilError(Exception):
    def __init__(self, status, code):
        super().__init__("%s %s" % (status, code))
        self.status = status
        self.code = code
