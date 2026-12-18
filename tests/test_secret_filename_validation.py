# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""A secret's file name must be a plain file name.

The name is joined onto a directory on the host at deploy time, so a path
separator or ``..`` would let it walk out of that directory (the certificate
anchor store, for one). Before this check the field was only length-limited.
"""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from backend.api.secrets.models import SecretCreate, SecretUpdate

BAD_NAMES = [
    "../../etc/sysmanage-agent.yaml",
    "..",
    ".",
    "a/b.crt",
    "/etc/passwd",
    "a\\b.crt",
    "..\\evil.crt",
    "cert..pem",
    "-rf",
    "name\x00.crt",
    "name.crt\n",
    "tab\tname",
    "del\x7fname",
]

GOOD_NAMES = ["id_rsa.pub", "server.crt", "my-ca.pem", "key_file", "a.b.c"]


def _create(filename):
    return SecretCreate(name="n", filename=filename, secret_type="ssh_key", content="x")


@pytest.mark.parametrize("filename", BAD_NAMES)
def test_create_refuses_a_name_that_is_not_plain(filename):
    with pytest.raises(ValidationError):
        _create(filename)


@pytest.mark.parametrize("filename", BAD_NAMES)
def test_update_refuses_a_name_that_is_not_plain(filename):
    with pytest.raises(ValidationError):
        SecretUpdate(filename=filename)


@pytest.mark.parametrize("filename", GOOD_NAMES + [None, ""])
def test_plain_names_and_no_name_are_accepted(filename):
    assert _create(filename).filename == filename
    assert SecretUpdate(filename=filename).filename == filename


def test_a_bad_name_is_a_422_with_a_fixed_message():
    app = FastAPI()

    @app.post("/probe")
    def probe(body: SecretCreate):
        return {"ok": body.filename}

    client = TestClient(app)
    response = client.post(
        "/probe",
        json={
            "name": "n",
            "filename": "../x.crt",
            "secret_type": "ssh_key",
            "content": "x",
        },
    )
    assert response.status_code == 422
    assert "plain file name" in response.text
