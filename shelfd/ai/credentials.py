"""Read and write generic passwords in the current user's macOS Keychain."""

from __future__ import annotations

import ctypes as c
from functools import cached_property

SERVICE = b"com.rishi.shelf.ai"
ITEM_NOT_FOUND = -25300
SUCCESS = 0


class Keychain:
    def __init__(self, service: bytes = SERVICE):
        self.service = service

    @cached_property
    def security(self):
        framework = c.CDLL("/System/Library/Frameworks/Security.framework/Security")
        framework.SecKeychainFindGenericPassword.argtypes = [
            c.c_void_p, c.c_uint32, c.c_char_p, c.c_uint32, c.c_char_p,
            c.POINTER(c.c_uint32), c.POINTER(c.c_void_p), c.POINTER(c.c_void_p),
        ]
        framework.SecKeychainAddGenericPassword.argtypes = [
            c.c_void_p, c.c_uint32, c.c_char_p, c.c_uint32, c.c_char_p, c.c_uint32, c.c_void_p, c.c_void_p,
        ]
        framework.SecKeychainItemModifyAttributesAndData.argtypes = [c.c_void_p, c.c_void_p, c.c_uint32, c.c_void_p]
        framework.SecKeychainItemDelete.argtypes = [c.c_void_p]
        framework.SecKeychainItemFreeContent.argtypes = [c.c_void_p, c.c_void_p]
        return framework

    @cached_property
    def release(self):
        core = c.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        release = core.CFRelease
        release.argtypes = [c.c_void_p]
        release.restype = None
        return release

    @staticmethod
    def _check(status: int) -> None:
        if status != SUCCESS:
            raise ValueError(f"Shelf couldn’t access the macOS Keychain (error {status}). Unlock it and try again.")

    def _find(self, account: bytes, length=None, data=None, item=None) -> int:
        return self.security.SecKeychainFindGenericPassword(
            None, len(self.service), self.service, len(account), account, length, data, item,
        )

    def get(self, account: str) -> str:
        length, data = c.c_uint32(), c.c_void_p()
        status = self._find(account.encode(), c.byref(length), c.byref(data))
        if status == ITEM_NOT_FOUND:
            return ""
        self._check(status)
        try:
            return c.string_at(data, length.value).decode()
        finally:
            self.security.SecKeychainItemFreeContent(None, data)

    def put(self, account: str, key: str) -> None:
        name, data = account.encode(), key.encode()
        item = c.c_void_p()
        status = self._find(name, item=c.byref(item))
        if status == ITEM_NOT_FOUND:
            self._check(self.security.SecKeychainAddGenericPassword(
                None, len(self.service), self.service, len(name), name, len(data), data, None,
            ))
        else:
            self._check(status)
            try:
                self._check(self.security.SecKeychainItemModifyAttributesAndData(item, None, len(data), data))
            finally:
                self.release(item)

    def remove(self, account: str) -> None:
        item = c.c_void_p()
        status = self._find(account.encode(), item=c.byref(item))
        if status != ITEM_NOT_FOUND:
            self._check(status)
            try:
                self._check(self.security.SecKeychainItemDelete(item))
            finally:
                self.release(item)
