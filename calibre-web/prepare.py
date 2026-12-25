"""Put our logins and settings in Calibre-Web's database. Run by prepare.sh."""

import json
import os
import secrets
import sqlite3

# Calibre-Web's own numbers: download, change own password, edit own shelves, read online.
VIEWER_ROLE = 2 + 16 + 64 + 256
KOBO_TOKEN = 1

with open("/config/setup-login.json") as file:
    login = json.load(file)

db = sqlite3.connect("/config/app.db")
with db:
    # The image comes with the login admin / admin123.
    db.execute(
        "UPDATE user SET name = ?, password = ? WHERE id = 1",
        (login["admin"], login["admin_hash"]),
    )
    viewer = db.execute("SELECT id FROM user WHERE name = ?", (login["viewer"],)).fetchone()
    if not viewer:
        cursor = db.execute(
            "INSERT INTO user (name, email, role, password, kindle_mail, locale, sidebar_view, "
            "default_language, denied_tags, allowed_tags, denied_column_value, allowed_column_value, "
            "view_settings, kobo_only_shelves_sync) "
            "SELECT ?, ?, ?, ?, '', locale, sidebar_view, default_language, '', '', '', '', '{}', 0 "
            "FROM user WHERE id = 1",
            (login["viewer"], f"{login['viewer']}@localhost", VIEWER_ROLE,
             login["viewer_hash"]),
        )  # fmt: skip
        viewer = (cursor.lastrowid,)

    # The Kobo signs in with this instead of a password. It belongs to the viewer,
    # so a lost Kobo cannot change anything.
    token = db.execute(
        "SELECT auth_token FROM remote_auth_token WHERE user_id = ? AND token_type = ?",
        (viewer[0], KOBO_TOKEN),
    ).fetchone()
    if not token:
        token = (secrets.token_hex(16),)
        db.execute(
            "INSERT INTO remote_auth_token (auth_token, user_id, verified, expiration, token_type) "
            "VALUES (?, ?, 0, '9999-12-31 23:59:59.999999', ?)",
            (token[0], viewer[0], KOBO_TOKEN),
        )

    first_run = not db.execute("SELECT config_calibre_dir FROM settings").fetchone()[0]
    # Books in EPUB are turned into Kobo's own format. Anything Calibre-Web does not
    # know about is passed on to Kobo, so its store and library loans keep working.
    db.execute(
        "UPDATE settings SET config_calibre_dir = '/calibre-library', config_kobo_sync = 1, "
        "config_kobo_proxy = 1, config_kepubifypath = '/usr/bin/kepubify'"
    )
    if first_run:
        db.execute("UPDATE settings SET config_uploading = 1")
db.close()

path = "/config/kobo-token"
with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as file:
    file.write(token[0])
print("Logins and settings are in place.")
