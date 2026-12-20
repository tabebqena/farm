# Notes — feature contract

**App:** `apps.app_note` — mounted at `/notes/`
**Type:** authenticated free-text records (create / edit only; no delete route — admin delete is banned)
**Primary implementation:** `apps/app_note/models.py`, `views.py`, `forms.py`

> Where code and this document disagree, this document states the intended
> behaviour.

---

## 1. Model

`Note` extends `BaseModel`, so it inherits the project's timestamps and
guarded hard-delete machinery (`_hard_delete_allowed`, `objects` sees every row).

| Field | Type | Rules |
|---|---|---|
| `title` | `CharField(200)` | required, non-blank |
| `body` | `TextField` | required; stored in full |
| `scope` | `project` \| `app` | default `app` |
| `project` | FK `Entity` (`PROTECT`, nullable) | required when `scope = project`; must be an `EntityType.PROJECT`; must be empty when `scope = app` |
| `visibility` | `private` \| `visible` | default `private` |
| `author` | FK `User` (`PROTECT`) | set by the view to `request.user`; never `NULL` |

`Note.clean()` enforces the scope/project consistency. All relationships use
`on_delete=PROTECT`, and `Entity._delete_auto_relations` includes `notes`, so
deleting a project hard-deletes its notes instead of blocking the deletion
guard.

## 2. Visibility

`Note.objects.visible_to(user)` is the single read filter:

- **anonymous** → nothing;
- **staff** → every note (staff may also edit any note);
- **everyone else** → `visibility = visible` **or** `author = user`.

Private notes are therefore invisible in the list, in a project's detail page,
and in the edit view to anyone except their author (and staff). A non-author
non-staff edit attempt returns `404`, so the note's existence is not leaked.

## 3. Routes and permissions

| Route | Name | Behaviour |
|---|---|---|
| `GET /notes/` | `note_list` | notes visible to the user; filters `q` (title/body), `scope`, `project`; 50/page |
| `GET/POST /notes/add/` | `note_create` | full form; `?project=<pk>` preselects project scope; author is `request.user` |
| `POST /notes/project/<pk>/add/` | `project_note_create` | compact form from the project detail page; forces `scope=project`; `404` for non-project entities |
| `GET/POST /notes/<pk>/edit/` | `note_edit` | author or staff only; otherwise `404` |

There is **no delete route** and admin delete is banned. Removal is the
guarded code-path `Note.delete()` (shell only), in line with the project
deletion policy.

## 4. Display contract

Lists and the project-detail card never render a full long body:

- `NOTE_EXCERPT_LENGTH = 240` characters.
- `Note.body_excerpt` / `body_remainder` / `is_truncated` split the body on a
  word boundary.
- The template renders the excerpt, a `…` marker, the collapsed remainder, and
  a translated **Show more** link backed by Bootstrap collapse. The small
  `static/js/note-collapse.js` swaps the label to **Show less** and hides the
  marker while expanded.
- Bodies are auto-escaped and rendered with `white-space: pre-line`; no
  `|safe` and no HTML is interpreted.
- Search still matches the full body — only presentation is shortened.

## 5. Integration points

- Top navigation **Notes** link (`templates/base.html`).
- Project detail page (`apps/app_entity/views/entity_detail.py` +
  `entity_detail.html`): a Notes card with the inline create form and the notes
  the current user may read.
- Admin registration in `apps/app_note/admin.py`.

## 6. Tests

- `apps/app_note/tests/test_models.py` — scope/project validation, visibility,
  truncation helpers, and project-delete auto hard-delete.
- `apps/app_note/tests/test_views.py` — login requirement, create (app/project),
  validation, list privacy, staff visibility, filters, project-detail privacy,
  inline create, edit permissions, no delete endpoint, and the "Show more"
  rendering.
