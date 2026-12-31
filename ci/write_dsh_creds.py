#!/usr/bin/env python3
"""Write current admin kubeconfig/talosconfig into the shared Infisical project.

Only POST/PATCH the two keys; never delete existing project keys.
"""
import base64
import json
import os
import urllib.error
import urllib.request

API = "http://127.0.0.1:18080"
SLUG = "platform-opencode-xieyucheng"


def call(method, path, body=None, token=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        API + path,
        data=data,
        method=method,
        headers={
            "Content-Type": "application/json",
            **({"Authorization": "Bearer " + token} if token else {}),
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except Exception:
            return e.code, {}


def main():
    st, b = call(
        "POST",
        "/api/v1/auth/oidc-auth/login",
        {
            "identityId": os.environ["INFISICAL_OIDC_IDENTITY_ID"],
            "jwt": os.environ["INFISICAL_AUTH_JWT"],
        },
    )
    assert st == 200, (st, b)
    tok = b.get("accessToken") or b.get("token") or (b.get("data") or {}).get("token")
    st, b = call("GET", "/api/v1/projects", token=tok)
    assert st == 200, (st, b)
    pid = next(x["id"] for x in b["projects"] if x["slug"] == SLUG)
    st, b = call(
        "GET",
        f"/api/v3/secrets/raw?workspaceId={pid}&environment=prod&secretPath=/",
        token=tok,
    )
    assert st == 200, (st, b)
    existing = {x["secretKey"] for x in b.get("secrets") or []}
    values = {
        "KUBECONFIG": open("/tmp/admin.kubeconfig", encoding="utf-8").read(),
        "TALOSCONFIG": base64.b64decode(os.environ["TALOSCONFIG_B64"]).decode("utf-8"),
    }
    for key, value in values.items():
        if key in existing:
            st, b = call(
                "PATCH",
                f"/api/v4/secrets/{key}",
                {
                    "projectId": pid,
                    "environment": "prod",
                    "secretPath": "/",
                    "secretValue": value,
                    "type": "shared",
                },
                tok,
            )
        else:
            st, b = call(
                "POST",
                f"/api/v3/secrets/raw/{key}",
                {
                    "workspaceId": pid,
                    "environment": "prod",
                    "secretPath": "/",
                    "secretValue": value,
                    "type": "shared",
                },
                tok,
            )
        assert st in (200, 201), (key, st, b)
        print("wrote", key)
    print("WRITE_OK")


if __name__ == "__main__":
    main()
