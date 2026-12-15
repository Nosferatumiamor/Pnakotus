"""Une seule liste en surbrillance par page : sélectionner dans l'une efface la sélection des autres."""

from __future__ import annotations

from PySide6.QtWidgets import QAbstractItemView


def exclusive_selection(*views: QAbstractItemView) -> None:
    views = tuple(v for v in views if v is not None)

    def watch(view: QAbstractItemView) -> None:
        def on_change(*_args) -> None:
            sm = view.selectionModel()
            if sm is None or not sm.hasSelection():
                return
            for other in views:
                osm = other.selectionModel()
                if other is not view and osm is not None and osm.hasSelection():
                    other.clearSelection()

        view.selectionModel().selectionChanged.connect(on_change)

    for v in views:
        watch(v)
