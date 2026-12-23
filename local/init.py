"""Generate the keys, passwords and env files of the local environment into local/.state.

Everything is random and throw-away. Runs in the docket image (it has cryptography and PyJWT).
"""

import base64
import json
import secrets
import sys
import time
from pathlib import Path

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, rsa
from jwt.algorithms import RSAAlgorithm

STATE = Path(sys.argv[1])
MARKER = "done-7"  # raise it when a value is added: everything is then generated anew


def write(name: str, content: str) -> None:
    path = STATE / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    path.chmod(0o644)  # read by the non-root users of the containers


def pem(key: ec.EllipticCurvePrivateKey | ed25519.Ed25519PrivateKey | rsa.RSAPrivateKey) -> str:
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()


def env(name: str, **values: str) -> None:
    write(f"{name}.env", "".join(f"{key}='{value}'\n" for key, value in values.items()))


def main() -> None:
    if (STATE / MARKER).exists():
        return
    token = secrets.token_hex
    db_password, litellm_master = token(16), "sk-" + token(24)
    runtime_token, mock_key, eval_key = token(24), token(24), token(32)
    api_keys = {name: token(24) for name in ("gateway", "policy", "litellm", "seed", "audit")}
    roles = {"gateway": "runtime", "policy": "runtime", "litellm": "runtime",
             "seed": "publisher", "audit": "security"}  # fmt: skip

    oidc = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(RSAAlgorithm.to_jwk(oidc.public_key())) | {
        "kid": "local", "alg": "RS256", "use": "sig",
    }  # fmt: skip
    write("oidc/jwks.json", json.dumps({"keys": [jwk]}))
    write("oidc/key.pem", pem(oidc))

    def service_token(name: str) -> str:
        claims = {

            "iss": "local-idp", "aud": "platform-api", "sub": name,
            "client_id": name, "tenant": "platform", "roles": ["service"],
            "exp": int(time.time()) + 30 * 86400,
        }  # fmt: skip
        return jwt.encode(claims, pem(oidc), algorithm="RS256", headers={"kid": "local"})

    write("policy/service-token", service_token("policy-service"))
    write("peer/service-token", service_token("peer-server"))
    peer_key = token(24)
    write("gateway/peer.key", peer_key)
    write("peer/peer.key", peer_key)

    write("platform/run-token.pem", pem(ec.generate_private_key(ec.SECP256R1())))
    grant = ed25519.Ed25519PrivateKey.generate()
    write("docket/grant.key", pem(grant))
    public = grant.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    write("grant-keys/k1.pub", public.decode())
    write("gateway/docket.key", api_keys["gateway"])
    write("gateway/tools.key", mock_key)
    write("prometheus/docket-audit.key", api_keys["audit"])

    def database(name: str, driver: str = "postgresql") -> str:
        return f"{driver}://platform:{db_password}@postgres:5432/{name}"

    env("postgres", POSTGRES_USER="platform", POSTGRES_PASSWORD=db_password, POSTGRES_DB="platform")
    env(
        "docket",
        DATABASE_URL=database("docket"),
        EVAL_SIGNING_KEY=eval_key,
        # docket stores webhook secrets with it.
        REGISTRY_WEBHOOK_KEY=base64.urlsafe_b64encode(secrets.token_bytes(32)).decode(),
        REGISTRY_API_KEYS=json.dumps(
            {
                key: {"actor": name, "roles": [roles[name]], "tenants": ["*"]}
                for name, key in api_keys.items()
            }  # fmt: skip
        ),
    )
    env(
        "platform",
        PLATFORM_DATABASE_URL=database("platform", "postgresql+psycopg"),
        PLATFORM_PSEUDONYM_KEY=token(32),
        PLATFORM_RUNTIME_TOKEN=runtime_token,
        PLATFORM_DATA_KEY=base64.urlsafe_b64encode(secrets.token_bytes(32)).decode(),
        PLATFORM_GITHUB_WEBHOOK_SECRET=token(32),
        PLATFORM_JIRA_WEBHOOK_SECRET=token(32),
        PLATFORM_LITELLM_API_KEY=litellm_master,
    )
    env("policy", POLICY_DOCKET_API_KEY=api_keys["policy"])
    env("gateway", SESSION_KEY=token(32))
    env(
        "litellm",
        DATABASE_URL=database("litellm"),
        LITELLM_MASTER_KEY=litellm_master,
        DOCKET_API_KEY=api_keys["litellm"],
    )
    devtools_key, git_token = token(24), token(24)
    write("gateway/devtools.key", devtools_key)
    write("gateway/git.key", base64.b64encode(f"agent-box:{git_token}".encode()).decode())
    env("git", GIT_TOKEN=git_token)
    write("tools/devtools.key", devtools_key)
    write("tools/jira.token", token(24))
    write("tools/github.token", token(24))

    bundle_key = ec.generate_private_key(ec.SECP256R1())
    write("bundler/signing.pem", pem(bundle_key))
    write("bundler/docket.key", api_keys["audit"])
    write("bundler/webhook.secret", token(32))
    public = bundle_key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    write("opa/bundle.pub", public.decode())
    env("bundler", BUNDLER_DATABASE_URL=database("bundler"))

    env("publish", REGISTRY_API_KEY=api_keys["seed"], EVAL_SIGNING_KEY=eval_key)

    def basic(user: str, password: str) -> str:
        return "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()

    admin, kibana, writer, reader, viewer = (token(16) for _ in range(5))
    env("elasticsearch", ELASTIC_PASSWORD=admin)
    env(
        "kibana",
        ELASTICSEARCH_PASSWORD=kibana,
        XPACK_SECURITY_ENCRYPTIONKEY=token(32),
        XPACK_ENCRYPTEDSAVEDOBJECTS_ENCRYPTIONKEY=token(32),
    )
    env(
        "elastic-setup",
        ELASTIC_ADMIN_AUTHORIZATION=basic("elastic", admin),
        KIBANA_SYSTEM_PASSWORD=kibana,
        COLLECTOR_PASSWORD=writer,
        READER_PASSWORD=reader,
        VIEWER_PASSWORD=viewer,
    )
    env("collector", ELASTIC_AUTHORIZATION=basic("agent-collector", writer))
    s3 = token(16)
    env("minio", MINIO_ROOT_USER="platform", MINIO_ROOT_PASSWORD=s3)
    env("content", CONTENT_DATABASE_URL=database("content"))
    write("content/s3-access", "platform")
    write("content/s3-secret", s3)
    data_key = STATE / "content" / "data" / "k1.key"
    data_key.parent.mkdir(parents=True, exist_ok=True)
    data_key.write_bytes(secrets.token_bytes(32))
    data_key.chmod(0o644)
    env("trace", TRACE_ELASTIC_AUTHORIZATION=basic("agent-reader", reader))
    write("elastic-login.txt", f"viewer {viewer}\nelastic {admin}\n")
    env("grafana", GF_SECURITY_ADMIN_PASSWORD=token(12))
    write(MARKER, "")


if __name__ == "__main__":
    main()
