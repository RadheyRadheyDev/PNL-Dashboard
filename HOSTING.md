# Hosting on Render + Supabase

1. **Supabase:** create a project, open SQL Editor, run `supabase/schema.sql`.
2. **Render:** New > Blueprint, choose this repository. It reads `render.yaml`.
3. Render asks for these values. Type them there only, never in GitHub or chat:

   | Name | Value |
   |---|---|
   | `SUPABASE_URL` | Supabase project URL |
   | `SUPABASE_SECRET_KEY` | Supabase > Settings > API Keys > secret key |
   | `ADMIN_USERNAME` | First admin's user ID (small letters, 3+ characters) |
   | `ADMIN_PASSWORD` | First admin's password (8+ characters) |
   | `META_ACCESS_TOKEN` | Optional, for live ad spend |

4. Open the Render address, log in, add parties, upload files, add users.

`ADMIN_*` is used only while there are no users. Change passwords in the app.

## Good to know

- Every user sees every party. Only admins manage users.
- Uploads are never deleted or overwritten. The database refuses it.
- A new upload replaces what is *shown*, it is not added to the old file. For a
  longer period, export the whole period, or pick an older upload.
- Refreshing the browser page asks for the login again.
- Live Shopify fetch is off when hosted, because one store is configured for the
  whole server. Upload the Shopify CSV instead.
- Without the Supabase settings the app runs in its old single-PC mode, except
  on Render, where it refuses to open.
- Supabase Free has no backups. Keep your original exports as well.
