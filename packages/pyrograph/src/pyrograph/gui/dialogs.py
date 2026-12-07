"""The small dialogs: text, QR code, barcode, array, test grid.

Each one asks for what a generator needs and returns a finished
:class:`~pyrograph.document.DocumentObject` — or ``None`` when it was cancelled. Keeping the object
construction here means the canvas never has to know that a QR code exists; it only reports where it was
clicked.
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFontComboBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QSpinBox,
    QVBoxLayout,
)

from ..codes import BARCODE_SYMBOLOGIES, barcode, qr_code
from ..document import DocumentObject, LaserParams, Point, TextObject, Transform
from ..testcard import Placed, PowerDepthGrid, ResolutionLadder, parse_numbers
from . import fonts


class _Dialog(QDialog):
    """A form with an OK and a Cancel button. Saves every dialog below the same six lines."""

    def __init__(self, parent, title: str) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.form = QFormLayout()
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addLayout(self.form)
        layout.addWidget(buttons)

    def exec(self) -> int:
        """Open with the cursor in the first field.

        The button box exists before the caller has filled the form, so it comes first in the focus chain
        and would take the keyboard: typing would go nowhere and Space would confirm the dialog. Focusing
        as if by Tab also selects what the field already holds, so a default value is simply typed over.
        """
        row = self.form.itemAt(0, QFormLayout.ItemRole.FieldRole)
        if row is not None and row.widget() is not None:
            row.widget().setFocus(Qt.FocusReason.TabFocusReason)
        return super().exec()


def _filled(parent, title: str, text: str, message: str) -> bool:
    """Whether there is anything to work with. An empty field that places nothing has to say why."""
    if text.strip():
        return True
    QMessageBox.information(parent, title, message)
    return False


def ask_text(parent, at: Point) -> DocumentObject | None:
    """A line of text in a chosen family, placed with its baseline at ``at``."""
    dialog = _Dialog(parent, "Text")
    content = QLineEdit("Text")
    family = QFontComboBox()
    size = QDoubleSpinBox(minimum=1.0, maximum=500.0, value=10.0, decimals=1, suffix=" mm")
    dialog.form.addRow("Text", content)
    dialog.form.addRow("Font", family)
    dialog.form.addRow("Height", size)
    if dialog.exec() != QDialog.DialogCode.Accepted:
        return None
    if not _filled(parent, "Text", content.text(), "Nothing to place — the text is empty."):
        return None

    path = fonts.path_for(family.currentFont().family())
    if path is None:
        QMessageBox.warning(
            parent,
            "Text",
            f"No font file found for {family.currentFont().family()!r}. "
            "Text is converted to outlines from the file, so the family has to exist on disk.",
        )
        return None
    return TextObject(
        name=content.text()[:20],
        text=content.text(),
        font_path=path,
        size_mm=size.value(),
        transform=Transform.translate(at.x, at.y),
    )


def ask_qr(parent, at: Point) -> DocumentObject | None:
    dialog = _Dialog(parent, "QR code")
    content = QLineEdit()
    size = QDoubleSpinBox(minimum=2.0, maximum=500.0, value=25.0, decimals=1, suffix=" mm")
    error = QComboBox()
    error.addItems(["L — 7 %", "M — 15 %", "Q — 25 %", "H — 30 %"])
    error.setCurrentIndex(1)
    dialog.form.addRow("Content", content)
    dialog.form.addRow("Size", size)
    dialog.form.addRow("Error correction", error)
    if dialog.exec() != QDialog.DialogCode.Accepted:
        return None
    if not _filled(parent, "QR code", content.text(), "Nothing to encode — the content is empty."):
        return None
    try:
        obj = qr_code(content.text(), size.value(), "LMQH"[error.currentIndex()])
    except Exception as problem:  # more content than any QR version at this level can hold
        QMessageBox.warning(parent, "QR code", str(problem))
        return None
    obj.transform = Transform.translate(at.x, at.y)
    return obj


def ask_barcode(parent, at: Point) -> DocumentObject | None:
    dialog = _Dialog(parent, "Barcode")
    content = QLineEdit()
    symbology = QComboBox()
    symbology.addItems(BARCODE_SYMBOLOGIES)
    width = QDoubleSpinBox(minimum=5.0, maximum=500.0, value=50.0, decimals=1, suffix=" mm")
    height = QDoubleSpinBox(minimum=2.0, maximum=200.0, value=15.0, decimals=1, suffix=" mm")
    dialog.form.addRow("Content", content)
    dialog.form.addRow("Symbology", symbology)
    dialog.form.addRow("Width", width)
    dialog.form.addRow("Height", height)
    if dialog.exec() != QDialog.DialogCode.Accepted:
        return None
    if not _filled(parent, "Barcode", content.text(), "Nothing to encode — the content is empty."):
        return None
    try:
        obj = barcode(content.text(), symbology.currentText(), width.value(), height.value())
    except Exception as error:  # every symbology rejects its own kind of invalid input
        QMessageBox.warning(parent, "Barcode", str(error))
        return None
    obj.transform = Transform.translate(at.x, at.y)
    return obj


def ask_array(parent, spacing_mm: float) -> tuple[int, int, float, float] | None:
    """Columns, rows and the step between copies. ``spacing_mm`` seeds the step with the selection's size."""
    dialog = _Dialog(parent, "Duplicate as array")
    columns = QSpinBox(minimum=1, maximum=100, value=2)
    rows = QSpinBox(minimum=1, maximum=100, value=2)
    dx = QDoubleSpinBox(minimum=-500.0, maximum=500.0, value=spacing_mm, decimals=1, suffix=" mm")
    dy = QDoubleSpinBox(minimum=-500.0, maximum=500.0, value=spacing_mm, decimals=1, suffix=" mm")
    dialog.form.addRow("Columns", columns)
    dialog.form.addRow("Rows", rows)
    dialog.form.addRow("Step across", dx)
    dialog.form.addRow("Step down", dy)
    if dialog.exec() != QDialog.DialogCode.Accepted:
        return None
    return columns.value(), rows.value(), dx.value(), dy.value()


def label_font() -> str | None:
    """A font file for test-grid labels: the application's own family if it has a file, else any."""
    path = fonts.path_for(QApplication.font().family())
    if path is None:
        table = fonts.families()
        path = next(iter(table.values()), None) if table else None
    return path


def ask_test_grid(parent, at: Point, profile=None, layers_in_use: int = 0) -> Placed | None:
    """A power × depth grid or a resolution ladder, with its top-left corner at ``at``.

    ``profile`` is the connected machine's (:class:`~pyrograph.devices.DeviceProfile`), for its lasers and
    named resolutions; without one, the blue laser and the LP5's resolutions are offered.
    """
    dialog = _Dialog(parent, "Test grid")
    kind = QComboBox()
    kind.addItem("Power × depth", "grid")
    kind.addItem("Resolution", "ladder")

    lasers = list(profile.lasers) if profile is not None and profile.lasers else []
    laser = QComboBox()
    for option in lasers:
        laser.addItem(option.label, option)
    if not lasers:
        laser.addItem("450 nm", None)
    frequency = QSpinBox(minimum=26, maximum=60, value=26, suffix=" kHz")
    presets = list(profile.dpi_presets) if profile is not None and profile.dpi_presets else [
        ("1K", 254.0), ("2K", 508.0), ("4K", 846.66666), ("8K", 1270.0)
    ]
    resolution = QComboBox()
    for name, dpi in presets:
        resolution.addItem(name, dpi)
    resolution.setCurrentIndex(min(1, len(presets) - 1))

    powers = QLineEdit("40, 60, 80, 100")
    powers.setToolTip("Power for each column, in %, separated by commas")
    depths = QLineEdit("5, 10, 20, 40")
    depths.setToolTip("Depth for each row, separated by commas. On an LP5 depth is the time each dot burns.")
    patch = QDoubleSpinBox(minimum=2.0, maximum=30.0, value=5.0, decimals=1, suffix=" mm")
    density = QSpinBox(minimum=5, maximum=100, value=100, singleStep=5, suffix=" %")
    density.setToolTip(
        "How many of each patch's dots burn. 100 % is solid, for the darkest mark; lower scatters single "
        "dots, to see whether they stay apart or run together."
    )
    power = QSpinBox(minimum=1, maximum=100, value=80, suffix=" %")
    depth = QSpinBox(minimum=1, maximum=100, value=10)
    ladder_note = QLabel(", ".join(name for name, _dpi in presets))

    form = dialog.form
    form.addRow("Kind", kind)
    form.addRow("Laser", laser)
    form.addRow("Frequency", frequency)
    form.addRow("Powers", powers)
    form.addRow("Depths", depths)
    form.addRow("Resolution", resolution)
    form.addRow("Patch size", patch)
    form.addRow("Dot density", density)
    form.addRow("Power", power)
    form.addRow("Depth", depth)
    form.addRow("Resolutions", ladder_note)

    def base() -> LaserParams:
        option = laser.currentData()
        params = LaserParams(dpi=resolution.currentData(), power=power.value(), depth=depth.value())
        if option is not None:
            params.laser_nm = option.wavelength_nm
            if option.frequency_khz is not None:
                params.frequency_khz = frequency.value()
        return params

    def build():
        """The grid the fields describe; raises ValueError for a field to fix."""
        if kind.currentData() == "grid":
            return PowerDepthGrid(
                parse_numbers(powers.text(), 1, 100),
                parse_numbers(depths.text(), 1, 100),
                base(),
                density=density.value(),
                patch_mm=patch.value(),
            )
        return ResolutionLadder([dpi for _name, dpi in presets], base(), names={dpi: name for name, dpi in presets})

    def refresh() -> None:
        grid = kind.currentData() == "grid"
        option = laser.currentData()
        for widget, show in (
            (frequency, option is not None and option.frequency_khz is not None),
            (powers, grid), (depths, grid), (resolution, grid), (patch, grid), (density, grid),
            (power, not grid), (depth, not grid), (ladder_note, not grid),
        ):
            form.setRowVisible(widget, show)

    for signal in (kind.currentIndexChanged, laser.currentIndexChanged):
        signal.connect(lambda *_: refresh())
    refresh()
    while True:
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return None
        try:
            card = build()
        except ValueError as error:
            QMessageBox.information(parent, "Test grid", f"Check the numbers: {error}.")
            continue
        return card.place(at, label_font(), layers_in_use)


ASK = {"text": ask_text, "qr": ask_qr, "barcode": ask_barcode}
"""Which dialog a place tool opens."""
