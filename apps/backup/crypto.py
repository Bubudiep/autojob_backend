"""Mã hoá file backup bằng mật khẩu: scrypt → khoá AES-256-GCM, mã hoá theo khối 1 MiB (không cần nạp cả file vào RAM).

Định dạng: MAGIC | salt(16) | nonce_prefix(8) | [flag(1) | len(4) | ciphertext]...
- nonce khối i = nonce_prefix + i (4 byte)  ·  AAD = header + flag  (flag 1 = khối cuối)
- Sửa / cắt / đổi thứ tự khối → giải mã báo lỗi. Sai mật khẩu → báo lỗi ngay ở khối đầu.
"""

import os
import struct

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

MAGIC = b"AUTOJOB-BACKUP-1\n"
CHUNK = 1024 * 1024
MIN_PASSWORD = 8


class BackupDecryptError(Exception):
    pass


def _key(password: str, salt: bytes) -> bytes:
    return Scrypt(salt=salt, length=32, n=2**15, r=8, p=1).derive(password.encode("utf-8"))


def encrypt_file(src, dst, password: str) -> None:
    salt, prefix = os.urandom(16), os.urandom(8)
    header = MAGIC + salt + prefix
    aes = AESGCM(_key(password, salt))
    dst.write(header)
    i = 0
    chunk = src.read(CHUNK)
    while True:
        nxt = src.read(CHUNK)
        last = not nxt
        flag = b"\x01" if last else b"\x00"
        ct = aes.encrypt(prefix + struct.pack(">I", i), chunk, header + flag)
        dst.write(flag + struct.pack(">I", len(ct)) + ct)
        if last:
            return
        chunk, i = nxt, i + 1


def decrypt_file(src, dst, password: str) -> None:
    header = src.read(len(MAGIC) + 24)
    if len(header) != len(MAGIC) + 24 or not header.startswith(MAGIC):
        raise BackupDecryptError("Không phải file backup AutoJob.")
    salt, prefix = header[len(MAGIC):len(MAGIC) + 16], header[len(MAGIC) + 16:]
    aes = AESGCM(_key(password, salt))
    i = 0
    while True:
        head = src.read(5)
        if len(head) != 5:
            raise BackupDecryptError("File backup bị cắt cụt.")
        flag, size = head[:1], struct.unpack(">I", head[1:])[0]
        if flag not in (b"\x00", b"\x01") or size > CHUNK + 16:
            raise BackupDecryptError("File backup hỏng.")
        ct = src.read(size)
        try:
            dst.write(aes.decrypt(prefix + struct.pack(">I", i), ct, header + flag))
        except InvalidTag as exc:
            raise BackupDecryptError("Sai mật khẩu backup hoặc file đã bị sửa.") from exc
        if flag == b"\x01":
            if src.read(1):
                raise BackupDecryptError("File backup hỏng.")
            return
        i += 1
