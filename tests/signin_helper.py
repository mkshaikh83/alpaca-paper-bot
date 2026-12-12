"""Shared test helper: a Flask test client that is already signed in to Kestrel
(as if the person had entered their password and authenticator code)."""
import time

import auth
import database


def signed_in_client(app, username):
    database.set_credential("dashboard_username", username)
    if not database.get_credential("dashboard_password_hash"):
        from werkzeug.security import generate_password_hash
        database.set_credential("dashboard_password_hash", generate_password_hash("a-long-test-password"))
    client = app.test_client()
    with client.session_transaction() as s:
        s.update(u=username, at=time.time(), ep=auth.session_epoch(), csrf="t")
    return client
