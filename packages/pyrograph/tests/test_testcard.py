"""Test grids: placed like a QR code, one layer per setting, undoable as one edit."""

import pytest

from pyrograph.document import Document, ImageObject, LaserParams, Layer, Point, TextObject, UndoStack
from pyrograph.job import build_raster_job
from pyrograph.testcard import PowerDepthGrid, ResolutionLadder, parse_numbers


def test_a_power_depth_grid_has_a_layer_per_patch_with_its_settings():
    grid = PowerDepthGrid([40, 80], [5, 10, 20], LaserParams(dpi=508.0, laser_nm=1064, frequency_khz=30))
    placed = grid.place(Point(10.0, 20.0))
    document = Document(layers=[Layer()])
    placed.command.do(document)
    patches = document.layers[1:]
    assert len(patches) == 6
    settings = {(layer.params.power, layer.params.depth) for layer in patches}
    assert settings == {(p, d) for p in (40, 80) for d in (5, 10, 20)}
    assert all(layer.params.dpi == 508.0 and layer.params.laser_nm == 1064 and layer.params.frequency_khz == 30 for layer in patches)
    assert all(isinstance(layer.objects[0], ImageObject) for layer in patches)
    corner = patches[0].objects[0].bounds()
    assert (corner.x, corner.y) == pytest.approx((10.0, 20.0)), "without labels the first patch is the corner"
    assert len({layer.colour for layer in document.layers}) > 1


def _burnt_share(density: int) -> float:
    grid = PowerDepthGrid([50], [10], LaserParams(dpi=254.0), density=density)
    document = Document(layers=[])
    grid.place(Point(0.0, 0.0)).command.do(document)
    payload = build_raster_job(document, 0).raster.payload
    return payload.count(0) / len(payload)


def test_a_patch_burns_the_dot_density_asked_for():
    assert _burnt_share(100) == 1.0, "100 % burns every dot"
    assert 0.45 < _burnt_share(50) < 0.55
    assert 0.2 < _burnt_share(25) < 0.3


def test_labels_go_on_a_layer_of_their_own_that_burns_first(font_path):
    """Layers burn in order: labels first, so a grid stopped half way still says what each patch is."""
    grid = PowerDepthGrid([40, 80], [5, 10], LaserParams())
    document = Document(layers=[])
    placed = grid.place(Point(10.0, 20.0), font_path=font_path)
    placed.command.do(document)
    labels = document.layers[0]
    assert labels.name == "Test grid labels" and not labels.params.force_raster
    assert all(layer.name.startswith("Power") for layer in document.layers[1:])
    assert sorted(obj.text for obj in labels.objects) == ["10", "40", "5", "80", "Depth", "Power"]
    by_text = {obj.text: obj.bounds() for obj in labels.objects}
    assert by_text["Power"].bottom < by_text["40"].y, "Power heads the row of powers"
    assert by_text["Depth"].right < by_text["5"].x, "Depth stands to the left of the depths"
    assert by_text["Depth"].height > by_text["Depth"].width, "turned upright, like a chart's y axis"
    assert all(isinstance(obj, TextObject) for obj in labels.objects)
    everything = [obj.bounds() for layer in document.layers for obj in layer.objects]
    assert min(b.x for b in everything) == pytest.approx(10.0, abs=0.01)
    assert min(b.y for b in everything) == pytest.approx(20.0, abs=0.01)
    assert set(placed.object_ids) == {obj.id for layer in document.layers for obj in layer.objects}


def test_a_resolution_ladder_has_a_strip_per_resolution():
    ladder = ResolutionLadder([254.0, 508.0], LaserParams(power=70, depth=15), names={254.0: "1K", 508.0: "2K"})
    document = Document(layers=[])
    ladder.place(Point(5.0, 5.0)).command.do(document)
    assert [layer.params.dpi for layer in document.layers] == [254.0, 508.0]
    assert all((layer.params.power, layer.params.depth) == (70, 15) for layer in document.layers)
    assert [layer.name for layer in document.layers] == ["Resolution 1K", "Resolution 2K"]


def test_placing_a_grid_is_one_undo_step():
    document = Document(layers=[Layer()])
    stack = UndoStack(document)
    stack.execute(PowerDepthGrid([40, 80], [5], LaserParams()).place(Point(0.0, 0.0)).command)
    assert len(document.layers) == 3
    stack.undo()
    assert len(document.layers) == 1


def test_numbers_are_read_the_way_people_type_them():
    assert parse_numbers("40, 60 80,100", 1, 100) == [40, 60, 80, 100]
    assert parse_numbers("10, 10, 5", 1, 100) == [10, 5]
    for bad in ("", "40, x", "0", "150"):
        with pytest.raises(ValueError):
            parse_numbers(bad, 1, 100)


def test_a_resolution_ladders_labels_burn_first_too(font_path):
    ladder = ResolutionLadder([254.0, 508.0], LaserParams(), names={254.0: "1K", 508.0: "2K"})
    document = Document(layers=[])
    ladder.place(Point(5.0, 5.0), font_path=font_path).command.do(document)
    assert document.layers[0].name == "Test grid labels"
    assert sorted(obj.text for obj in document.layers[0].objects) == ["1K", "2K"]
