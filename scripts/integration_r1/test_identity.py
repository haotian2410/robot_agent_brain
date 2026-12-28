"""Temporary loopback-only login fixture for a disposable WebEditor profile.

Only used by the browser acceptance test. An isolated token store is destroyed
with the process. Never point deployment configuration at this listener.
"""

import argparse
import base64
import hashlib
import json
import os
import secrets
import time
from datetime import UTC, datetime
from pathlib import Path

from aiohttp import web
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa


def utc(timestamp):
    return datetime.fromtimestamp(timestamp, UTC).isoformat()


def main():
    p = argparse.ArgumentParser()
    p.add_argument("directory", type=Path)
    args = p.parse_args()
    directory = args.directory.resolve()
    if directory.name != "accept":
        raise ValueError("test directory required")
    os.umask(0o077)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pub = key.public_key()
    fmt = serialization.PublicFormat.SubjectPublicKeyInfo
    kid = hashlib.sha256(pub.public_bytes(serialization.Encoding.DER, fmt)).hexdigest()[
        :16
    ]
    user = {"user_id": 100011, "username": "brain-test", "is_active": True}
    account = {"username": user["username"], "password": secrets.token_hex(18)}
    password_path = directory / "ephemeral.json"
    password_path.write_text(json.dumps(account))
    sessions = {}
    seen = set()

    async def health(req):
        return web.json_response(
            {
                "status": "ok",
                "server_time": utc(time.time()),
                "password_encryption": {
                    "scheme": "RSA-OAEP-SHA256",
                    "key_id": kid,
                    "public_key_pem": pub.public_bytes(
                        serialization.Encoding.PEM, fmt
                    ).decode(),
                },
            }
        )

    async def login(req):
        body = await req.json()
        try:
            cipher = base64.b64decode(body["password_encrypted"], validate=True)
            decoded = json.loads(
                key.decrypt(
                    cipher,
                    padding.OAEP(
                        mgf=padding.MGF1(hashes.SHA256()),
                        algorithm=hashes.SHA256(),
                        label=None,
                    ),
                )
            )
            ok = (
                body["user"] == account["username"]
                and abs(decoded["t"] - time.time()) < 90
                and decoded["n"] not in seen
                and secrets.compare_digest(decoded["p"], account["password"])
            )
        except (ValueError, TypeError, KeyError):
            ok = False
        if not ok:
            raise web.HTTPUnauthorized()
        seen.add(decoded["n"])
        token = secrets.token_urlsafe(32)
        expiry = sessions[token] = time.time() + 7200
        return web.json_response(
            {"ok": True, "user": user, "token": token, "expires_at": utc(expiry)}
        )

    async def check(req):
        token = (await req.json()).get("token")
        expiry = sessions.get(token, 0)
        if expiry <= time.time():
            return web.json_response({"available": False})
        return web.json_response(
            {
                "available": True,
                "user": user,
                "session": {
                    "expires_at": utc(expiry),
                    "expires_in": expiry - time.time(),
                },
            }
        )

    app = web.Application(client_max_size=32768)
    app.add_routes(
        [
            web.get("/health", health),
            web.post("/login", login),
            web.post("/is_available", check),
        ]
    )
    try:
        web.run_app(app, host="127.0.0.1", port=18658, access_log=None)
    finally:
        password_path.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
