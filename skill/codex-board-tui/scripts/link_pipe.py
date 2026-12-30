"""A current-user, local-only pipe. No database, CLI or project access in the UI."""

import hashlib
import json
import re
import struct
import sys
import uuid
from pathlib import Path

import pywintypes
import win32api
import win32file as wf
import win32pipe as wp
import win32security as ws

PYTHON = Path(sys.executable)
LIMIT = 32 * 1024 * 1024


def address(token):
    if not re.fullmatch("[0-9a-f]{32}", token):
        raise ValueError("invalid session")
    return r"\\.\pipe\CodexBoardTUI-" + token


def create(token=None):
    access = ws.OpenProcessToken(win32api.GetCurrentProcess(), 8)
    try:
        sid = ws.GetTokenInformation(access, ws.TokenUser)[0]
    finally:
        access.Close()
    acl = ws.ACL()
    acl.AddAccessAllowedAce(ws.ACL_REVISION, 0x10000000, sid)
    attrs = pywintypes.SECURITY_ATTRIBUTES()
    attrs.bInheritHandle = False
    attrs.SECURITY_DESCRIPTOR.SetSecurityDescriptorDacl(True, acl, False)
    token = token or uuid.uuid4().hex
    # FIRST_PIPE_INSTANCE, byte stream, only one local client.
    handle = wp.CreateNamedPipe(
        address(token),
        wp.PIPE_ACCESS_DUPLEX | 0x80000,
        wp.PIPE_REJECT_REMOTE_CLIENTS,
        1,
        65536,
        65536,
        1000,
        attrs,
    )
    return token, handle


def accept(handle):
    try:
        wp.ConnectNamedPipe(handle, None)
    except pywintypes.error as error:
        if error.winerror != 535:  # Client attached between Create and Connect.
            raise


def connect(token):
    return wf.CreateFile(
        address(token),
        wf.GENERIC_READ | wf.GENERIC_WRITE,
        0,
        None,
        wf.OPEN_EXISTING,
        0x100000,
        None,
    )  # anonymous SQOS


def encode(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf8")


def send(handle, data):
    payload = encode(data)
    if len(payload) > LIMIT:
        raise ValueError("snapshot exceeds limit")
    frame = struct.pack("<I", len(payload)) + payload
    if wf.WriteFile(handle, frame)[1] != len(frame):
        raise EOFError()


def receive(handle, limit=LIMIT):
    def take(size):
        buf = bytearray()
        while len(buf) < size:
            block = wf.ReadFile(handle, min(size - len(buf), 65536))[1]
            if not block:
                raise EOFError()
            buf.extend(block)
        return buf

    (size,) = struct.unpack("<I", take(4))
    if not 0 < size <= limit:
        raise ValueError("invalid frame")
    return json.loads(take(size))


def receipt(packet):
    return hashlib.sha256(encode(packet)).hexdigest()
