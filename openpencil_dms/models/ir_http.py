# -*- coding: utf-8 -*-
# Copyright (C) 2026 Vertel Sverige AB
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
"""Keep the PUT body readable after Odoo has parsed the request parameters.

``HttpDispatcher.dispatch()`` does::

    self.request.params = dict(self.request.get_http_params(), **args)

and ``get_http_params()`` touches ``httprequest.form``. Werkzeug parses form
data whenever a ``Content-Type`` header is present — *whatever the method* —
and the parser consumes the stream. A client that PUTs a ``.fig`` with
``Content-Type: application/x-www-form-urlencoded`` (which is what
``curl --data-binary @deck.fig`` sends when no header is given) would
therefore find its payload turned into form fields, and the endpoint's
``get_data()`` would return ``b""``: a silent zero-byte save with a 204
response.

Snapshotting the body *before* the dispatcher runs avoids the whole problem,
because ``get_data(cache=True)`` also feeds Werkzeug's own parser from the
cache (``_get_stream_for_parsing()`` returns ``BytesIO(cached_data)``), so
both paths see the same bytes.

``ir.http._pre_dispatch`` is the documented hook that runs before
``dispatcher.dispatch`` — no monkeypatching, and scoped to this module's own
URL prefix so no other controller behaves differently.
"""

from odoo import models
from odoo.http import request

#: Everything this module serves lives below this prefix.
OPENPENCIL_PREFIX = "/openpencil/"


class IrHttp(models.AbstractModel):
    _inherit = "ir.http"

    @classmethod
    def _pre_dispatch(cls, rule, args):
        result = super()._pre_dispatch(rule, args)
        if request.httprequest.path.startswith(OPENPENCIL_PREFIX):
            # After super(): that is where the route's `max_content_length`
            # is applied, and `get_data()` reads through `stream`, which
            # enforces it (a body over the limit raises 413 right here).
            request.httprequest.get_data(cache=True)
        return result
