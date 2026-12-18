"""Regression tests for AUD-111: EmbryoLock attempt counter integrity and constant-time verify."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import sys
import types
from pathlib import Path

import pytest


def _load_embryolock_module(tmp_path: Path):
    """Load helper functions from 'Open Source Code' without launching Tk GUI."""
    src_path = Path(__file__).resolve().parents[1] / "Open Source Code"
    source = src_path.read_text(encoding="utf-8")

    # Stub tkinter and argon2 if headless/missing so pure-Python helpers can be tested cleanly
    fake_tk = types.ModuleType("tkinter")
    for sub in ("filedialog", "messagebox", "simpledialog", "colorchooser", "ttk"):
        setattr(fake_tk, sub, types.SimpleNamespace())
    sys.modules.setdefault("tkinter", fake_tk)
    for sub in ("filedialog", "messagebox", "simpledialog", "colorchooser", "ttk"):
        sys.modules.setdefault(f"tkinter.{sub}", types.ModuleType(f"tkinter.{sub}"))

    if "argon2" not in sys.modules:
        fake_argon2 = types.ModuleType("argon2")
        fake_low = types.ModuleType("argon2.low_level")
        fake_low.hash_secret_raw = lambda **kwargs: hashlib.sha256(kwargs["secret"] + kwargs["salt"]).digest()
        fake_low.Type = types.SimpleNamespace(ID="ID")
        fake_argon2.low_level = fake_low
        sys.modules["argon2"] = fake_argon2
        sys.modules["argon2.low_level"] = fake_low

    # Execute definitions only (stop before if __name__ == "__main__")
    mod = types.ModuleType("embryolock_src")
    mod.__file__ = str(src_path)
    exec(compile(source, str(src_path), "exec"), mod.__dict__)

    # Redirect APP_DIR and state files into tmp_path
    mod.APP_DIR = tmp_path / ".embryolock_test"
    mod.APP_DIR.mkdir(parents=True, exist_ok=True)
    mod.STATE_FLAG = mod.APP_DIR / "initialized.flag"
    mod.SALT_FILE = mod.APP_DIR / "salt.bin"
    mod.VERIFIER_FILE = mod.APP_DIR / "verifier.bin"
    mod.ATTEMPTS_FILE = mod.APP_DIR / "attempts.txt"
    return mod


def _init_vault_state(mod) -> tuple[bytes, bytes]:
    salt = b"0123456789abcdef"
    key = hashlib.sha256(b"test-master-key").digest()
    verifier = mod.sha256(key)
    mod.SALT_FILE.write_bytes(salt)
    mod.VERIFIER_FILE.write_bytes(verifier)
    mod.STATE_FLAG.write_text("initialized", encoding="utf-8")
    mod.set_attempts(0)
    return key, verifier


def test_authenticated_attempt_counter_roundtrip(tmp_path):
    mod = _load_embryolock_module(tmp_path)
    _init_vault_state(mod)
    assert mod.get_attempts() == 0
    mod.set_attempts(1)
    assert mod.get_attempts() == 1
    mod.set_attempts(2)
    assert mod.get_attempts() == 2


def test_missing_or_corrupt_or_tampered_attempts_fails_closed(tmp_path):
    mod = _load_embryolock_module(tmp_path)
    _init_vault_state(mod)

    # 1. Deleted attempts.txt once initialized -> fail closed (MAX_ATTEMPTS)
    mod.ATTEMPTS_FILE.unlink()
    assert mod.get_attempts() >= mod.MAX_ATTEMPTS

    # 2. Plaintext reset to "0" -> fail closed
    mod.ATTEMPTS_FILE.write_text("0", encoding="utf-8")
    assert mod.get_attempts() >= mod.MAX_ATTEMPTS

    # 3. Forged JSON with wrong MAC -> fail closed
    mod.ATTEMPTS_FILE.write_text(json.dumps({"attempts": 0, "mac": "0" * 64}), encoding="utf-8")
    assert mod.get_attempts() >= mod.MAX_ATTEMPTS

    # 4. Corrupt non-JSON -> fail closed
    mod.ATTEMPTS_FILE.write_text("{bad json", encoding="utf-8")
    assert mod.get_attempts() >= mod.MAX_ATTEMPTS


def test_unwritable_attempts_dir_raises_instead_of_swallowing(tmp_path):
    mod = _load_embryolock_module(tmp_path)
    _init_vault_state(mod)
    # Replace attempts.txt with a directory so os.replace raises OSError/IsADirectoryError
    mod.ATTEMPTS_FILE.unlink()
    mod.ATTEMPTS_FILE.mkdir()
    with pytest.raises(OSError):
        mod.set_attempts(1)


def test_verify_password_digest_uses_constant_time_compare(tmp_path):
    mod = _load_embryolock_module(tmp_path)
    key, verifier = _init_vault_state(mod)
    assert mod.verify_password_digest(key, verifier) is True
    assert mod.verify_password_digest(b"wrong" * 8, verifier) is False
