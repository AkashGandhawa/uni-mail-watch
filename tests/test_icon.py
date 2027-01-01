from PIL import Image

from src.paths import get_app_dir
from src.ui.icon import get_app_icon_path


def test_app_icon_assets_exist_and_are_valid() -> None:
    assets = get_app_dir() / "assets"
    png = assets / "app_icon.png"
    ico = assets / "app_icon.ico"
    assert png.is_file()
    assert ico.is_file()

    with Image.open(png) as image:
        assert image.format == "PNG"
        assert image.size == (512, 512)
        assert image.mode == "RGBA"

    with Image.open(ico) as image:
        assert image.format == "ICO"
        assert {(16, 16), (32, 32), (48, 48), (64, 64), (256, 256)} <= set(image.info["sizes"])


def test_get_app_icon_path_points_to_ico() -> None:
    path = get_app_icon_path()
    assert path is not None
    assert path.name == "app_icon.ico"
    assert path.is_file()
