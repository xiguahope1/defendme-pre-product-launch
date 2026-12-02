"""Private file storage.

Supabase Storage (private bucket) when SUPABASE_URL is set; otherwise local disk under instance/.
Files are never public: the app checks ownership, then hands out a short-lived signed URL.
"""
import os

import requests
from flask import current_app, url_for
from itsdangerous import URLSafeTimedSerializer


def _sb():
    c = current_app.config
    return c["SUPABASE_URL"], c["SUPABASE_SERVICE_KEY"], c["STORAGE_BUCKET"]


def _local_path(key):
    root = os.path.join(current_app.root_path, "..", current_app.config["LOCAL_STORAGE_DIR"])
    path = os.path.abspath(os.path.join(root, key))
    if not path.startswith(os.path.abspath(root)):
        raise ValueError("bad key")
    return path


def using_supabase():
    return bool(current_app.config["SUPABASE_URL"])


def put(key, data: bytes, content_type="application/octet-stream"):
    if using_supabase():
        url, sk, bucket = _sb()
        r = requests.post(f"{url}/storage/v1/object/{bucket}/{key}", data=data, timeout=120,
                          headers={"Authorization": f"Bearer {sk}", "apikey": sk,
                                   "Content-Type": content_type, "x-upsert": "true"})
        r.raise_for_status()
        return key
    path = _local_path(key)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)
    return key


def get(key) -> bytes:
    if using_supabase():
        url, sk, bucket = _sb()
        r = requests.get(f"{url}/storage/v1/object/{bucket}/{key}", timeout=120,
                         headers={"Authorization": f"Bearer {sk}", "apikey": sk})
        r.raise_for_status()
        return r.content
    with open(_local_path(key), "rb") as f:
        return f.read()


def delete(keys):
    keys = [k for k in keys if k]
    if not keys:
        return
    if using_supabase():
        url, sk, bucket = _sb()
        r = requests.delete(f"{url}/storage/v1/object/{bucket}", json={"prefixes": keys}, timeout=60,
                            headers={"Authorization": f"Bearer {sk}", "apikey": sk})
        r.raise_for_status()
        return
    for k in keys:
        try:
            os.remove(_local_path(k))
        except FileNotFoundError:
            pass


def _serializer():
    return URLSafeTimedSerializer(current_app.config["SECRET_KEY"], salt="local-file")


def signed_url(key):
    """Call only after checking the current user owns the item."""
    seconds = current_app.config["SIGNED_URL_SECONDS"]
    if using_supabase():
        url, sk, bucket = _sb()
        r = requests.post(f"{url}/storage/v1/object/sign/{bucket}/{key}", json={"expiresIn": seconds},
                          timeout=30, headers={"Authorization": f"Bearer {sk}", "apikey": sk})
        r.raise_for_status()
        signed = r.json().get("signedURL") or r.json().get("signedUrl")
        return f"{url}/storage/v1{signed}"
    return url_for("portal.local_file", token=_serializer().dumps(key))


def resolve_local_token(token):
    return _serializer().loads(token, max_age=current_app.config["SIGNED_URL_SECONDS"])
