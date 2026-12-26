import pytest

from recall.secrets import mask

# Built from pieces, so that no scanner mistakes this file for a leak.
X = "aB3" * 20

SECRETS = [
    "sk-" + "ant-api03-" + X,
    "sk-" + "proj-" + X,
    "gh" + "p_" + X,
    "github" + "_pat_" + X,
    "gl" + "pat-" + X,
    "AK" + "IA" + "ABCDEFGH12345678",
    "AI" + "za" + X[:35],
    "xo" + "xb-" + X,
    "sk" + "_live_" + X,
    "np" + "m_" + X,
    "hf" + "_" + X,
    "ey" + "J" + X + ".ey" + "J" + X + "." + X,
]


@pytest.mark.parametrize("secret", SECRETS)
def test_known_formats_are_hidden(secret):
    masked = mask(f"Use {secret} to sign in")
    assert masked.startswith("Use [hidden: ")
    assert masked.endswith("] to sign in")
    assert "aB3" not in masked


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("postgres://app:hunter2@db/shop", "postgres://app:[hidden: password]@db/shop"),
        ("DB_PASSWORD=correcthorse", "DB_PASSWORD=[hidden: secret]"),
        ('export API_KEY="abcdef"', 'export API_KEY="[hidden: secret]"'),
        ("password: s3cretvalue", "password: [hidden: secret]"),
        ('{"api_key": "a1b2c3d4e5"}', '{"api_key": "[hidden: secret]"}'),
        ("the password is s3cretvalue", "the password is [hidden: secret]"),
        ("Authorization: Basic dXNlcjpwYXNz", "Authorization: Basic [hidden: credentials]"),
        ("curl -H 'Bearer abcdefabcdefabcdef'", "curl -H 'Bearer [hidden: credentials]'"),
    ],
)
def test_words_around_a_secret_are_kept(text, expected):
    assert mask(text) == expected


def test_private_key_is_hidden_even_when_cut():
    start = "-----BEGIN RSA " + "PRIVATE KEY-----\nMIIEow\nabc"
    assert mask(f"key:\n{start}") == "key:\n[hidden: private key]"
    end = "\n-----END RSA " + "PRIVATE KEY-----"
    assert mask(f"{start}{end} and more") == "[hidden: private key] and more"


@pytest.mark.parametrize(
    "text",
    [
        "Store the refresh token, then rotate the secret",
        "token = get_token(user1)",
        "api_key = os.environ['SHOP_KEY_2']",
        "def login(password: str, token: str | None = None)",
        "DB_PASSWORD=$PASSWORD_FROM_VAULT",
        "Commit 3f2a9c1d0b8e7f6a5c4d3e2f1a0b9c8d7e6f5a4b fixed http://localhost:8000/a@b",
        "The task-list-component-with-a-long-name is in src/sk-list.tsx",
    ],
)
def test_ordinary_text_is_left_alone(text):
    assert mask(text) == text


def test_masking_twice_changes_nothing():
    once = mask("password: s3cretvalue DB_TOKEN=abcdefgh1")
    assert mask(once) == once
