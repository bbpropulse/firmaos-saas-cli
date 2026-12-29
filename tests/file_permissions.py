"""Private file fixtures independent of POSIX mode emulation on Windows."""

import os

from cli_anything.firmaos.terminal.hosted_mcp_access import is_private_file


def set_access(path, mode):
    if os.name != "nt":
        path.chmod(mode)
        return
    import ctypes

    import win32api
    import win32con
    import win32security as sec

    token = sec.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
    try:
        sid = sec.ConvertSidToStringSid(sec.GetTokenInformation(token, sec.TokenUser)[0])
    finally:
        token.Close()
    other = "(A;;GR;;;WD)" if mode == 0o644 else ""
    sd = sec.ConvertStringSecurityDescriptorToSecurityDescriptor(
        f"O:{sid}D:P(A;;FA;;;{sid}){other}", 1
    )
    sec.SetNamedSecurityInfo(
        str(path),
        sec.SE_FILE_OBJECT,
        ctypes.c_int32(
            sec.DACL_SECURITY_INFORMATION | sec.OWNER_SECURITY_INFORMATION | 0x80000000
        ).value,
        sd.GetSecurityDescriptorOwner(),
        None,
        sd.GetSecurityDescriptorDacl(),
        None,
    )


def is_private(path):
    if os.name != "nt":
        return (path.stat().st_mode & 0o777) == 0o600
    return is_private_file(path)


def create_link(link, target):
    import pytest

    try:
        link.symlink_to(target)
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1314:
            pytest.skip("O Windows exige privilégio para criar links simbólicos")
        raise
