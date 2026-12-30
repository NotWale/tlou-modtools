# SPDX-License-Identifier: MIT
"""Runs a start script of the port and loads tlmods.dll into the game it starts (Windows).

tlmt.py play runs this with the port's own Python:

    python.exe play_windows.py <port>\\tools\\run_game.py [arguments]

The port's scripts start each other (launcher or run_game.py -> probe_tlou.py -> gow3-probe.exe). This file runs the
script as it is, but looks at every program it starts: another of these scripts goes through this file again, and the game
itself gets the loader before its first instruction runs. No file of the port changes. TLMT_DLL is the loader,
TLMT_PATCH and TLMT_LOG are for the loader (see tlmods_win.c). If it cannot be loaded, the game starts without mods and
the log says so.
"""
import _winapi
import ctypes
import os
import re
import runpy
import sys
from ctypes import wintypes

SCRIPTS = ('probe_tlou.py', 'run_game.py', 'tlou_launcher.pyw')
GAME = 'gow3-probe.exe'
SUSPENDED = 0x4                                            # CREATE_SUSPENDED

kernel = ctypes.WinDLL('kernel32', use_last_error=True)
size_t, address = ctypes.c_size_t, ctypes.c_void_p
for name, result, *arguments in (
        ('VirtualAllocEx', address, wintypes.HANDLE, address, size_t, wintypes.DWORD, wintypes.DWORD),
        ('VirtualFreeEx', wintypes.BOOL, wintypes.HANDLE, address, size_t, wintypes.DWORD),
        ('WriteProcessMemory', wintypes.BOOL, wintypes.HANDLE, address, address, size_t, address),
        ('GetModuleHandleW', address, wintypes.LPCWSTR),
        ('GetProcAddress', address, address, ctypes.c_char_p),
        ('CreateRemoteThread', wintypes.HANDLE, wintypes.HANDLE, address, size_t, address, address, wintypes.DWORD, address),
        ('WaitForSingleObject', wintypes.DWORD, wintypes.HANDLE, wintypes.DWORD),
        ('GetExitCodeThread', wintypes.BOOL, wintypes.HANDLE, address),
        ('ResumeThread', wintypes.DWORD, wintypes.HANDLE),
        ('CloseHandle', wintypes.BOOL, wintypes.HANDLE)):
    function = getattr(kernel, name)
    function.restype, function.argtypes = result, arguments


def note(text):
    try:
        with open(os.environ['TLMT_LOG'], 'a', encoding='utf-8') as f:
            f.write(text + '\n')
    except (KeyError, OSError):
        pass


def failed(what):
    raise ctypes.WinError(ctypes.get_last_error(), f'{what} did not work')


def load(process, dll):
    """Lets the process, which has not started yet, load the DLL."""
    path = ctypes.create_unicode_buffer(dll)
    size = ctypes.sizeof(path)
    # 0x103000: reserved, committed, from the top (the port wants fixed addresses further down)
    there = kernel.VirtualAllocEx(process, None, size, 0x103000, 0x4)
    if not there:
        failed('VirtualAllocEx')
    done = False
    try:
        if not kernel.WriteProcessMemory(process, there, path, size, None):
            failed('WriteProcessMemory')
        # (kernel32 is at the same address in every process)
        start = kernel.GetProcAddress(kernel.GetModuleHandleW('kernel32.dll'), b'LoadLibraryW')
        thread = kernel.CreateRemoteThread(process, None, 0, start, there, 0, None)
        if not thread:
            failed('CreateRemoteThread')
        try:
            if kernel.WaitForSingleObject(thread, 60000):
                raise OSError('the loader did not answer')
            done = True
            code = wintypes.DWORD()
            if not kernel.GetExitCodeThread(thread, ctypes.byref(code)) or not code.value:
                raise OSError(f'{dll} could not be loaded')
        finally:
            kernel.CloseHandle(thread)
    finally:
        if done:                                           # (else it may still be read)
            kernel.VirtualFreeEx(process, there, 0, 0x8000)


def base(path):
    return re.split(r'[\\/]', path)[-1].lower()


def through_here(line):
    """The command line, going through this file if it runs one of the port's scripts with Python."""
    m = re.match(r'\s*("[^"]*"|\S+)\s+("[^"]*"|\S+)', line or '')
    if m and re.match(r'python', base(m[1].strip('"'))) and base(m[2].strip('"')) in SCRIPTS:
        return f'{m[1]} "{os.path.abspath(__file__)}" {line[m.start(2):]}'
    return line


create = _winapi.CreateProcess


def create_process(program, line, process_security, thread_security, inherit, flags, *rest):
    first = program or re.match(r'\s*("[^"]*"|\S*)', line or '')[1].strip('"')
    if base(first) != GAME:
        return create(program, through_here(line), process_security, thread_security, inherit, flags, *rest)
    made = create(program, line, process_security, thread_security, inherit, flags | SUSPENDED, *rest)
    try:
        load(made[0], os.environ['TLMT_DLL'])
    except (OSError, KeyError) as e:
        note(f'ERROR: the loader could not get into the game, it runs without mods: {e}')
    finally:
        if not flags & SUSPENDED:
            kernel.ResumeThread(made[1])
    return made


if __name__ == '__main__':
    _winapi.CreateProcess = create_process                 # (what subprocess uses)
    script = os.path.abspath(sys.argv[1])
    sys.argv = [script] + sys.argv[2:]
    sys.path[0] = os.path.dirname(script)
    runpy.run_path(script, run_name='__main__')
