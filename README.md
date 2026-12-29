# odoo-openpencil

Odoo 18 module: OpenPencil `.fig` designs as DMS files.

A design is a `dms.file` named `*.fig` in the project's own DMS directory
(`project.dms_directory_id`, created by `dms_project`). Nothing new is stored —
no second document model, no version table, no sidecar files for the images
(the `.fig` archive is self-contained).

The OpenPencil workstation reads and writes through `/openpencil/` routes, so
Odoo is the server — not a proxy in front of one.

| Module | Depends on |
|---|---|
| `openpencil_dms` | `project`, `dms`, `dms_project`, `dms_version` |

## Routes

| Method | Path | Auth | Answer |
|---|---|---|---|
| GET | `/openpencil/documents?project=<id>` | `bearer` | 200 JSON `{project_id, documents:[{id, name, checksum, size, updated_at}]}` |
| POST | `/openpencil/documents` | `bearer` | 201 JSON `{id, name, checksum, …}` + `ETag` |
| GET | `/openpencil/document/<id>.fig` | `bearer` | 200 bytes, `application/octet-stream`, `ETag` |
| GET | `/openpencil/document/<id>.fig?version=N` | `bearer` | 200 bytes of that `dms.file.version` |
| PUT | `/openpencil/document/<id>.fig` | `bearer` | 204 + new `ETag` (`If-Match` required) |
| GET | `/openpencil/share/<id>.fig?token=<access_token>` | `public` | 200 bytes — no account, only the token |

## Errors

| Status | `error` | When |
|---|---|---|
| 400 | `invalid_body`, `invalid_project`, `invalid_name`, `invalid_version` | malformed input |
| 403 | `forbidden` | the caller may read the design but not write it |
| 404 | `not_found`, `project_directory_missing`, `project_not_found`, `version_not_found` | unknown id, no right to read, project without a directory |
| 409 | `name_exists`, `checksum_mismatch` | duplicate name in the directory, stale `If-Match` |
| 413 | `too_large` | over `dms.binary_max_size` |
| 428 | `precondition_required` | `If-Match` missing on PUT |

## Authentication

`Authorization: Bearer <api key>`. The key is created by the user in Odoo
(Settings → Accounts & permissions → API Keys); `request.env.uid` becomes the
key's owner, so the same `ir.rule`, `res.groups` and `dms.access.group` decide
as in the web client.

⚠ **`scope='rpc'` is all-or-nothing.** The key grants full Odoo access, not
only `/openpencil/` — Odoo 18 has no per-route scope. Create it for a dedicated
user carrying only the groups the workstation should have.

Odoo's `auth="bearer"` also accepts a plain session (the `Sec-Fetch-*` headers
a browser sends), so an already signed-in tab works without a key.

## Configuration

| Parameter | Default | Meaning |
|---|---|---|
| `dms.binary_max_size` | 25 | MB per file. Raise it for large `.fig` archives — otherwise 413. |
| `project.privacy_visibility` | `portal` | `portal` = every internal user sees the project's documents. Set `followers` on the project for genuine per-project access. |

Odoo's own per-request ceiling is 128 MiB (`web.max_file_upload_size`).

## `If-Match` and ETag

`If-Match` is compared with `dms.file.checksum` (SHA-1). The value may be
quoted (`"da39a3ee…"`), weak (`W/"…"`) or bare — the comparison tolerates all
three. No header → 428. Wrong value → 409, no version, content untouched.

`GET` and `PUT` answer with `ETag: "<checksum>"` so the client can chain the
next save.

## Versioning

The save goes through `dms_version` with the context `dms_source='api'`, so
each new version gets `content_source='api'` and `user_id` = the caller.
`dms_version`'s `write()` hook keeps the **previous** content, and only when it
is non-empty — therefore:

* the first save creates **no** version (there was nothing to keep),
* the second save creates version 1.

## Pitfalls (all verified against dms 18.0)

* `dms.file.create()` with `content` does **not** compute `checksum`/`size`
  (the inverse does not run). Creating therefore writes the empty content once
  — otherwise the client has no checksum for its first `If-Match`.
* `dms.file.create()` without `content` crashes (`KeyError 'content'`).
* `dms.file.content` is base64 **bytes**; the inverse expects base64, never
  raw bytes.
* `curl --data-binary @deck.fig` sends `Content-Type:
  application/x-www-form-urlencoded` by default. Without the body snapshot in
  `models/ir_http.py` Werkzeug would parse the `.fig` bytes into form fields
  and the save would write zero bytes with a 204 response.
* The public token route must read `extension` with sudo: it is computed from
  the directory and would otherwise hit an ACL before the token is tried.
* A stranger must get **404** (not 403) on read — otherwise the answer leaks
  that the document exists. `extension` is therefore read with sudo during the
  lookup.

## Installation

```
checkmodule -d <db> -m dms_version,dms_project,dms,project   # prerequisites
checkmodule -d <db> -m openpencil_dms
```

The repository directory must be in `addons_path` (`/etc/odoo/odoo.conf`).

## Tests

35 tests: `tests/test_openpencil_documents.py` (model rules, no HTTP) and
`tests/test_openpencil_http.py` (routing, bearer authentication, status codes).

```
checkmodule -d <db> -m openpencil_dms -t --test-tags /openpencil_dms -l test
```

## License

AGPL-3 © Vertel Sverige AB
