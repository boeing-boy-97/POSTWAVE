import bcrypt

_ROUNDS = 12
# bcrypt only uses the first 72 bytes. Longer passwords are rejected rather than silently truncated.
MAX_PASSWORD_BYTES = 72


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt(rounds=_ROUNDS)).decode("ascii")


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("ascii"))
    except ValueError:
        return False


# Used when the email is unknown, so sign-in takes similar time either way.
_DUMMY_HASH = hash_password("timing-equalizer-not-a-real-password")


def burn_password_time(password: str) -> None:
    verify_password(password, _DUMMY_HASH)
