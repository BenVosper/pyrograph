"""Test grids: the patches that find the settings for engraving images on a new surface.

Two kinds, used in this order (``docs/gui.md``, "Test grids"):

1. **Power × depth**: a patch for every pair, each on a layer of its own with that power and depth. Every
   patch is an even fill at one dot density: 100 % burns every dot, for the darkest mark a setting makes;
   lower densities scatter single dots, to see whether they stay apart or run together. On a dot-by-dot
   machine (LP2, LP5) depth is time; the lowest depth that gives a full, clean dot is the one to use.
2. **Resolution**: one strip per DPI at a chosen power and depth, each a grey ramp over a block of lines
   whose gaps halve from left to right. The lowest resolution whose ramp is smooth and whose lines survive
   is the one to use; every step up costs up to four times the dots.

A grid is placed like a QR code: it lands with its top-left corner at a point, as layers added after the
existing ones, in one undoable edit. Its objects are ordinary objects, so the whole grid can be moved and
resized afterwards. Labels go on a traced layer of their own where a font is available, and that layer
burns first: a grid stopped half way still says what each patch is. Nothing here imports Qt.
"""

from __future__ import annotations

import io
from dataclasses import dataclass, field, replace

from .document import AddLayer, CommandGroup, ImageObject, LaserParams, Layer, Point, TextObject, Transform
from .document.layer import LAYER_COLOURS

LABEL_MM = 2.5
"""Height of the label text."""

LABEL_GAP_MM = 1.0
"""Room between a label and the patch it names."""

def _png(image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def patch_png(density: int = 100) -> bytes:
    """An even grey that dithers to ``density`` percent of dots burnt: 100 is solid black."""
    from PIL import Image

    return _png(Image.new("L", (16, 16), round(255 * (1 - density / 100))))


def strip_png() -> bytes:
    """A grey ramp, white to black, over the top two thirds; below it, black bars on white whose period halves
    from block to block, to see where detail stops being resolved."""
    from PIL import Image, ImageDraw, ImageOps

    width, height = 1200, 240
    image = Image.new("L", (width, height), 255)
    ramp = Image.linear_gradient("L").rotate(90, expand=True).resize((width, 160))
    image.paste(ImageOps.invert(ramp), (0, 0))
    draw = ImageDraw.Draw(image)
    x, period = 0, 64
    while x < width and period >= 2:
        block_end = min(width, x + width // 6)
        while x + period // 2 <= block_end:
            draw.rectangle((x, 176, x + period // 2 - 1, height - 1), fill=0)
            x += period
        period //= 2
    return _png(image)


def _label(text: str, font_path: str, x: float, y: float, right: bool = False) -> TextObject:
    """Text of :data:`LABEL_MM` whose bounding box starts at (``x``, ``y``), or ends at ``x`` if ``right``."""
    label = TextObject(name=text, text=text, font_path=font_path, size_mm=LABEL_MM)
    box = label.bounds()
    left = x - box.width if right else x
    return replace(label, transform=Transform.translate(left - box.x, y - box.y))


def _axis_title(text: str, font_path: str, right: float, centre_y: float) -> TextObject:
    """Text turned to read upwards, as a chart's y axis is labelled: its box ends at ``right`` and is centred
    on ``centre_y``."""
    label = TextObject(name=text, text=text, font_path=font_path, size_mm=LABEL_MM, transform=Transform.rotate(-90))
    box = label.bounds()
    shift = Transform.translate(right - box.right, centre_y - (box.y + box.height / 2))
    return replace(label, transform=label.transform.then(shift))


def _label_width(texts: list[str], font_path: str) -> float:
    return max(TextObject(text=text, font_path=font_path, size_mm=LABEL_MM).bounds().width for text in texts)


def _label_layer(base: LaserParams, labels: list, colour: str) -> Layer:
    """The labels, traced (not rastered) with the grid's laser at a modest setting: they only need reading."""
    params = replace(base, power=max(20, base.power // 2), depth=10, passes=1, speed_mm_s=0, force_raster=False)
    return Layer(name="Test grid labels", params=params, objects=labels, colour=colour)


class _Colours:
    """Hands out layer colours, continuing after the ones the document already uses."""

    def __init__(self, used: int) -> None:
        self.next = used

    def __call__(self) -> str:
        colour = LAYER_COLOURS[self.next % len(LAYER_COLOURS)]
        self.next += 1
        return colour


@dataclass
class Placed:
    """A grid ready to go into a document: the edit that adds it, and its objects, to select afterwards."""

    command: CommandGroup
    object_ids: list[str] = field(default_factory=list)


def _placed(layers: list[Layer]) -> Placed:
    ids = [obj.id for layer in layers for obj in layer.objects]
    return Placed(CommandGroup([AddLayer(layer) for layer in layers]), ids)


@dataclass
class PowerDepthGrid:
    powers: list[int]
    depths: list[int]
    base: LaserParams
    """Laser, frequency and resolution for every patch; power and depth are set per patch."""

    density: int = 100
    """How many of a patch's dots burn, in percent: 100 is solid."""

    patch_mm: float = 5.0
    gap_mm: float = 2.0

    def place(self, at: Point, font_path: str | None = None, layers_in_use: int = 0) -> Placed:
        """The grid with its top-left corner (labels included) at ``at``; the labels' layer burns first."""
        step = self.patch_mm + self.gap_mm
        colour = _Colours(layers_in_use)
        # Labels as a chart's axes: "Power" centred over the powers along the top, "Depth" turned upright and
        # centred beside the depths down the left, each well clear of the other's numbers.
        line = LABEL_MM + LABEL_GAP_MM
        numbers_w = title_w = 0.0
        if font_path:
            numbers_w = _label_width([str(d) for d in self.depths], font_path) + LABEL_GAP_MM
            title_w = _axis_title("Depth", font_path, 0.0, 0.0).bounds().width + LABEL_GAP_MM
        label_h = 2 * line if font_path else 0.0
        left, top = at.x + title_w + numbers_w, at.y + label_h
        grid_w = len(self.powers) * step - self.gap_mm
        grid_h = len(self.depths) * step - self.gap_mm
        patch = patch_png(self.density)
        layers: list[Layer] = []
        for row, depth in enumerate(self.depths):
            for column, power in enumerate(self.powers):
                obj = ImageObject(
                    name=f"P{power} D{depth}",
                    data=patch,
                    width_mm=self.patch_mm,
                    height_mm=self.patch_mm,
                    transform=Transform.translate(left + column * step, top + row * step),
                )
                params = replace(self.base, power=power, depth=depth, passes=1, speed_mm_s=0)
                name = f"Power {power}, depth {depth}"
                layers.append(Layer(name=name, params=params, objects=[obj], colour=colour()))
        if font_path:
            power_title = _label("Power", font_path, 0.0, at.y)
            power_title = replace(
                power_title,
                transform=power_title.transform.then(
                    Transform.translate(left + (grid_w - power_title.bounds().width) / 2, 0.0)
                ),
            )
            depth_title = _axis_title("Depth", font_path, left - numbers_w - LABEL_GAP_MM, top + grid_h / 2)
            labels = [power_title, depth_title]
            labels += [
                _label(str(power), font_path, left + column * step, at.y + line)
                for column, power in enumerate(self.powers)
            ]
            labels += [
                _label(str(depth), font_path, left - LABEL_GAP_MM, top + row * step, right=True)
                for row, depth in enumerate(self.depths)
            ]
            layers.insert(0, _label_layer(self.base, labels, colour()))
        return _placed(layers)



@dataclass
class ResolutionLadder:
    dpis: list[float]
    base: LaserParams
    """Laser, power, depth and frequency for every strip; the resolution is set per strip."""

    names: dict[float, str] | None = None
    """What to call each resolution on its label ("1K", "2K", …); the number where it is not given."""

    strip_mm: tuple[float, float] = (40.0, 8.0)
    gap_mm: float = 3.0

    def _name(self, dpi: float) -> str:
        return (self.names or {}).get(dpi) or f"{dpi:g} dpi"

    def place(self, at: Point, font_path: str | None = None, layers_in_use: int = 0) -> Placed:
        width, height = self.strip_mm
        colour = _Colours(layers_in_use)
        names = [self._name(dpi) for dpi in self.dpis]
        label_w = _label_width(names, font_path) + LABEL_GAP_MM if font_path else 0.0
        left = at.x + label_w
        strip = strip_png()
        layers: list[Layer] = []
        labels = []
        for row, (dpi, name) in enumerate(zip(self.dpis, names)):
            y = at.y + row * (height + self.gap_mm)
            obj = ImageObject(
                name=name, data=strip, width_mm=width, height_mm=height, transform=Transform.translate(left, y)
            )
            params = replace(self.base, dpi=dpi, passes=1, speed_mm_s=0)
            layers.append(Layer(name=f"Resolution {name}", params=params, objects=[obj], colour=colour()))
            if font_path:
                labels.append(_label(name, font_path, left - LABEL_GAP_MM, y, right=True))
        if labels:
            layers.insert(0, _label_layer(self.base, labels, colour()))
        return _placed(layers)


def parse_numbers(text: str, low: int, high: int) -> list[int]:
    """``"40, 60 80"`` → ``[40, 60, 80]``: whole numbers in ``low``…``high``, in the order typed, no repeats.

    Raises ``ValueError`` naming the first entry that isn't one, so a dialog can say what to fix.
    """
    values: list[int] = []
    for part in text.replace(",", " ").split():
        try:
            value = int(part)
        except ValueError:
            raise ValueError(f"{part!r} is not a whole number") from None
        if not low <= value <= high:
            raise ValueError(f"{value} is outside {low}–{high}")
        if value not in values:
            values.append(value)
    if not values:
        raise ValueError("nothing given")
    return values
