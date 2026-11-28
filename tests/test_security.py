from common.security import (
    create_token,
    decode_token,
    hash_password,
    hash_user_identifier,
    is_valid_user_id,
    make_user_id,
    verify_password,
)


def test_password_hash_roundtrip():
    digest, salt = hash_password("correct horse")
    assert digest != "correct horse"
    assert verify_password("correct horse", digest, salt)
    assert not verify_password("wrong", digest, salt)


def test_user_id_and_token():
    user_id = make_user_id("alice")
    assert is_valid_user_id(user_id)
    assert user_id == make_user_id("alice")
    token = create_token(user_id, "alice")
    payload = decode_token(token)
    assert payload["sub"] == user_id
    assert payload["username"] == "alice"


def test_identifier_hash_is_stable_and_masked():
    value = hash_user_identifier("some_real_user")
    assert len(value) == 24
    assert "some_real_user" not in value
