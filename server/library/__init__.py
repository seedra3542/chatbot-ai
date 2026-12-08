"""Phase 4 definitions library: characters, personas, stories, lore, pictures, import/export and account settings.

- images.py   picture upload checks (Pillow), re-saved as PNG under generated names; slot helpers and fallbacks
- catalog.py  Catalog: create, edit, drafts, duplicate, archive, restore, delete, list, search, export, import
- settings.py userdata/settings.json (account settings and defaults for new chats)
- admin.py    PC-only command to set the 18+ self-declaration
- cli.py      a small command-line front end for the catalog
- thumbs.py   Phase 5: cached WebP thumbnails of stored pictures and the drawn placeholder portrait
- prefs.py    Phase 5: favorites and recent searches (mimir.db schema 4)
"""
