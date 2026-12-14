# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Post-quantum backup keys (restate 5.1, ML-KEM-1024 + X448), OSS side:
recognized beside OpenPGP keys wherever a stored key is read, carried by
the break-glass export, shown on the host card, and never cloned (the
installer a clone boots reads OpenPGP keys only)."""

# pylint: disable=redefined-outer-name,unused-import

import io
import json
import tarfile
import uuid
from datetime import datetime
from types import SimpleNamespace

import pytest

from backend.persistence import models
from backend.services import backup_breakglass as glass
from backend.services import backup_clone as clones
from backend.services import backup_host_reply as host_reply
from backend.services import backup_jobs as jobs
from backend.services import backup_key_kinds as kinds
from backend.services import backup_keys_read
from tests.services.test_backup_clone import _body, _lab, eng  # noqa: F401

KEY_ID = "0DD921D794A488C2"
PUBLIC = (f"restate-public-key 1\nkem ML-KEM-1024+X448\nid {KEY_ID}\n"
          "key AAAA\n")  # fmt: skip
SECRET = (f"restate-secret-key 1\nkem ML-KEM-1024+X448\nid {KEY_ID}\n"
          "seed AAAA\n")  # fmt: skip
# nosemgrep: detected-pgp-private-key-block -- a truncated armor header as test input, no key material
PGP_SECRET = "-----BEGIN PGP PRIVATE KEY BLOCK-----\nx\n"
PGP_PUBLIC = "-----BEGIN PGP PUBLIC KEY BLOCK-----\nx\n"


@pytest.mark.parametrize(
    "text, kind, secret, public, suffix",
    [
        (PUBLIC, kinds.POST_QUANTUM, False, True, ".pub"),
        (SECRET, kinds.POST_QUANTUM, True, False, ".sec"),
        (PGP_SECRET, kinds.OPENPGP, True, False, ".asc"),
        (PGP_PUBLIC, kinds.OPENPGP, False, True, ".asc"),
        ("hello", None, False, False, ".asc"),
        (None, None, False, False, ".asc"),
    ],
)
def test_the_two_kinds_are_told_apart(text, kind, secret, public, suffix):
    assert kinds.key_kind(text) == kind
    assert kinds.is_secret_key(text) is secret
    assert kinds.is_public_key(text) is public
    assert kinds.file_suffix(text) == suffix


def test_a_post_quantum_key_names_its_id():
    assert kinds.pq_key_id(PUBLIC) == KEY_ID == kinds.pq_key_id(SECRET)
    assert kinds.pq_key_id(PGP_PUBLIC) is None


def test_a_post_quantum_secret_key_is_read_from_openbao():
    class Vault:  # pylint: disable=too-few-public-methods
        @staticmethod
        def retrieve_secret(_reference):
            return {"content": SECRET}

    policy = SimpleNamespace(id=uuid.uuid4(), encrypt_key_ref="ref/1")
    assert backup_keys_read.secret_keys(policy, vault=Vault()) == [SECRET]


def test_the_break_glass_export_names_a_post_quantum_key_dot_sec():
    keys = [{"fingerprint": KEY_ID, "subkey_id": KEY_ID, "created_at": None,
             "replaced_at": None, "secret": SECRET},
            {"fingerprint": "A" * 40, "subkey_id": None, "created_at": None,
             "replaced_at": None, "secret": PGP_SECRET}]  # fmt: skip
    bundle = glass.build_bundle([{"host": "web01", "keys": keys}], "now", "me",
                                "a test", "B" * 40)  # fmt: skip
    with tarfile.open(fileobj=io.BytesIO(bundle)) as tar:
        names = tar.getnames()
        assert tar.extractfile(f"keys/web01/1-{KEY_ID}.sec").read() == SECRET.encode()
    assert f"keys/web01/2-{'A' * 40}.asc" in names
    with tarfile.open(fileobj=io.BytesIO(bundle)) as tar:
        readme = " ".join(tar.extractfile("README.txt").read().decode().split())
    assert "ending in .sec, which needs restate 5.1 or later" in readme


def test_the_host_card_names_the_kind():
    assert (
        "post_quantum_keys" in host_reply._ABILITIES
    )  # pylint: disable=protected-access
    assert "post_quantum_keys" in jobs.STORAGE_ABILITIES


def _pq_key(session, s, made):
    session.add(models.BackupPolicyKey(
        id=uuid.uuid4(), policy_id=s.policy.id, fingerprint=KEY_ID, subkey_id=KEY_ID,
        key_ref="ref/pq", created_at=made))  # fmt: skip
    session.commit()


def test_a_snapshot_sealed_to_a_post_quantum_key_is_not_offered(session, eng):
    s = _lab(session)
    _pq_key(session, s, datetime(2026, 10, 1))  # before the snapshot was seen
    out = clones.options(session, s.host)
    assert out == {"available": False, "refusal": "post_quantum"}
    with pytest.raises(clones.CloneRefused) as refused:
        clones.check(session, s.host, _body(s).model_dump())
    assert refused.value.code == "post_quantum"


def test_a_snapshot_from_before_the_key_still_clones(session, eng):
    s = _lab(session)
    _pq_key(session, s, datetime(2026, 11, 1))  # after the snapshot
    out = clones.options(session, s.host)
    assert out["available"] is True and out["snapshots"] == [s.snapshot]
    clones.check(session, s.host, _body(s).model_dump())


def test_a_migration_of_a_post_quantum_host_is_refused_up_front(session, eng):
    s = _lab(session)
    _pq_key(session, s, datetime(2026, 11, 1))
    s.policy.encrypt_public_key = PUBLIC
    session.commit()
    with pytest.raises(clones.CloneRefused) as refused:
        clones.migrate(session, "alice@example.com", s.host, _body(s).model_dump())
    assert refused.value.code == "post_quantum"


def test_no_post_quantum_key_changes_nothing(session):
    policy = SimpleNamespace(id=uuid.uuid4(), encrypt_public_key=PGP_PUBLIC,
                             encrypt_rotated_at=None, encrypted_at=None)  # fmt: skip
    assert clones.post_quantum_since(session, policy) is None
    rows = [SimpleNamespace(created_at=None, seen_at=None)]
    assert clones.cloneable(rows, None) == rows
    assert not clones.cloneable(rows, datetime(2026, 1, 1))
    assert json.dumps(clones.cloneable([], datetime(2026, 1, 1))) == "[]"
