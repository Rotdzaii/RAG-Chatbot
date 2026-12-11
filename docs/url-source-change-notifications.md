# URL source change notifications (retired)

The Admin notification page, notification read/list APIs, URL change checker and
`scripts/check_url_source_changes.py` have been removed. No remaining runtime
caller uses the checker. This branch adds no scheduler or replacement polling.

Admin imports URLs with `POST /admin/knowledge-sources/url`, opens the original
page from the catalog, and can pause or delete a registered source. The former URL
refresh route returns HTTP 404. Existing `/admin/notifications` bookmarks redirect
to the protected source catalog.

## Existing databases and migration history

All existing migration files are unchanged. Revision `f9d4b2c7e501` still follows
`b6c8d0e2f4a1`; revision `c2a1e8d4f6b0` still follows `f9d4b2c7e501`. There is no
new migration and no table or data removal as part of this retirement.

The legacy `SourceChangeNotification` mapping and document relationship remain to
match the existing table and preserve normal cascade behavior when deleting a
source. They do not expose a notification API or create new notifications. Keeping
them also prevents Alembic autogenerate from proposing an accidental table drop.
`content_hash` records the ingested content. The catalog retains
`last_checked_at` for historical URL metadata.

The exported HTML under `docs/ui-reference/` is a historical layout reference,
not an Admin route; its old notification mockup is retained as an original asset.

## Isolated verification

`backend/tests/test_url_notifications_retirement.py` checks that the removed APIs
return 404, URL intake indexes fixture bytes, a pause preserves the indexed
corpus, legacy rows remain intact, and the original
migration chain and table constraints remain valid. Database operations use
SQLite in temporary storage, never a configured real database.

Frontend browser tests mock Auth and API requests, verify that desktop/mobile
navigation has no notification entry and old bookmarks open the source catalog,
and retain URL intake, pause, permissions, chat, history and citation coverage.
