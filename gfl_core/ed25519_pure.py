#!/usr/bin/env python3
"""Pure Python 3 standard-library RFC 8032 Ed25519 implementation.

Zero external dependencies (uses only hashlib.sha512, secrets, and Python ints).
Uses extended twisted Edwards coordinates (X, Y, Z, T) for fast scalar
multiplication without intermediate modular inversions.
"""

from __future__ import annotations

import hashlib
import secrets
from typing import Optional, Tuple

# Curve25519 / Ed25519 domain parameters (RFC 8032 Section 5.1)
P = 2**255 - 19
L = 2**252 + 27742317777372353535851937790883648493
D = (-121665 * pow(121666, P - 2, P)) % P
D2 = (2 * D) % P
SQRT_M1 = pow(2, (P - 1) // 4, P)

# Base point B in affine and extended coordinates (X, Y, Z, T)
_BY = (4 * pow(5, P - 2, P)) % P


def _recover_x(y: int, sign: int) -> Optional[int]:
    if y >= P:
        return None
    y2 = (y * y) % P
    u = (y2 - 1) % P
    v = (D * y2 + 1) % P
    x2 = (u * pow(v, P - 2, P)) % P
    if x2 == 0:
        if sign == 1:
            return None
        return 0
    x = pow(x2, (P + 3) // 8, P)
    if (x * x - x2) % P != 0:
        x = (x * SQRT_M1) % P
    if (x * x - x2) % P != 0:
        return None
    if (x & 1) != sign:
        x = P - x
    return x


_BX = _recover_x(_BY, 0)
assert _BX is not None

Point = Tuple[int, int, int, int]
IDENTITY: Point = (0, 1, 1, 0)
BASE_POINT: Point = (_BX, _BY, 1, (_BX * _BY) % P)


def _point_add(p1: Point, p2: Point) -> Point:
    """Unified complete addition in extended coordinates (Hisil et al. 2008)."""
    x1, y1, z1, t1 = p1
    x2, y2, z2, t2 = p2
    a = ((y1 - x1) * (y2 - x2)) % P
    b = ((y1 + x1) * (y2 + x2)) % P
    c = (t1 * D2 * t2) % P
    d = (2 * z1 * z2) % P
    e = (b - a) % P
    f = (d - c) % P
    g = (d + c) % P
    h = (b + a) % P
    return (
        (e * f) % P,
        (g * h) % P,
        (f * g) % P,
        (e * h) % P,
    )


def _point_double(p1: Point) -> Point:
    """Dedicated doubling in extended coordinates."""
    x1, y1, z1, _ = p1
    a = (x1 * x1) % P
    b = (y1 * y1) % P
    c = (2 * z1 * z1) % P
    h = (a + b) % P
    e = (h - ((x1 + y1) * (x1 + y1)) % P) % P
    g = (a - b) % P
    f = (c + g) % P
    return (
        (e * f) % P,
        (g * h) % P,
        (f * g) % P,
        (e * h) % P,
    )


def _scalar_mult(s: int, pt: Point) -> Point:
    res = IDENTITY
    addend = pt
    k = s
    while k > 0:
        if k & 1:
            res = _point_add(res, addend)
        addend = _point_double(addend)
        k >>= 1
    return res


def _encode_point(pt: Point) -> bytes:
    x, y, z, _ = pt
    z_inv = pow(z, P - 2, P)
    ax = (x * z_inv) % P
    ay = (y * z_inv) % P
    encoded = bytearray(ay.to_bytes(32, "little"))
    if ax & 1:
        encoded[31] |= 0x80
    return bytes(encoded)


def _decode_point(data: bytes) -> Optional[Point]:
    if len(data) != 32:
        return None
    y = int.from_bytes(data, "little") & ((1 << 255) - 1)
    sign = (data[31] >> 7) & 1
    x = _recover_x(y, sign)
    if x is None:
        return None
    return (x, y, 1, (x * y) % P)


def _point_equal(p1: Point, p2: Point) -> bool:
    x1, y1, z1, _ = p1
    x2, y2, z2, _ = p2
    if (x1 * z2 - x2 * z1) % P != 0:
        return False
    if (y1 * z2 - y2 * z1) % P != 0:
        return False
    return True


def _sha512(data: bytes) -> bytes:
    return hashlib.sha512(data).digest()


def _clamp_scalar(h_prefix: bytes) -> int:
    buf = bytearray(h_prefix[:32])
    buf[0] &= 248
    buf[31] &= 127
    buf[31] |= 64
    return int.from_bytes(buf, "little")


def public_key_from_seed(seed: bytes) -> bytes:
    """Derive 32-byte Ed25519 public key from 32-byte private seed."""
    if not isinstance(seed, (bytes, bytearray)) or len(seed) != 32:
        raise ValueError("Ed25519 seed must be exactly 32 bytes")
    h = _sha512(bytes(seed))
    a = _clamp_scalar(h[:32])
    return _encode_point(_scalar_mult(a, BASE_POINT))


def generate_keypair() -> Tuple[bytes, bytes]:
    """Generate a random (seed_32, public_key_32) Ed25519 keypair."""
    seed = secrets.token_bytes(32)
    return seed, public_key_from_seed(seed)


def sign(seed: bytes, message: bytes) -> bytes:
    """Sign message with 32-byte seed, returning 64-byte RFC 8032 signature."""
    if not isinstance(seed, (bytes, bytearray)) or len(seed) != 32:
        raise ValueError("Ed25519 seed must be exactly 32 bytes")
    if not isinstance(message, (bytes, bytearray)):
        raise TypeError("message must be bytes")
    h = _sha512(bytes(seed))
    a = _clamp_scalar(h[:32])
    prefix = h[32:]
    pub = _encode_point(_scalar_mult(a, BASE_POINT))

    r = int.from_bytes(_sha512(prefix + bytes(message)), "little") % L
    r_enc = _encode_point(_scalar_mult(r, BASE_POINT))

    k = int.from_bytes(_sha512(r_enc + pub + bytes(message)), "little") % L
    s = (r + k * a) % L
    return r_enc + s.to_bytes(32, "little")


def verify(public_key: bytes, message: bytes, signature: bytes) -> bool:
    """Verify 64-byte Ed25519 signature against 32-byte public key and message."""
    if (
        not isinstance(public_key, (bytes, bytearray))
        or not isinstance(signature, (bytes, bytearray))
        or not isinstance(message, (bytes, bytearray))
    ):
        return False
    if len(public_key) != 32 or len(signature) != 64:
        return False

    a_pt = _decode_point(bytes(public_key))
    r_pt = _decode_point(bytes(signature[:32]))
    if a_pt is None or r_pt is None:
        return False

    s = int.from_bytes(signature[32:], "little")
    if s >= L:
        return False

    k = int.from_bytes(
        _sha512(bytes(signature[:32]) + bytes(public_key) + bytes(message)),
        "little",
    ) % L

    lhs = _scalar_mult(s, BASE_POINT)
    rhs = _point_add(r_pt, _scalar_mult(k, a_pt))
    return _point_equal(lhs, rhs)


def generate_keypair_hex() -> Tuple[str, str]:
    seed, pub = generate_keypair()
    return seed.hex(), pub.hex()


def sign_hex(seed_hex: str, message: bytes) -> str:
    return sign(bytes.fromhex(seed_hex), message).hex()


def verify_hex(public_key_hex: str, message: bytes, signature_hex: str) -> bool:
    try:
        pub = bytes.fromhex(public_key_hex)
        sig = bytes.fromhex(signature_hex)
    except ValueError:
        return False
    return verify(pub, message, sig)
