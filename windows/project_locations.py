"""ProjectStore.savedProjectsFolder and AppPreferences.exportDirectoryURL."""
from pathlib import Path

from PySide6.QtCore import QDir, QStandardPaths, QUrl
from PySide6.QtGui import QDesktopServices


def root() -> Path:
    movies = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.MoviesLocation)
    return Path(movies or QDir.tempPath()) / "DogSC"


def projects() -> Path:
    return root() / "项目"


def exports(settings) -> Path:
    saved = settings.value("export/directory", "", type=str)
    if saved and Path(saved).is_absolute():
        # Retain an explicitly selected location even when its drive is offline.
        return Path(saved)
    return root() / "导出"


def prepare_default_export(folder) -> None:
    """Only materialize the stock folder on an explicit open/export action."""
    folder = Path(folder)
    if folder == root() / "导出":
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError:
            # The export panel's existing destination validator reports failure.
            pass


def open_folder(folder) -> bool:
    directory = Path(folder)
    if not directory.is_absolute():
        return False
    try:
        directory.mkdir(parents=True, exist_ok=True)
        return directory.is_dir() and QDesktopServices.openUrl(QUrl.fromLocalFile(str(directory)))
    except OSError:
        return False
