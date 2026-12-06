"""Tests for AppleIAP per-product plans: dict-form mapping + legacy set-form, and the signature check itself."""
import base64
import datetime as dt
import json
import time
import uuid

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.x509.oid import NameOID, ObjectIdentifier

from cycls._app.auth import AppleIAP, User

NAMESPACE = "6ba7b810-9dad-11d1-80b4-00c04fd430c8"
BUNDLE = "com.cycls.app"
PRO = "com.cycls.app.pro.month"
MAX = "com.cycls.app.max.month"


def _iap(products, monkeypatch, payloads):
    """An AppleIAP whose _decode returns the payload keyed by the jws string."""
    iap = AppleIAP(bundle_id=BUNDLE, products=products, namespace=NAMESPACE,
                   root_cert=b"unused")
    monkeypatch.setattr(iap, "_decode", lambda jws: payloads[jws])
    return iap


def _payload(product_id, user_id, **overrides):
    return {
        "bundleId": BUNDLE,
        "productId": product_id,
        "appAccountToken": str(uuid.uuid5(uuid.UUID(NAMESPACE), user_id)),
        "expiresDate": (time.time() + 3600) * 1000,
        "revocationDate": None,
        **overrides,
    }


def test_dict_form_grants_plan_per_product(monkeypatch):
    iap = _iap({PRO: "u:ios_pro", MAX: "u:ios_max"}, monkeypatch, {
        "pro-jws": _payload(PRO, "user-1"),
        "max-jws": _payload(MAX, "user-1"),
    })

    user = User(id="user-1")
    iap.apply(user, {"x-apple-entitlement": "pro-jws"})
    assert user.plan == "u:ios_pro"

    user = User(id="user-1")
    iap.apply(user, {"x-apple-entitlement": "max-jws"})
    assert user.plan == "u:ios_max"


def test_set_form_still_grants_single_plan(monkeypatch):
    iap = _iap({PRO, MAX}, monkeypatch, {
        "pro-jws": _payload(PRO, "user-1"),
        "max-jws": _payload(MAX, "user-1"),
    })

    for jws in ("pro-jws", "max-jws"):
        user = User(id="user-1")
        iap.apply(user, {"x-apple-entitlement": jws})
        assert user.plan == "u:iap"


def test_verify_returns_payload_or_none(monkeypatch):
    iap = _iap({PRO: "u:ios_pro"}, monkeypatch, {
        "good": _payload(PRO, "user-1"),
        "wrong-product": _payload("com.other.sku", "user-1"),
        "expired": _payload(PRO, "user-1", expiresDate=(time.time() - 60) * 1000),
        "revoked": _payload(PRO, "user-1", revocationDate=1),
        "wrong-user": _payload(PRO, "someone-else"),
    })

    t = iap.verify("good", "user-1")
    assert t and t["productId"] == PRO
    for jws in ("wrong-product", "expired", "revoked", "wrong-user"):
        assert iap.verify(jws, "user-1") is None


def test_apply_never_overrides_org_plans(monkeypatch):
    iap = _iap({PRO: "u:ios_pro"}, monkeypatch, {"good": _payload(PRO, "user-1")})

    user = User(id="user-1", plan="org:enterprise")
    iap.apply(user, {"x-apple-entitlement": "good"})
    assert user.plan == "org:enterprise"


def _cert(key, issuer_key, oid=None):
    now = dt.datetime.now(dt.timezone.utc)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "test")])
    b = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
         .serial_number(x509.random_serial_number())
         .not_valid_before(now - dt.timedelta(days=1)).not_valid_after(now + dt.timedelta(days=1)))
    if oid:
        b = b.add_extension(x509.UnrecognizedExtension(ObjectIdentifier(oid), b"\x05\x00"), critical=False)
    return b.sign(issuer_key, hashes.SHA384())


def _b64u(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _signer():
    """A chain shaped like Apple's (P-384 root and intermediate, a P-256 leaf, Apple's marker extensions): its root,
    and a function signing a purchase with it as Apple does."""
    root_k, inter_k, leaf_k = (ec.generate_private_key(c) for c in (ec.SECP384R1(), ec.SECP384R1(), ec.SECP256R1()))
    root = _cert(root_k, root_k)
    chain = [_cert(leaf_k, inter_k, "1.2.840.113635.100.6.11.1"), _cert(inter_k, root_k, "1.2.840.113635.100.6.2.1"), root]
    x5c = [base64.b64encode(c.public_bytes(serialization.Encoding.DER)).decode() for c in chain]

    def sign(payload):
        msg = f"{_b64u(json.dumps({'alg': 'ES256', 'x5c': x5c}).encode())}.{_b64u(json.dumps(payload).encode())}"
        r, s = decode_dss_signature(leaf_k.sign(msg.encode(), ec.ECDSA(hashes.SHA256())))
        return f"{msg}.{_b64u(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}"
    return root.public_bytes(serialization.Encoding.DER), sign


def test_a_signed_purchase_is_checked_once_and_cannot_be_altered():
    """What the browser sends comes from a profile its owner can edit: only Apple's own signature counts."""
    root, sign = _signer()
    _, look_alike = _signer()
    iap = AppleIAP(bundle_id=BUNDLE, products={PRO: "u:ios_pro"}, namespace=NAMESPACE, root_cert=root)
    good = sign(_payload(PRO, "user-1"))
    head, _, tail = good.split(".")
    later = _b64u(json.dumps(_payload(PRO, "user-1", expiresDate=4102444800000)).encode())

    assert iap.verify(good, "user-1")["productId"] == PRO
    for jws, who in [(good, "someone-else"),                               # another account's purchase
                     (f"{head}.{later}.{tail}", "user-1"),                  # its end date pushed out
                     (look_alike(_payload(PRO, "user-1")), "user-1"),      # signed under another root
                     (sign(_payload(PRO, "user-1", expiresDate=1)), "user-1"),   # past its end
                     ("pro", "user-1")]:
        assert iap.verify(jws, who) is None

    hits = AppleIAP._decode.cache_info().hits
    assert iap.verify(good, "user-1")
    assert AppleIAP._decode.cache_info().hits == hits + 1
