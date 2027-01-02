"""Who is on the other end of a connection to this app: a program of the same Windows account or not.

The app listens on 127.0.0.1, which every account on this PC can reach. A browser running under
your own account may open the page without the private link; a program of another account can't.
Windows tells us which process owns the other end of a local TCP connection (the same table
netstat uses), and that process's token says which account it runs as. If either can't be read,
the answer is no.
"""
from __future__ import annotations

import sys


def same_user(client_port: int, server_port: int) -> bool:
    if sys.platform != "win32":
        return False
    try:
        pid = _owner_pid(client_port, server_port)
        return bool(pid) and _sid_of(pid) == _sid_of(None)
    except Exception:
        return False


def _owner_pid(client_port: int, server_port: int) -> int | None:
    import ctypes
    from ctypes import wintypes
    iphlp = ctypes.WinDLL("iphlpapi")
    AF_INET, TCP_TABLE_OWNER_PID_ALL = 2, 5
    size = wintypes.DWORD(0)
    iphlp.GetExtendedTcpTable(None, ctypes.byref(size), False, AF_INET, TCP_TABLE_OWNER_PID_ALL, 0)
    for _ in range(3):                                   # the table can grow between the two calls
        buf = ctypes.create_string_buffer(size.value + 4096)
        size = wintypes.DWORD(len(buf))
        rc = iphlp.GetExtendedTcpTable(buf, ctypes.byref(size), False, AF_INET, TCP_TABLE_OWNER_PID_ALL, 0)
        if rc == 0:
            break
    else:
        return None
    n = ctypes.cast(buf, ctypes.POINTER(wintypes.DWORD))[0]
    rows = ctypes.cast(ctypes.addressof(buf) + 4, ctypes.POINTER(wintypes.DWORD * 6))
    port = lambda v: ((v & 0xFF) << 8) | ((v >> 8) & 0xFF)          # network byte order, low 16 bits
    loop = 0x0100007F                                                  # 127.0.0.1 as stored
    for i in range(n):
        _state, laddr, lport, raddr, rport, pid = rows[i]
        if port(lport) == client_port and port(rport) == server_port and laddr == loop and raddr == loop:
            return pid
    return None


def _sid_of(pid: int | None) -> bytes:
    """The account SID a process runs as (None: this process)."""
    import ctypes
    from ctypes import wintypes
    k32, adv = ctypes.WinDLL("kernel32", use_last_error=True), ctypes.WinDLL("advapi32", use_last_error=True)
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.GetCurrentProcess.restype = wintypes.HANDLE
    PROCESS_QUERY_LIMITED_INFORMATION, TOKEN_QUERY, TokenUser = 0x1000, 0x0008, 1
    proc = k32.GetCurrentProcess() if pid is None else k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not proc:
        raise PermissionError("can't open that process")
    tok = wintypes.HANDLE()
    try:
        if not adv.OpenProcessToken(wintypes.HANDLE(proc), TOKEN_QUERY, ctypes.byref(tok)):
            raise PermissionError("can't read that process's account")
        need = wintypes.DWORD(0)
        adv.GetTokenInformation(tok, TokenUser, None, 0, ctypes.byref(need))
        buf = ctypes.create_string_buffer(need.value)
        if not adv.GetTokenInformation(tok, TokenUser, buf, need, ctypes.byref(need)):
            raise PermissionError("can't read that process's account")
        psid = ctypes.cast(buf, ctypes.POINTER(ctypes.c_void_p))[0]
        adv.GetLengthSid.restype = wintypes.DWORD
        length = adv.GetLengthSid(ctypes.c_void_p(psid))
        return ctypes.string_at(psid, length)
    finally:
        if tok:
            k32.CloseHandle(tok)
        if pid is not None:
            k32.CloseHandle(wintypes.HANDLE(proc))
