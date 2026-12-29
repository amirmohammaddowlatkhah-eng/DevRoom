"""
Windows Explorer integration for DevRoom.

Running DevRoom (from source or as the built ``DevRoom.exe``) simply *offers*
it in the Windows "Open with" list for Python source files (.py, .pyw, .pyi):

  * ProgID ``DevRoom.PythonFile`` with the standard Python file icon
    (``DefaultIcon``) and ``shell\\open\\command`` pointing at DevRoom.
  * ``Applications\\DevRoom.exe`` entry so DevRoom shows up in "Open with"
    with its proper name and icon.
  * Extension ``OpenWithProgids`` / ``OpenWithList`` entries so the user can
    pick DevRoom for Python files.

Startup **never** makes DevRoom the default handler and never touches
Explorer's ``UserChoice``.  Only when the user explicitly chooses
"Always use DevRoom" in the Python file association prompt does
:func:`set_as_default` set the extension default to ``DevRoom.PythonFile``,
clear the blocking ``UserChoice`` and notify the shell
(``SHCNE_ASSOCCHANGED``) so Python files open with DevRoom while keeping the
original Python file icon.

Only per-user registry keys (HKCU) are touched; no administrator rights are
required.  The previous default handler is backed up (once) so that
:func:`unregister_open_with` can restore it.
"""
from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

logger = logging.getLogger(__name__)

APP_NAME = "DevRoom"
APP_EXE = "DevRoom.exe"
PROGID = "DevRoom.PythonFile"
PYTHON_EXTENSIONS = (".py", ".pyw", ".pyi")

# Registry roots (relative to HKEY_CURRENT_USER).  Module-level so tests can
# point them at a throw-away sandbox key.
_CLASSES_ROOT = r"Software\Classes"
_FILE_EXTS_ROOT = r"Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts"
_APP_DATA_ROOT = r"Software\DevRoom"
_BACKUP_KEY = "ExplorerBackup"
_NO_BACKUP = "<none>"  # marker: the extension had no HKCU default before

_SHCNE_ASSOCCHANGED = 0x08000000
_SHCNF_IDLIST = 0x0000


def _is_windows() -> bool:
    return os.name == "nt"


def _devroom_launch_command() -> str:
    """Return the quoted launch command for DevRoom (frozen exe or Python script)."""
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}"'

    exe_path = Path(sys.executable)
    pythonw = exe_path.with_name("pythonw.exe")
    runner = pythonw if pythonw.exists() else exe_path
    main_py = Path(__file__).resolve().parent.parent / "main.py"
    return f'"{runner}" "{main_py}"'


def _association_icon_path() -> str:
    """Return the exe/ico that carries DevRoom's icon for file associations."""
    if getattr(sys, "frozen", False):
        return sys.executable
    ico = Path(__file__).resolve().parent.parent / "assets" / "icons" / "logo.ico"
    if ico.exists():
        return str(ico)
    return sys.executable


def _icon_value() -> str:
    """Return a registry ``DefaultIcon`` value pointing at DevRoom's logo."""
    return f'"{_association_icon_path()}",0'


def _get_value_from(
    root: "object", subkey: str, name: str | None = None
) -> str | None:
    """Read a string value from an explicit HKCU/HKLM registry root."""
    import winreg

    try:
        with winreg.OpenKey(root, subkey, 0, winreg.KEY_READ) as key:
            value, _value_type = winreg.QueryValueEx(key, name or "")
            return value if isinstance(value, str) else str(value)
    except (FileNotFoundError, OSError):
        return None


def _icon_value_exists(value: str | None) -> bool:
    """True when a ``DefaultIcon`` value points at an existing file."""
    if not value:
        return False
    text = value.strip()
    if not text:
        return False
    if text.startswith('"'):
        end = text.find('"', 1)
        path = text[1:end] if end > 0 else text[1:]
    else:
        path = text.rsplit(",", 1)[0].strip()
    path = os.path.expandvars(path)
    return bool(path) and Path(path).exists()


def _progid_icon(progid: str) -> str | None:
    """Resolve the ``DefaultIcon`` value of a file-type ProgID."""
    import winreg

    if not progid or _is_devroom_progid(progid):
        return None
    for root, classes in (
        (winreg.HKEY_CURRENT_USER, _CLASSES_ROOT),
        (winreg.HKEY_LOCAL_MACHINE, r"Software\Classes"),
    ):
        value = _get_value_from(root, f"{classes}\\{progid}\\DefaultIcon")
        if value:
            return value.strip()
    return None


def _python_exe_icon() -> str | None:
    """Find the icon of an installed Python executable / launcher."""
    import shutil

    candidates: list[str] = []
    # Running from source: sys.executable is the real Python interpreter.
    if not getattr(sys, "frozen", False):
        candidates.append(sys.executable)
    for name in ("python.exe", "pythonw.exe", "py.exe"):
        found = shutil.which(name)
        if found:
            candidates.append(found)
    if _is_windows():
        candidates.append(os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "py.exe"))

    # Python installer registry entries (HKLM/HKCU, both registry views).
    try:
        import winreg

        for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            for sub in (r"SOFTWARE\Python\PythonCore", r"SOFTWARE\WOW6432Node\Python\PythonCore"):
                try:
                    with winreg.OpenKey(root, sub, 0, winreg.KEY_READ) as core:
                        index = 0
                        while True:
                            try:
                                version = winreg.EnumKey(core, index)
                            except OSError:
                                break
                            index += 1
                            install = f"{sub}\\{version}\\InstallPath"
                            for value_name in ("ExecutablePath", "WindowedExecutablePath", None):
                                try:
                                    with winreg.OpenKey(root, install, 0, winreg.KEY_READ) as key:
                                        exe, _kind = winreg.QueryValueEx(key, value_name or "")
                                        if isinstance(exe, str) and exe:
                                            candidates.append(exe)
                                except (FileNotFoundError, OSError):
                                    pass
                except (FileNotFoundError, OSError):
                    pass
    except Exception:  # noqa: BLE001
        pass

    seen: set[str] = set()
    for candidate in candidates:
        try:
            path = Path(candidate)
            key = str(path).lower()
            if key in seen:
                continue
            seen.add(key)
            if path.exists() and path.is_file():
                return str(path)
        except OSError:
            continue
    return None


def _python_file_icon_value() -> str:
    """Return a ``DefaultIcon`` value for the original Python file icon.

    Python files should keep the familiar Python logo even when DevRoom is the
    default application that opens them.  The icon is resolved from the
    standard Python ProgIDs, the previously associated handler, an installed
    Python executable, or the bundled fallback icon.
    """
    # 1) Standard Python ProgIDs written by the official Python installers.
    for progid in ("Python.File", "Python.NoConFile"):
        value = _progid_icon(progid)
        if value and _icon_value_exists(value):
            return value

    # 2) Existing/previously recorded default handler for .py (if not DevRoom).
    candidates: list[str] = []
    try:
        import winreg

        choice = _get_value(_FILE_EXTS_ROOT, r".py\UserChoice", "ProgId")
        if choice:
            candidates.append(choice)
        for root, classes in (
            (winreg.HKEY_CURRENT_USER, _CLASSES_ROOT),
            (winreg.HKEY_LOCAL_MACHINE, r"Software\Classes"),
        ):
            current = _get_value_from(root, f"{classes}\\.py")
            if current:
                candidates.append(current)
    except Exception:  # noqa: BLE001
        pass
    backup = _get_backup(".py")
    if backup and backup != _NO_BACKUP:
        candidates.append(backup)

    for progid in candidates:
        value = _progid_icon(progid)
        if value and _icon_value_exists(value):
            return value

    # 3) Icon of an installed Python interpreter / launcher.
    exe = _python_exe_icon()
    if exe:
        return f'"{exe}",0'

    # 4) Bundled Python file icon (never DevRoom's own app logo).
    for name in ("python-file.ico", "file-py.ico"):
        fallback = Path(__file__).resolve().parent.parent / "assets" / "icons" / name
        if fallback.exists():
            return f'"{fallback}",0'
    return _icon_value()


# ── Low-level HKCU helpers ────────────────────────────────────────────────────

def _set_value(root: str, subkey: str, name: str | None, value: str) -> None:
    import winreg

    with winreg.CreateKeyEx(
        winreg.HKEY_CURRENT_USER, f"{root}\\{subkey}", 0, winreg.KEY_SET_VALUE
    ) as key:
        winreg.SetValueEx(key, name or "", 0, winreg.REG_SZ, value)


def _get_value(root: str, subkey: str, name: str | None = None) -> str | None:
    import winreg

    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, f"{root}\\{subkey}", 0, winreg.KEY_READ
        ) as key:
            value, _value_type = winreg.QueryValueEx(key, name or "")
            return value if isinstance(value, str) else str(value)
    except (FileNotFoundError, OSError):
        return None


def _delete_value(root: str, subkey: str, name: str | None) -> None:
    import winreg

    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, f"{root}\\{subkey}", 0, winreg.KEY_SET_VALUE
        ) as key:
            winreg.DeleteValue(key, name or "")
    except FileNotFoundError:
        pass


def _delete_tree(root: str, subkey: str) -> bool:
    """Recursively delete ``HKCU\\<root>\\<subkey>``. Returns True if it existed."""
    import winreg

    full_path = f"{root}\\{subkey}"
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, full_path, 0, winreg.KEY_READ | winreg.KEY_WRITE
        ) as key:
            children: list[str] = []
            index = 0
            while True:
                try:
                    children.append(winreg.EnumKey(key, index))
                except OSError:
                    break
                index += 1
    except FileNotFoundError:
        return False

    for child in children:
        _delete_tree(root, f"{subkey}\\{child}")
    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, full_path)
        return True
    except FileNotFoundError:
        return False


# ── Explorer / shell specifics ────────────────────────────────────────────────

def _ensure_open_with_list(ext: str) -> None:
    """Ensure ``DevRoom.exe`` is listed (first) in Explorer's OpenWithList MRU."""
    import winreg

    full_path = f"{_FILE_EXTS_ROOT}\\{ext}\\OpenWithList"
    with winreg.CreateKeyEx(
        winreg.HKEY_CURRENT_USER,
        full_path,
        0,
        winreg.KEY_READ | winreg.KEY_SET_VALUE,
    ) as key:
        existing_name: str | None = None
        used_letters: set[str] = set()
        index = 0
        while True:
            try:
                value_name, value_data, _value_type = winreg.EnumValue(key, index)
            except OSError:
                break
            index += 1
            if value_name == "MRUList":
                continue
            if len(value_name) == 1 and value_name.isalpha():
                used_letters.add(value_name.lower())
            if isinstance(value_data, str) and value_data.lower() == APP_EXE.lower():
                existing_name = value_name

        if existing_name is None:
            for letter in "abcdefghijklmnopqrstuvwxyz":
                if letter not in used_letters:
                    existing_name = letter
                    break
            if existing_name is None:
                # The list is full (26 other handlers); nothing safe to reuse.
                return
            winreg.SetValueEx(key, existing_name, 0, winreg.REG_SZ, APP_EXE)

        try:
            mru, _value_type = winreg.QueryValueEx(key, "MRUList")
            mru = str(mru or "")
        except FileNotFoundError:
            mru = ""
        mru = existing_name + "".join(ch for ch in mru if ch != existing_name)
        winreg.SetValueEx(key, "MRUList", 0, winreg.REG_SZ, mru)


def _remove_open_with_list(ext: str) -> None:
    """Drop ``DevRoom.exe`` from Explorer's OpenWithList MRU for ``ext``."""
    import winreg

    full_path = f"{_FILE_EXTS_ROOT}\\{ext}\\OpenWithList"
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            full_path,
            0,
            winreg.KEY_READ | winreg.KEY_SET_VALUE,
        ) as key:
            letter: str | None = None
            index = 0
            while True:
                try:
                    value_name, value_data, _value_type = winreg.EnumValue(key, index)
                except OSError:
                    break
                index += 1
                if value_name == "MRUList":
                    continue
                if isinstance(value_data, str) and value_data.lower() == APP_EXE.lower():
                    letter = value_name
                    break

            if letter is None:
                return
            winreg.DeleteValue(key, letter)
            try:
                mru, _value_type = winreg.QueryValueEx(key, "MRUList")
                mru = "".join(ch for ch in str(mru or "") if ch != letter)
                winreg.SetValueEx(key, "MRUList", 0, winreg.REG_SZ, mru)
            except FileNotFoundError:
                pass
    except FileNotFoundError:
        pass


def _backup_previous_default(ext: str) -> None:
    """Remember the first pre-DevRoom HKCU default handler for ``ext``."""
    import winreg

    backup_path = f"{_APP_DATA_ROOT}\\{_BACKUP_KEY}"
    with winreg.CreateKeyEx(
        winreg.HKEY_CURRENT_USER,
        backup_path,
        0,
        winreg.KEY_READ | winreg.KEY_SET_VALUE,
    ) as key:
        try:
            winreg.QueryValueEx(key, ext)
            return  # already backed up by an earlier run
        except FileNotFoundError:
            pass
        previous = _get_value(_CLASSES_ROOT, ext)
        winreg.SetValueEx(
            key, ext, 0, winreg.REG_SZ, previous if previous else _NO_BACKUP
        )


def _get_backup(ext: str) -> str | None:
    return _get_value(_APP_DATA_ROOT, _BACKUP_KEY, ext)


def _clear_backups() -> None:
    try:
        _delete_tree(_APP_DATA_ROOT, _BACKUP_KEY)
    except OSError:
        pass


def _notify_association_changed() -> None:
    """Tell Explorer that file associations and icons changed."""
    if not _is_windows():
        return
    try:
        import ctypes

        notify = ctypes.windll.shell32.SHChangeNotify
        notify.argtypes = [
            ctypes.c_long,
            ctypes.c_uint,
            ctypes.c_void_p,
            ctypes.c_void_p,
        ]
        notify.restype = None
        notify(_SHCNE_ASSOCCHANGED, _SHCNF_IDLIST, None, None)
    except Exception:  # noqa: BLE001
        logger.debug("SHChangeNotify failed", exc_info=True)


# ── Public API ────────────────────────────────────────────────────────────────

def _register_app_entries() -> None:
    """Create the ProgID and "Open with" application entries (no default change)."""
    launch = _devroom_launch_command()
    open_command = f'{launch} "%1"'
    app_icon = _icon_value()
    python_icon = _python_file_icon_value()
    icon_changed = _get_value(_CLASSES_ROOT, f"{PROGID}\\DefaultIcon") != python_icon

    # 1) ProgID: file type name, original Python icon and open verb.
    _set_value(_CLASSES_ROOT, PROGID, None, "Python File")
    _set_value(_CLASSES_ROOT, PROGID, "FriendlyTypeName", "Python File")
    _set_value(_CLASSES_ROOT, f"{PROGID}\\DefaultIcon", None, python_icon)
    _set_value(_CLASSES_ROOT, f"{PROGID}\\shell\\open\\command", None, open_command)

    # 2) Application registration ("Open with" entry with DevRoom's icon).
    app_key = f"Applications\\{APP_EXE}"
    _set_value(_CLASSES_ROOT, app_key, "FriendlyAppName", APP_NAME)
    _set_value(_CLASSES_ROOT, app_key, "ApplicationCompany", APP_NAME)
    _set_value(_CLASSES_ROOT, f"{app_key}\\DefaultIcon", None, app_icon)
    _set_value(_CLASSES_ROOT, f"{app_key}\\shell\\open\\command", None, open_command)

    # 3) Per-extension Open-with registration (never touches the default).
    for ext in PYTHON_EXTENSIONS:
        _set_value(_CLASSES_ROOT, f"{app_key}\\SupportedTypes", ext, "")
        # Replace the legacy "DevRoom.exe" ProgID written by older builds.
        _delete_value(_CLASSES_ROOT, f"{ext}\\OpenWithProgids", APP_EXE)
        _set_value(_CLASSES_ROOT, f"{ext}\\OpenWithProgids", PROGID, "")
        _delete_value(_FILE_EXTS_ROOT, f"{ext}\\OpenWithProgids", APP_EXE)
        _set_value(_FILE_EXTS_ROOT, f"{ext}\\OpenWithProgids", PROGID, "")
        _ensure_open_with_list(ext)

    # If an older build had registered DevRoom's logo as the Python file icon,
    # refresh Explorer's icon cache now that the ProgID uses the Python icon.
    if icon_changed:
        _notify_association_changed()


def register_open_with() -> bool:
    """
    Offer DevRoom in Explorer's "Open with" list for Python files.

    This is safe to call on every start: it only registers the application and
    its ProgID (with DevRoom's icon) in the per-user Open-with lists.  It never
    changes the default handler and never deletes Explorer's ``UserChoice``;
    the default is only changed when the user explicitly chooses
    :func:`set_as_default` ("Always use DevRoom").
    """
    if not _is_windows():
        logger.info("Explorer integration skipped (not Windows)")
        return False

    try:
        _register_app_entries()
        logger.debug(
            "DevRoom registered in Open-with for %s.", ", ".join(PYTHON_EXTENSIONS)
        )
        return True
    except Exception:  # noqa: BLE001
        logger.exception("Failed to register Explorer Open-with integration")
        return False


def set_as_default() -> bool:
    """
    Make DevRoom the default handler and icon for Python files (explicit user choice).

    Called only after the user chooses "Always use DevRoom".  Sets the
    per-extension default to DevRoom's ProgID, removes the blocking Explorer
    ``UserChoice`` so the new default and icon take effect, and notifies the
    shell.
    """
    if not _is_windows():
        logger.info("Explorer default association skipped (not Windows)")
        return False

    try:
        _register_app_entries()
        for ext in PYTHON_EXTENSIONS:
            _backup_previous_default(ext)
            _set_value(_CLASSES_ROOT, ext, None, PROGID)
            for choice_key in ("UserChoice", "UserChoiceLatest"):
                try:
                    _delete_tree(_FILE_EXTS_ROOT, f"{ext}\\{choice_key}")
                except OSError:
                    logger.warning(
                        "Could not remove Explorer %s for %s",
                        choice_key,
                        ext,
                        exc_info=True,
                    )
        _notify_association_changed()
        logger.info(
            "DevRoom set as default handler for %s.", ", ".join(PYTHON_EXTENSIONS)
        )
        return True
    except Exception:  # noqa: BLE001
        logger.exception("Failed to set DevRoom as the default Python handler")
        return False


def _is_devroom_progid(value: str | None) -> bool:
    if not value:
        return False
    normalized = value.strip().replace("\\\\", "\\").lower()
    return normalized in {
        PROGID.lower(),
        APP_EXE.lower(),
        f"applications\\{APP_EXE}".lower(),
    }


def is_default_handler(ext: str = ".py") -> bool:
    """True when Windows currently opens *ext* files with DevRoom."""
    if not _is_windows():
        return False
    ext = ext.lower()
    try:
        choice = _get_value(_FILE_EXTS_ROOT, f"{ext}\\UserChoice", "ProgId")
        if choice:
            return _is_devroom_progid(choice)
        return _is_devroom_progid(_get_value(_CLASSES_ROOT, ext))
    except Exception:  # noqa: BLE001
        return False


def unregister_open_with() -> bool:
    """Undo :func:`register_open_with` and restore the previous default handlers."""
    if not _is_windows():
        return False

    try:
        for subkey in (PROGID, f"Applications\\{APP_EXE}"):
            try:
                _delete_tree(_CLASSES_ROOT, subkey)
            except OSError:
                logger.warning(
                    "Could not delete HKCU\\%s\\%s", _CLASSES_ROOT, subkey, exc_info=True
                )

        for ext in PYTHON_EXTENSIONS:
            for root, subkey in (
                (_CLASSES_ROOT, f"{ext}\\OpenWithProgids"),
                (_FILE_EXTS_ROOT, f"{ext}\\OpenWithProgids"),
            ):
                _delete_value(root, subkey, PROGID)
                _delete_value(root, subkey, APP_EXE)
            _remove_open_with_list(ext)

            # Restore the old default only if DevRoom still owns the extension,
            # never clobber a handler the user picked afterwards.
            if _get_value(_CLASSES_ROOT, ext) == PROGID:
                previous = _get_backup(ext)
                if previous is None or previous == _NO_BACKUP:
                    _delete_value(_CLASSES_ROOT, ext, None)
                else:
                    _set_value(_CLASSES_ROOT, ext, None, previous)

        _clear_backups()
        _notify_association_changed()
        logger.info("Explorer integration unregistered.")
        return True

    except Exception:  # noqa: BLE001
        logger.exception("Failed to unregister Explorer integration")
        return False
