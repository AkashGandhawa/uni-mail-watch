"""Headless tests for Inbox & Digests wheel/touchpad scrolling."""

from types import SimpleNamespace

import src.ui.app as app_module
from src.ui.app import App


class _FakeCanvas:
    def __init__(self) -> None:
        self.calls: list[tuple[int, str]] = []

    def yview_scroll(self, units: int, what: str) -> None:
        self.calls.append((units, what))


class _FakeCanvas:
    def __init__(self) -> None:
        self.calls: list[tuple[int, str]] = []
        self.bound: list[tuple[str, object, str]] = []

    def yview_scroll(self, units: int, what: str) -> None:
        self.calls.append((units, what))

    def bind(self, sequence: str, func: object, add: str = "") -> None:
        self.bound.append((sequence, func, add))


class _FakeScrollFrame:
    def __init__(self, *, mapped: bool = True, x: int = 300, y: int = 100) -> None:
        self.mapped = mapped
        self.x = x
        self.y = y
        self.width = 600
        self.height = 400
        self._parent_canvas = _FakeCanvas()

    def winfo_ismapped(self) -> bool:
        return self.mapped

    def winfo_viewable(self) -> bool:
        return self.mapped

    def winfo_rootx(self) -> int:
        return self.x

    def winfo_rooty(self) -> int:
        return self.y

    def winfo_width(self) -> int:
        return self.width

    def winfo_height(self) -> int:
        return self.height


def _event(delta: int, x_root: int = 500, y_root: int = 250) -> SimpleNamespace:
    return SimpleNamespace(delta=delta, x_root=x_root, y_root=y_root)


def _app(
    scroll: _FakeScrollFrame | None = None,
    *,
    active_page: object | None = None,
) -> SimpleNamespace:
    scroll = scroll or _FakeScrollFrame()
    pages = {}
    if active_page is not None:
        pages["Inbox & Digests"] = active_page
    return SimpleNamespace(
        inbox_scroll=scroll,
        mail_list_frame=scroll,
        pages=pages,
    )


def test_mouse_wheel_down_scrolls_down_one_unit() -> None:
    app = _app()
    assert App._on_mail_list_scroll(app, _event(-120)) == "break"
    assert app.inbox_scroll._parent_canvas.calls == [(1, "units")]


def test_mouse_wheel_up_scrolls_up_one_unit() -> None:
    app = _app()
    assert App._on_mail_list_scroll(app, _event(120)) == "break"
    assert app.inbox_scroll._parent_canvas.calls == [(-1, "units")]


def test_touchpad_small_delta_still_scrolls() -> None:
    app = _app()
    assert App._on_mail_list_scroll(app, _event(-30)) == "break"
    assert app.inbox_scroll._parent_canvas.calls == [(1, "units")]


def test_touchpad_small_positive_delta_scrolls_up() -> None:
    app = _app()
    assert App._on_mail_list_scroll(app, _event(30)) == "break"
    assert app.inbox_scroll._parent_canvas.calls == [(-1, "units")]


def test_cursor_outside_mail_list_is_ignored() -> None:
    app = _app()
    assert App._on_mail_list_scroll(app, _event(-120, x_root=10, y_root=10)) is None
    assert app.inbox_scroll._parent_canvas.calls == []


def test_unmapped_mail_list_is_ignored() -> None:
    app = _app(_FakeScrollFrame(mapped=False))
    assert App._on_mail_list_scroll(app, _event(-120)) is None
    assert app.inbox_scroll._parent_canvas.calls == []


def test_zero_delta_is_ignored() -> None:
    app = _app()
    assert App._on_mail_list_scroll(app, _event(0)) is None
    assert app.inbox_scroll._parent_canvas.calls == []


def test_mousewheel_is_bound_globally(monkeypatch) -> None:
    bindings: list[tuple[str, object, dict]] = []

    class _FakeStringVar:
        def __init__(self, value: str = "") -> None:
            self.value = value

        def trace_add(self, *args) -> None:
            pass

    monkeypatch.setattr(app_module.ctk, "set_appearance_mode", lambda *_: None)
    monkeypatch.setattr(app_module.ctk, "set_default_color_theme", lambda *_: None)
    monkeypatch.setattr(app_module.tk, "StringVar", _FakeStringVar)
    for name in (
        "title",
        "geometry",
        "minsize",
        "configure",
        "protocol",
        "_build_layout",
        "show_tab",
        "refresh_all",
        "_schedule_after",
    ):
        monkeypatch.setattr(App, name, lambda self, *args, **kwargs: None)
    monkeypatch.setattr(
        App,
        "bind_all",
        lambda self, sequence, func, **kwargs: bindings.append((sequence, func, kwargs)),
    )

    fake = object.__new__(App)
    App.__init__(fake)

    assert any(
        sequence == "<MouseWheel>"
        and func == fake._on_mail_list_scroll
        and kwargs.get("add") == "+"
        for sequence, func, kwargs in bindings
    )
