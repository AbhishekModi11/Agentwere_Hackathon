"""Filesystem-bound append support for the local mock channel (R4.5)."""

import errno
import os
import stat
from contextlib import ExitStack
from pathlib import Path

_FILENAME = "channel.log"


def _write_regular(fd: int, line: bytes) -> bool:
    opened = os.fstat(fd)
    if not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1:
        return False
    if os.write(fd, line) != len(line):
        raise OSError("Incomplete mock-channel append")
    return True


def _append_posix(directory: Path, line: bytes) -> bool:
    """Open relative to directory descriptors and refuse to follow links (R4.5)."""
    if not (
        hasattr(os, "O_NOFOLLOW")
        and hasattr(os, "O_DIRECTORY")
        and os.open in os.supports_dir_fd
        and os.mkdir in os.supports_dir_fd
        and os.stat in os.supports_dir_fd
        and os.stat in os.supports_follow_symlinks
    ):
        return False
    directory_flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY
    root_fd = os.open(directory.parent, directory_flags)
    try:
        try:
            os.mkdir(directory.name, dir_fd=root_fd)
        except FileExistsError:
            pass
        out_fd = os.open(directory.name, directory_flags, dir_fd=root_fd)
        try:
            flags = (
                os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
            )
            fd = os.open(_FILENAME, flags, 0o600, dir_fd=out_fd)
            try:
                # A rename cannot redirect the relative open. Refuse the write
                # if the name no longer identifies the directory we opened.
                named = os.stat(directory.name, dir_fd=root_fd, follow_symlinks=False)
                if not os.path.samestat(named, os.fstat(out_fd)):
                    return False
                named_file = os.stat(_FILENAME, dir_fd=out_fd, follow_symlinks=False)
                if not os.path.samestat(named_file, os.fstat(fd)):
                    return False
                return _write_regular(fd, line)
            finally:
                os.close(fd)
        finally:
            os.close(out_fd)
    finally:
        os.close(root_fd)


if os.name == "nt":
    import ctypes
    import msvcrt
    from ctypes import wintypes

    _kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    _create_file = _kernel.CreateFileW
    _create_file.argtypes = (
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    )
    _create_file.restype = wintypes.HANDLE
    _close_handle = _kernel.CloseHandle
    _close_handle.argtypes = (wintypes.HANDLE,)
    _close_handle.restype = wintypes.BOOL
    _get_attributes = _kernel.GetFileInformationByHandleEx
    _get_attributes.argtypes = (
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
    )
    _get_attributes.restype = wintypes.BOOL
    _final_path = _kernel.GetFinalPathNameByHandleW
    _final_path.argtypes = (
        wintypes.HANDLE,
        wintypes.LPWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
    )
    _final_path.restype = wintypes.DWORD
    _invalid_handle = ctypes.c_void_p(-1).value


def _windows_open(path: Path, *, directory: bool) -> int:
    """Keep the opened name stable and open the reparse point itself (R4.5)."""
    read_attributes = 0x80
    list_directory = 0x01
    append_data = 0x04
    share_read_write = 0x03  # Omit FILE_SHARE_DELETE to prevent rename or unlink.
    open_existing, open_always = 3, 4
    open_reparse_point, backup_semantics = 0x00200000, 0x02000000
    handle = _create_file(
        str(path),
        read_attributes | (list_directory if directory else append_data),
        share_read_write,
        None,
        open_existing if directory else open_always,
        open_reparse_point | (backup_semantics if directory else 0),
        None,
    )
    if handle == _invalid_handle:
        raise ctypes.WinError(ctypes.get_last_error())
    return handle


def _windows_matches(handle: int, path: Path, *, directory: bool) -> bool:
    """Check the opened resource for reparse points and the expected path (R4.5)."""
    attributes = (wintypes.DWORD * 2)()
    file_attribute_tag_info = 9
    if not _get_attributes(
        handle,
        file_attribute_tag_info,
        ctypes.byref(attributes),
        ctypes.sizeof(attributes),
    ):
        return False
    if attributes[0] & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        return False
    if bool(attributes[0] & stat.FILE_ATTRIBUTE_DIRECTORY) != directory:
        return False
    actual = ctypes.create_unicode_buffer(32768)
    size = _final_path(handle, actual, len(actual), 0)
    if not 0 < size < len(actual):
        return False
    return Path(actual.value.removeprefix("\\\\?\\")) == path


def _append_windows(directory: Path, line: bytes) -> bool:
    """Hold the directory handle until the checked file has been appended (R4.5)."""
    with ExitStack() as stack:
        root = directory.parent
        root_handle = _windows_open(root, directory=True)
        stack.callback(_close_handle, root_handle)
        if not _windows_matches(root_handle, root, directory=True):
            return False
        directory.mkdir(exist_ok=True)
        out_handle = _windows_open(directory, directory=True)
        stack.callback(_close_handle, out_handle)
        if not _windows_matches(out_handle, directory, directory=True):
            return False
        path = directory / _FILENAME
        file_handle = _windows_open(path, directory=False)
        try:
            if not _windows_matches(file_handle, path, directory=False):
                return False
            fd = msvcrt.open_osfhandle(file_handle, os.O_WRONLY | os.O_BINARY)
            file_handle = None  # The descriptor now owns the handle.
            try:
                return _write_regular(fd, line)
            finally:
                os.close(fd)
        finally:
            if file_handle is not None:
                _close_handle(file_handle)


def append_message(directory: Path, line: bytes) -> bool:
    """Append through a checked descriptor on supported platforms (R4.5)."""
    try:
        if os.name == "nt":
            return _append_windows(directory, line)
        if os.name == "posix":
            return _append_posix(directory, line)
    except OSError as error:
        unsafe_path = {
            errno.EEXIST,
            errno.ELOOP,
            errno.ENOTDIR,
            errno.ENOENT,
            errno.EISDIR,
        }
        if error.errno not in unsafe_path:
            raise
    return False
